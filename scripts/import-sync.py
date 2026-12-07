import argparse
import datetime as dt
from functools import lru_cache
import hashlib
import json
import lzma
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import urllib.request

import import_snapshots


REGISTRY = "https://github.com/dorn-project/registry"
PLATFORMS = ("linux", "macos", "windows")
RECORD = Path("import/validation.json")
SNAPSHOTS = {
    "build2": ("packages.manifest", "https://pkg.cppget.org/1/stable/packages.manifest"),
    "guix": ("packages.json", "https://guix.gnu.org/packages.json"),
    "homebrew": ("formula.json", "https://formulae.brew.sh/api/formula.json"),
}
GIT_METADATA = {"arch", "conda-forge"}
OVERRIDES = {"wrapdb": "wrapdb_licenses", "hunter": "hunter_licenses", "cget": "cget_licenses"}
APPLIED_CONFIG = Path("import/applied.toml")
PENDING_SOURCES = Path("import/pending-sources.json")
MISSING_DEPENDENCIES = Path("import/missing-dependencies.json")
DISCOVERY_FAILURES = "discovery-failures.json"
SOURCE_ERRORS = (OSError, subprocess.CalledProcessError, ValueError, KeyError, lzma.LZMAError, tarfile.TarError)


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((json.dumps(value, sort_keys=True, separators=(",", ":"),
                                 ensure_ascii=False) + "\n").encode())


def load(path, default=None):
    return json.loads(path.read_bytes()) if path.exists() else default


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def bucket(name, version):
    return int.from_bytes(hashlib.sha256(f"{name}@{version}".encode()).digest(), "big") % 30


def key(release, revision, platform, dependencies=()):
    # Include build options, dependencies, and strip count alongside recipe/patch digests.
    fields = [
        release["version"], release["source"]["blake3"], release["source"]["strip_components"],
        release["build"], release["dependencies"], release["features"], revision, platform,
    ]
    if release["dependencies"]:
        fields.append(dependencies)
    return digest(fields)


def validation_keys(release, revision, dependencies=()):
    return {platform: key(release, revision, platform, dependencies) for platform in PLATFORMS}


def quarantined(record, keys):
    return any(record.get(key) == "fail" for key in keys.values())


def identity(name, version):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*(/[a-z0-9][a-z0-9_-]*)*", name):
        raise ValueError(f"invalid package name: {name!r}")
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?", version):
        raise ValueError(f"invalid version: {version!r}")
    return name, version


def releases(root, published=True):
    paths = ((root / "git-index/v1/packages").rglob("*.json") if published
             else (root / "packages").rglob("index.json"))
    for path in sorted(paths):
        shard = load(path)
        for release in shard["versions"]:
            yield identity(shard["name"], release["version"]), release


def prerelease_order(value):
    if not value:
        return ((2, ""),)
    return tuple((0, int(part)) if part.isdecimal() else (1, part) for part in value.split("."))


@lru_cache(maxsize=8192)
def matches_requirement(version, requirement):
    core, _, pre = version.split("+", 1)[0].partition("-")
    numbers = tuple(map(int, core.split(".")))
    allows_prerelease = not pre
    for comparator in requirement.split(","):
        comparator = comparator.strip()
        if comparator in ("*", "x", "X"):
            continue
        match = re.fullmatch(r"(>=|<=|[=><~^])?\s*(\d+(?:\.\d+){0,2})(\.\*|\.[xX])?"
                             r"(?:-([\w.-]+))?(?:\+[\w.-]+)?", comparator)
        if not match:
            raise ValueError(f"unsupported dependency requirement: {requirement!r}")
        op, raw, wildcard, required_pre = match.groups()
        prefix = tuple(map(int, raw.split(".")))
        actual = numbers[:len(prefix)]
        required_pre = required_pre or ""
        allows_prerelease |= bool(required_pre and numbers == prefix)
        expected = prerelease_order(required_pre)
        actual_pre = prerelease_order(pre)
        equal = actual == prefix and pre == required_pre
        greater = actual > prefix or (numbers == prefix and actual_pre > expected)
        less = actual < prefix or (numbers == prefix and actual_pre < expected)
        if wildcard or op == "=":
            matched = equal
        elif op in (">", ">=", "<", "<="):
            matched = {">": greater, ">=": greater or equal, "<": less, "<=": less or equal}[op]
        else:
            # Tilde keeps major/minor; caret keeps the first nonzero component.
            width = (min(2, len(prefix)) if op == "~" else
                     next((i + 1 for i, n in enumerate(prefix) if n), len(prefix)))
            matched = actual[:width] == prefix[:width] and (
                actual > prefix or (actual == prefix and (len(prefix) < 3 or actual_pre >= expected)))
        if not matched:
            return False
    return allows_prerelease


def release_order(item):
    version = item[1]
    core, _, pre = version.split("+", 1)[0].partition("-")
    return tuple(map(int, core.split("."))), prerelease_order(pre), version


def matches_dependency(version, release, dep):
    return matches_requirement(version, dep["req"]) and all(
        feature == "default" or feature in release.get("features", {}) for feature in dep.get("features", ()))


def active_dependencies(release, requested=("default",)):
    features, optional = set(), set()
    pending = list(requested)
    while pending:
        feature = pending.pop()
        if feature in features:
            continue
        features.add(feature)
        for implied in release.get("features", {}).get(feature, ()):
            if implied.startswith("dep:"):
                optional.add(implied[4:])
            else:
                pending.append(implied)
    return (dep for dep in release["dependencies"]
            if dep.get("source") is None and (not dep.get("optional") or dep["name"] in optional))


def proposed_dependencies(proposed, published, eligible):
    candidates, existing = {}, {}
    for item, release in proposed.items():
        if item not in published and not release.get("yanked", False):
            candidates.setdefault(item[0], []).append(item)
    for item, release in published.items():
        if not release.get("yanked", False):
            existing.setdefault(item[0], []).append(item)
    for versions in candidates.values():
        versions.sort(key=release_order, reverse=True)
    options = {}
    for item in eligible:
        choices = options[item] = []
        for dep in active_dependencies(proposed[item]):
            if dep["name"] not in candidates:
                continue
            if any(matches_dependency(other[1], published[other], dep) for other in existing.get(dep["name"], ())):
                continue
            matches = [other for other in candidates[dep["name"]] if matches_dependency(other[1], proposed[other], dep)]
            if matches:
                choices.append(matches)
    # An alternative is viable only if its own dependency groups have a viable choice.
    viable = set(options)
    while True:
        blocked = {item for item in viable if any(not any(other in viable for other in matches)
                                                 for matches in options[item])}
        if not blocked:
            break
        viable.difference_update(blocked)
    return {item: {next(other for other in matches if other in viable) for matches in options[item]}
            for item in viable}


def missing_dependencies(proposed, published):
    available = {name for name, _ in proposed.keys() | published.keys()}
    missing = {}
    for item, release in proposed.items():
        if item in published:
            continue
        absent = sorted({dep["name"] for dep in release["dependencies"]
                         if not dep.get("optional") and dep.get("source") is None
                         and dep.get("cfg") is None and dep["name"] not in available})
        if absent:
            missing[item] = absent
    return missing


def missing_dependency_reason(names):
    return "; ".join(f"missing_dependency: {name}" for name in names)


def dependency_closure(item, graph):
    seen, todo = set(), [item]
    while todo:
        current = todo.pop()
        if current not in seen:
            seen.add(current)
            todo.extend(graph.get(current, ()))
    return seen


def releases_by_name(releases):
    index = {}
    for (name, version), release in releases.items():
        if not release.get("yanked", False):
            index.setdefault(name, {})[version] = release
    return index


def validation_dependencies(item, release, published, proposed):
    # Fingerprint all reachable choices because Dorn can backtrack to a different version.
    added = releases_by_name(proposed)
    seen = set()
    todo = [(release, ("default",))]
    dependencies = {}
    while todo:
        current, requested = todo.pop()
        for dep in active_dependencies(current, requested):
            name = dep["name"]
            requested = tuple(dep.get("features", ())) + (("default",) if dep.get("default_features", True) else ())
            versions = published.get(name, {}) | added.get(name, {})
            for version, dependency in versions.items():
                dependency_id = name, version
                context = dependency_id, requested
                if dependency_id != item and context not in seen and matches_dependency(version, dependency, dep):
                    seen.add(context)
                    todo.append((dependency, requested))
                    if dependency_id not in dependencies:
                        dependencies[dependency_id] = digest(dependency)
    return [(name, version, checksum) for (name, version), checksum in sorted(dependencies.items())]


def validation_plan(proposed, published, eligible, revision, record):
    indexed = releases_by_name(published)
    rejected = set()
    while True:
        graph = proposed_dependencies(proposed, published, eligible - rejected)
        closures = {item: dependency_closure(item, graph) - {item} for item in graph}
        keys = {}
        for item, closure in closures.items():
            release = proposed[item]
            dependencies = validation_dependencies(item, release, indexed,
                                                   {dep: proposed[dep] for dep in closure})
            keys[item] = validation_keys(release, revision, dependencies)
        failed = {item for item in graph if quarantined(record, keys[item])}
        if not failed:
            return graph, keys, rejected
        # Reconsider dependent results after removing a failed dependency.
        leaves = {item for item in failed if not closures[item] & failed}
        rejected.update(leaves or failed)


def copy_release(source, target, item, release):
    name, version = item
    path = Path("packages") / name / "index.json"
    seed = load(target / path)
    if seed is None:
        seed = load(target / "git-index/v1/packages" / f"{name}.json",
                    {"schema": 1, "name": name, "versions": []})
    if any(old["version"] == version for old in seed["versions"]):
        raise ValueError(f"refusing to replace {name}@{version}")
    seed["versions"].append(release)
    seed["versions"].sort(key=lambda entry: entry["version"])
    write(target / path, seed)
    prov_path = Path("import/provenance") / f"{name}.json"
    provenance = load(source / prov_path)["versions"][version]
    old_prov = load(target / prov_path, {"name": name, "versions": {}})
    old_prov["versions"][version] = provenance
    write(target / prov_path, old_prov)
    sidecar = provenance.get("sidecar_dir")
    if sidecar:
        prefix = f"packages/{name}/"
        if not sidecar.startswith(prefix) or not re.fullmatch(r"v-[0-9a-f]{64}", sidecar.removeprefix(prefix)):
            raise ValueError(f"invalid sidecar directory: {sidecar}")
        shutil.copytree(source / sidecar, target / sidecar)


def config_text(text, sources, disabled=()):
    blocks = re.split(r"(?m)^\[\[sources\]\]$", text)
    if len(blocks) != len(sources) + 1:
        raise ValueError("expected one [[sources]] block per source")
    for i, (path, revision) in enumerate(sources, 1):
        for field, value in (("path", path), ("upstream_revision", revision)):
            blocks[i], count = re.subn(rf"(?m)^{field}\s*=.*$", lambda _: f"{field} = {json.dumps(str(value))}", blocks[i])
            if count != 1:
                raise ValueError(f"invalid {field} in source {i}")
        if i - 1 in disabled:
            blocks[i], count = re.subn(r"(?m)^enabled\s*=.*$", "enabled = false", blocks[i])
            if not count:
                blocks[i] = "\nenabled = false" + blocks[i]
    return "[[sources]]".join(blocks)


def source_key(source):
    return source["ecosystem"], source["upstream_url"]


def checkout(url, revision, target):
    target.mkdir(parents=True)
    run("git", "init", "-q", str(target))
    run("git", "-C", str(target), "fetch", "-q", "--no-tags", "--depth=1", url, revision)
    run("git", "-C", str(target), "checkout", "-q", "--detach", "FETCH_HEAD")


def materialize_git(source, revision, target, cache):
    ecosystem, url = source["ecosystem"], source["upstream_url"]
    directory = cache / "git-snapshots" / digest([ecosystem, url])
    path = directory / digest(revision)
    if not path.is_dir():
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=directory) as temp:
            index, tree = Path(temp) / "index", Path(temp) / "tree"
            if ecosystem in GIT_METADATA:
                checkout(url, revision, index)
                import_snapshots.materialize_git(ecosystem, index, tree, cache)
            else:
                checkout(url, revision, tree)
                shutil.rmtree(tree / ".git", ignore_errors=True)
            tree.rename(path)
    shutil.copytree(path, target, symlinks=True)
    return path


def probe_source(source, retry, cache):
    ecosystem, url = source_key(source)
    if ecosystem == "debian":
        index = cache / "debian-indices" / (retry or "")
        if retry and index.is_file():
            return retry, index.read_bytes()
        revision, data = import_snapshots.debian_sources(url)
    elif ecosystem in SNAPSHOTS:
        _, endpoint = SNAPSHOTS[ecosystem]
        saved = cache / "http-snapshots" / digest([ecosystem, url])
        if retry and saved.is_file():
            data = saved.read_bytes()
            if hashlib.sha256(data).hexdigest() == retry:
                return retry, data
        with urllib.request.urlopen(endpoint, timeout=60) as response:
            data = response.read(128 * 1024 * 1024 + 1)
        if len(data) > 128 * 1024 * 1024:
            raise ValueError(f"snapshot too large: {endpoint}")
        revision = hashlib.sha256(data).hexdigest()
    else:
        if retry:
            return retry, None
        refs = run("git", "ls-remote", "--exit-code", url, "HEAD",
                   capture_output=True, text=True).stdout.split()
        if not refs:
            raise ValueError(f"no Git HEAD for {url}")
        return refs[0], None
    if retry and retry != revision:
        raise ValueError(f"cached pending snapshot unavailable: {url} at {retry}")
    return revision, data


def stage_source(source, revision, data, here, old_revision, prior, cache):
    ecosystem, url = source_key(source)
    if ecosystem == "debian":
        indices = cache / "debian-indices"
        indices.mkdir(exist_ok=True)
        index = indices / revision
        import_snapshots.materialize_debian(data, here, cache)
        if not index.is_file():
            index.write_bytes(data)
        old_index = indices / old_revision
        comparable = (revision != old_revision and re.fullmatch(r"[0-9a-f]{64}", old_revision)
                      and old_index.is_file())
        if comparable:
            import_snapshots.materialize_debian(old_index.read_bytes(), prior, cache)
        for entry in indices.iterdir():
            if entry.name not in {revision, old_revision}:
                entry.unlink()
        return comparable
    if ecosystem in SNAPSHOTS:
        saved = cache / "http-snapshots" / digest([ecosystem, url])
        saved.parent.mkdir(exist_ok=True)
        saved.write_bytes(data)
        here.mkdir(parents=True)
        (here / SNAPSHOTS[ecosystem][0]).write_bytes(data)
        return False
    saved = materialize_git(source, revision, here, cache)
    keep = {saved}
    comparable = bool(old_revision and old_revision != revision)
    if comparable:
        keep.add(materialize_git(source, old_revision, prior, cache))
    for entry in saved.parent.iterdir():
        if entry not in keep:
            shutil.rmtree(entry)
    return comparable


def discover(root, work, mode, offline, cache=None, run_unchanged=False):
    if cache is None:
        cache = work.parent / "source-metadata-cache"
    if not offline:
        cache.mkdir(parents=True, exist_ok=True)
    text = (root / "import/config.toml").read_text()
    config = tomllib.loads(text)
    applied = root / APPLIED_CONFIG
    has_applied = applied.is_file()
    prior_text = applied.read_text() if has_applied else text
    previous = tomllib.loads(prior_text)
    pending = {(ecosystem, url): revision for ecosystem, url, revision in load(root / PENDING_SOURCES, [])}
    quarantine = load(root / MISSING_DEPENDENCIES, [])
    replay = {tuple(source) for entry in quarantine for source in entry["sources"]}
    old_sources = {source_key(src): (i, src) for i, src in enumerate(previous["sources"])
                   if src.get("enabled", True)}
    original, current, inputs = [], [], []
    baseline = [("", src["upstream_revision"]) for src in previous["sources"]]
    failures, disabled = [], set()

    def skip(i, source, error):
        ecosystem, url = source_key(source)
        print(f"Skipping {ecosystem} ({url}): {error}", file=sys.stderr)
        failures.append((ecosystem, url, str(error)))
        disabled.add(i)

    published_names = {name for (name, _), _ in releases(root)} if quarantine else set()
    changed = any(published_names.issuperset(entry["dependencies"]) for entry in quarantine)
    for i, source in enumerate(config["sources"]):
        ecosystem, url = source_key(source)
        retry = pending.get((ecosystem, url)) if mode == "incremental" else None
        revision, data = retry or source["upstream_revision"], None
        override = OVERRIDES.get(ecosystem)
        old = old_sources.get((ecosystem, url))
        if ((mode == "incremental" and (ecosystem, url) in pending)
                or (not has_applied and override and config.get(override))):
            old = None
        enabled = source.get("enabled", True)
        if enabled and not offline:
            try:
                revision, data = probe_source(source, retry, cache)
            except SOURCE_ERRORS as error:
                skip(i, source, error)
        here = root / source["path"] if offline else Path("sources") / str(i)
        original.append((source["path"], revision))
        current.append((here, revision))
        if enabled and i not in disabled:
            changed |= old is None or revision != old[1]["upstream_revision"]
            changed |= override is not None and config.get(override, {}) != previous.get(override, {})
            inputs.append((i, source, revision, data, here, old))

    if changed or mode == "full" or run_unchanged:
        for i, source, revision, data, here, old in inputs:
            old_revision = old[1]["upstream_revision"] if old else ""
            prior = Path("baseline") / str(old[0]) if old else None
            if old and revision == old_revision:
                baseline[old[0]] = (here, old_revision)
            if offline:
                continue
            try:
                if stage_source(source, revision, data, work / here, old_revision,
                                work / prior if prior is not None else None, cache):
                    baseline[old[0]] = (prior, old_revision)
            except SOURCE_ERRORS as error:
                skip(i, source, error)
                if old:
                    baseline[old[0]] = ("", old_revision)
    (work / "next.toml").write_text(config_text(text, original))
    (work / "current.toml").write_text(config_text(text, current, disabled))
    write(work / DISCOVERY_FAILURES, failures)
    blocks = re.split(r"(?m)^\[\[sources\]\]$", config_text(prior_text, baseline))
    (work / "baseline.toml").write_text("[[sources]]".join(
        [blocks[0]] + [block for block, (path, rev), src in zip(blocks[1:], baseline, previous["sources"])
                       if rev and (path or mode == "full") and source_key(src) not in replay]
    ))
    return changed


def plan(root, candidate, revision, mode, day, limit):
    old = dict(releases(root))
    record = load(root / RECORD, {})
    source = old if mode == "revalidate" else dict(releases(candidate, published=False))
    missing = missing_dependencies(source, old)
    eligible = set()
    for item, release in source.items():
        if mode == "revalidate":
            if bucket(*item) != day:
                continue
        elif item in old:
            if old[item] != release:
                raise ValueError(f"candidate modified published release {item}")
            continue
        if item in missing:
            continue
        eligible.add(item)
    if mode == "revalidate":
        indexed = releases_by_name(old)
        keys = {item: validation_keys(source[item], revision,
                                     validation_dependencies(item, source[item], indexed, {}))
                for item in eligible}
        selected = {item for item in eligible if not quarantined(record, keys[item])}
    else:
        graph, keys, _ = validation_plan(source, old, eligible, revision, record)
        selected = set()
        for item in source:
            if len(selected) == limit:
                break
            if item in graph and item not in selected:
                closure = dependency_closure(item, graph)
                if len(selected | closure) <= limit:
                    selected.update(closure)
    return [{"name": name, "version": version, "keys": keys[name, version],
             "todo": [p for p in PLATFORMS if mode == "revalidate" or record.get(keys[name, version][p]) != "pass"]}
            for name, version in source if (name, version) in selected]


def commit_validation_snapshot(root, shelf):
    shutil.copyfile(root / ".gitattributes", shelf / ".gitattributes")
    run("git", "init", "-q", "--object-format=sha256", "-b", "main", str(shelf))
    run("git", "-C", str(shelf), "add", "--", ".gitattributes", "git-index", "packages")
    run("git", "-C", str(shelf), "-c", "user.name=Dorn", "-c",
        "user.email=registry@example.invalid", "commit", "-qm", "Validation snapshot")


def run_validation(*args, timeout, **kwargs):
    if sys.platform != "win32":
        return run(*args, timeout=timeout, **kwargs)

    with subprocess.Popen(args, **kwargs) as process:
        try:
            status = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            # Kill compiler descendants while Dorn is still available as the tree root.
            try:
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                               stdout=kwargs["stdout"], stderr=subprocess.STDOUT)
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait()
            raise
        if status:
            raise subprocess.CalledProcessError(status, args)


def append_build_errors(cache, log):
    build = cache / "build"
    if not build.is_dir():
        return
    for path in sorted(build.glob("*/build/dorn-*.log")):
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(cache.resolve()):
            continue
        count = 0
        with path.open("rb") as source:
            for line in source:
                if re.search(rb"\berror\b|^FAILED:", line, re.IGNORECASE):
                    if count == 0:
                        log.write(f"\nFirst errors from {path.relative_to(cache)}:\n".encode())
                    log.write(line[:4096].rstrip(b"\r\n") + b"\n")
                    count += 1
                    if count == 8:
                        break


def validate(root, candidate, plan_path, dorn, index, platform, output):
    record = {}
    published = dict(releases(root))
    proposed = dict(releases(candidate, published=False))
    entries = load(plan_path)
    planned = [identity(entry["name"], entry["version"]) for entry in entries]
    batch = {item: proposed[item] for item in planned if item not in published}
    graph = proposed_dependencies(proposed, published, batch)
    if graph.keys() != batch.keys():
        raise ValueError("planned release is missing a viable dependency")
    reports = output.parent / "logs"
    reports.mkdir(parents=True, exist_ok=True)
    write(output, record)
    for i, (item, entry) in enumerate(zip(planned, entries, strict=True)):
        if platform not in entry["todo"]:
            continue
        with tempfile.TemporaryDirectory() as tmp, (reports / f"{i}.log").open("wb") as log:
            temp = Path(tmp)
            shelf = temp / "registry"
            for dirname in ("packages", "git-index"):
                if (root / dirname).is_dir():
                    shutil.copytree(root / dirname, shelf / dirname)
            try:
                name, version = item
                for planned_item in sorted(dependency_closure(item, graph) & batch.keys()):
                    copy_release(candidate, shelf, planned_item, batch[planned_item])
                path = shelf / "packages" / name / "index.json"
                shard = load(path, load(shelf / "git-index/v1/packages" / f"{name}.json"))
                requirement = version.split("+", 1)[0]
                adjusted = False
                for release in shard["versions"]:
                    if release["version"].split("+", 1)[0] != requirement:
                        continue
                    yanked = release["version"] != version
                    adjusted |= yanked != release["yanked"]
                    release["yanked"] = yanked
                if adjusted or batch:
                    write(path, shard)
                    (shelf / "git-index/v1/manifest.json").unlink(missing_ok=True)
                    run(index, "build", "--root", str(shelf), "--registry", REGISTRY,
                        "--previous", str(root), stdout=log, stderr=subprocess.STDOUT)
                commit_validation_snapshot(root, shelf)
                (temp / "dorn.toml").write_text(
                    '[package]\nname = "registry-validation"\nversion = "1.0.0"\n'
                    f'[registries.default]\nprotocol = "git"\nindex = "{shelf.as_uri()}"\n'
                    f'[dependencies]\n"{name}" = {{ version = "={requirement}", registry = "default" }}\n'
                )
                # Keep workflow commands and inherited Actions metadata out of upstream processes.
                env = {k: v for k, v in os.environ.items()
                       if not k.upper().startswith(("GITHUB_", "ACTIONS_", "RUNNER_"))}
                args = (dorn, "--cache-dir", str(temp / "cache"), "--allow-unsandboxed")
                kwargs = dict(cwd=temp, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=600)
                run_validation(*args, "lock", **kwargs)
                with (temp / "dorn.lock").open("rb") as locked:
                    if not any((p["name"], p["version"]) == item for p in tomllib.load(locked)["package"]):
                        raise ValueError(f"lockfile does not contain {name}@{version}")
                run_validation(*args, "build", **kwargs)
            # shortcut: trust unsandboxed hosted-runner results; a forged pass only lists a release pinned to its upstream archive hash. Add sandboxing if publication ever trusts build outputs.
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError) as error:
                log.write(f"\n{error}\n".encode())
                try:
                    append_build_errors(temp / "cache", log)
                except OSError as log_error:
                    log.write(f"Could not read build diagnostics: {log_error}\n".encode())
                record[entry["keys"][platform]] = "fail"
            else:
                record[entry["keys"][platform]] = "pass"
            write(output, record)


def finalize(root, candidate, entries, results, mode, dry_run_record=None):
    record = load(root / RECORD, {})
    proposed = dict(releases(candidate, published=False))
    failures, accepted = [], []
    if mode != "revalidate":
        failures.extend(f"{name}@{version}: {missing_dependency_reason(deps)}" for (name, version), deps in
                        sorted(missing_dependencies(proposed, dict(releases(root))).items()))
    for entry in entries:
        item = identity(entry["name"], entry["version"])
        for platform in entry["todo"]:
            validation_key = entry["keys"][platform]
            result = results.get(platform, {}).get(validation_key)
            if result is None and dry_run_record is not None:
                result = "missing"
            elif result not in ("pass", "fail"):
                raise ValueError(f"missing {platform} validation for {item}")
            record[validation_key] = result
        failed = [p for p, k in entry["keys"].items() if record.get(k) == "fail"]
        missing = [p for p, k in entry["keys"].items() if record.get(k) not in ("pass", "fail")]
        if failed or missing:
            reasons = []
            if failed:
                reasons.append(f"build validation failed on {', '.join(failed)}")
            if missing:
                reasons.append(f"missing build validation on {', '.join(missing)}")
            failures.append(f"{item[0]}@{item[1]}: {'; '.join(reasons)}")
        elif mode != "revalidate":
            accepted.append(item)
    if accepted:
        published = dict(releases(root))
        batch = {identity(entry["name"], entry["version"]) for entry in entries} - published.keys()
        graph = proposed_dependencies(proposed, published, batch)
        if graph.keys() != batch:
            raise ValueError("planned release is missing a viable dependency")
        indexed = releases_by_name(published)
        ready = set(accepted)
        while True:
            blocked = {item: min(graph[item] - ready) for item in sorted(ready) if graph[item] - ready}
            for (name, version), (dep, dep_version) in blocked.items():
                failures.append(f"{name}@{version}: pending proposed dependency {dep}@{dep_version}")
            if blocked:
                ready.difference_update(blocked)
                continue
            changed = set()
            for item in sorted(ready):
                closure = dependency_closure(item, graph) - {item}
                tested = validation_dependencies(item, proposed[item], indexed,
                                                 {dep: proposed[dep] for dep in closure})
                available = validation_dependencies(item, proposed[item], indexed,
                                                    {dep: proposed[dep] for dep in ready - {item}})
                if tested != available:
                    changed.add(item)
                    failures.append(f"{item[0]}@{item[1]}: dependency candidates changed; revalidation required")
            if not changed:
                break
            ready.difference_update(changed)
        accepted = [item for item in accepted if item in ready]
        if dry_run_record is None:
            for item in accepted:
                copy_release(candidate, root, item, proposed[item])
    if dry_run_record is not None:
        write(dry_run_record, record)
    elif entries:
        write(root / RECORD, record)
    return accepted, failures


def advance_checkpoint(root, work, candidate, accepted, revision):
    published = dict(releases(root))
    proposed = dict(releases(candidate, published=False))
    published.update((item, proposed[item]) for item in accepted)
    record = load(root / RECORD, {})
    missing = missing_dependencies(proposed, published)
    graph, _, failed = validation_plan(proposed, published, proposed.keys() - published.keys() - missing.keys(),
                                       revision, record)
    pending, blocked = set(), set()
    skipped = {(ecosystem, url) for ecosystem, url, _ in load(work / DISCOVERY_FAILURES, [])}
    quarantine = {(entry["name"], entry["version"]): entry
                  for entry in load(root / MISSING_DEPENDENCIES, [])
                  if any(tuple(source) in skipped for source in entry["sources"])}
    for item in proposed:
        if item in published or (item in failed and item not in missing):
            continue
        name, version = item
        provenance = load(candidate / "import/provenance" / f"{name}.json")["versions"][version]
        sources = {source_key(source) for source in provenance["candidates"]}
        if item in missing:
            quarantine[item] = {"name": name, "version": version, "dependencies": missing[item],
                                "reason": missing_dependency_reason(missing[item]), "sources": sorted(sources)}
        else:
            retry = pending if item in graph else blocked
            retry.update(sources)
    if quarantine:
        write(root / MISSING_DEPENDENCIES, [quarantine[item] for item in sorted(quarantine)])
    else:
        (root / MISSING_DEPENDENCIES).unlink(missing_ok=True)
    text = (work / "next.toml").read_text()
    config_path, applied = root / "import/config.toml", root / APPLIED_CONFIG
    prior = applied if applied.is_file() else config_path
    old = ({source_key(src): src["upstream_revision"] for src in tomllib.loads(prior.read_text()).get("sources", [])}
           if prior.is_file() else {})
    sources = tomllib.loads(text).get("sources", [])
    prior_retries = {(ecosystem, url): revision for ecosystem, url, revision in load(root / PENDING_SOURCES, [])}
    retries = {key: prior_retries.get(key) for key in skipped}
    retries.update((source_key(src), src["upstream_revision"]) for src in sources if source_key(src) in pending)
    retries.update(dict.fromkeys(blocked - pending))
    unchanged = skipped | pending | blocked
    checkpoint = config_text(text, [
        (src["path"], old.get(source_key(src), src["upstream_revision"])
         if source_key(src) in unchanged else src["upstream_revision"])
        for src in sources
    ])
    config_path.write_text(checkpoint)
    applied.write_text(checkpoint)
    if retries:
        write(root / PENDING_SOURCES, [(*key, retries[key]) for key in sorted(retries)])
    else:
        (root / PENDING_SOURCES).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("discover", "plan", "validate", "finalize"))
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--mode", choices=("incremental", "full", "revalidate"), required=True)
    parser.add_argument("--revision")
    parser.add_argument("--platform", choices=PLATFORMS)
    parser.add_argument("--dorn", default="dorn")
    parser.add_argument("--index", default="dorn-index")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--snapshot-cache", type=Path)
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--run-unchanged", action="store_true", help="Stage inputs even if an incremental run has no changes")
    parser.add_argument("--dry-run", action="store_true", help="Use a scratch snapshot cache and leave the registry unchanged")
    args = parser.parse_args()
    root, work = args.root.resolve(), args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    candidate, plan_path = work / "candidate", work / "plan.json"
    if args.command == "discover":
        changed = args.mode != "incremental"
        if args.mode != "revalidate":
            cache = (work.with_name(work.name + "-dry-run-source-metadata-cache")
                     if args.dry_run else args.snapshot_cache)
            changed = discover(root, work, args.mode, args.offline, cache,
                               run_unchanged=args.run_unchanged) or changed or args.run_unchanged
        print(str(changed).lower())
    elif args.command == "plan":
        if args.limit < 1 or not args.revision:
            parser.error("plan requires --revision and a positive --limit")
        day = (dt.datetime.now(dt.timezone.utc).date() - dt.date(1970, 1, 1)).days % 30
        entries = plan(root, candidate, args.revision, args.mode, day, args.limit)
        write(plan_path, entries)
        print(len(entries))
    elif args.command == "validate":
        validate(root, candidate, plan_path, args.dorn, args.index, args.platform,
                 work / "results" / args.platform / "result.json")
    else:
        if args.mode != "revalidate" and not args.dry_run and not args.revision:
            parser.error("finalize requires --revision when advancing import checkpoints")
        accepted, failures = finalize(
            root, candidate, load(plan_path),
            {p: load(work / "results" / p / "result.json", {}) for p in PLATFORMS}, args.mode,
            dry_run_record=work / RECORD.name if args.dry_run else None,
        )
        if args.mode != "revalidate" and not args.dry_run:
            advance_checkpoint(root, work, candidate, accepted, args.revision)
        (work / "failures.txt").write_text("\n".join(failures) + ("\n" if failures else ""))
        status = "Would accept" if args.dry_run else "Accepted"
        print(f"{status} {len(accepted)} releases; {len(failures)} did not pass.")


if __name__ == "__main__":
    main()
