import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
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


def key(release, revision, platform):
    # Include build options, dependencies, and strip count alongside recipe/patch digests.
    return digest([
        release["source"]["blake3"], release["source"]["strip_components"],
        release["build"], release["dependencies"], release["features"], revision, platform,
    ])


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


def config_text(text, sources):
    blocks = re.split(r"(?m)^\[\[sources\]\]$", text)
    if len(blocks) != len(sources) + 1:
        raise ValueError("expected one [[sources]] block per source")
    for i, (path, revision) in enumerate(sources, 1):
        for field, value in (("path", path), ("upstream_revision", revision)):
            blocks[i], count = re.subn(rf"(?m)^{field}\s*=.*$", lambda _: f"{field} = {json.dumps(str(value))}", blocks[i])
            if count != 1:
                raise ValueError(f"invalid {field} in source {i}")
    return "[[sources]]".join(blocks)


def checkout(url, revision, target):
    target.mkdir(parents=True)
    run("git", "init", "-q", str(target))
    run("git", "-C", str(target), "fetch", "-q", "--no-tags", "--depth=1", url, revision)
    run("git", "-C", str(target), "checkout", "-q", "--detach", "FETCH_HEAD")


def discover(root, work, mode, offline, cache=None):
    if cache is None:
        cache = work.parent / "source-metadata-cache"
    if not offline:
        cache.mkdir(parents=True, exist_ok=True)
    text = (root / "import/config.toml").read_text()
    sources = tomllib.loads(text)["sources"]
    original, current, baseline = [], [], []
    changed = False
    for i, source in enumerate(sources):
        url, old, path = (source[s] for s in ("upstream_url", "upstream_revision", "path"))
        revision = old
        here, prior = work / "sources" / str(i), work / "baseline" / str(i)
        ecosystem = source["ecosystem"]
        snapshot = SNAPSHOTS.get(ecosystem)
        prior_revision = old
        if source.get("enabled", True):
            if offline:
                here = root / path
                prior = here
            elif ecosystem == "debian":
                revision, sources_index = import_snapshots.debian_sources(url)
                if mode == "full" or revision != old:
                    import_snapshots.materialize_debian(sources_index, here, cache)
                    indices = cache / "debian-indices"
                    previous = indices / old
                    if old != revision:
                        if re.fullmatch(r"[0-9a-f]{64}", old) and previous.is_file():
                            import_snapshots.materialize_debian(previous.read_bytes(), prior, cache)
                        else:
                            prior_revision = "unavailable"
                    indices.mkdir(exist_ok=True)
                    index = indices / revision
                    index.write_bytes(sources_index)
                    for entry in indices.iterdir():
                        if entry != index and entry != previous:
                            entry.unlink()
            elif snapshot:
                here.mkdir(parents=True)
                filename, endpoint = snapshot
                with urllib.request.urlopen(endpoint, timeout=60) as response:
                    data = response.read(128 * 1024 * 1024 + 1)
                if len(data) > 128 * 1024 * 1024:
                    raise ValueError(f"snapshot too large: {endpoint}")
                revision = hashlib.sha256(data).hexdigest()
                (here / filename).write_bytes(data)
                if revision != old:
                    prior_revision = "unavailable"
            else:
                revision = run("git", "ls-remote", "--exit-code", url, "HEAD",
                               capture_output=True, text=True).stdout.split()[0]
                if mode == "full" or revision != old:
                    def materialize(revision, target):
                        if ecosystem in GIT_METADATA:
                            with tempfile.TemporaryDirectory() as temp:
                                index = Path(temp) / "index"
                                checkout(url, revision, index)
                                import_snapshots.materialize_git(ecosystem, index, target, cache)
                        else:
                            checkout(url, revision, target)
                    materialize(revision, here)
                    if revision != old and old:
                        materialize(old, prior)
            changed |= revision != old
        original.append((path, revision))
        current.append((here if offline else Path("sources") / str(i), revision))
        if mode == "full" and prior_revision == "unavailable":
            # An old moving snapshot without cached bytes is neither new nor comparable.
            baseline.append(("", old))
        else:
            baseline.append((prior if offline else Path("baseline") / str(i), prior_revision))
    (work / "next.toml").write_text(config_text(text, original))
    (work / "current.toml").write_text(config_text(text, current))
    baseline_text = config_text(text, baseline)
    blocks = re.split(r"(?m)^\[\[sources\]\]$", baseline_text)
    (work / "baseline.toml").write_text("[[sources]]".join(
        [blocks[0]] + [block for block, (_, rev) in zip(blocks[1:], baseline)
                       if rev and rev != "unavailable"]
    ))
    return changed


def plan(root, candidate, revision, mode, day, limit):
    old = dict(releases(root))
    record = load(root / RECORD, {})
    source = old.items() if mode == "revalidate" else releases(candidate, published=False)
    selected = []
    for item, release in source:
        if mode == "revalidate":
            if bucket(*item) != day:
                continue
        elif item in old:
            if old[item] != release:
                raise ValueError(f"candidate modified published release {item}")
            continue
        keys = {platform: key(release, revision, platform) for platform in PLATFORMS}
        todo = [p for p in PLATFORMS if mode == "revalidate" or record.get(keys[p]) != "pass"]
        selected.append({"name": item[0], "version": item[1], "keys": keys, "todo": todo})
    if mode == "revalidate":
        return selected
    selected.sort(key=lambda entry: any(record.get(k) == "fail" for k in entry["keys"].values()))
    return selected[:limit]


def validate(root, candidate, plan_path, dorn, index, platform, output):
    record = {}
    published = dict(releases(root))
    proposed = dict(releases(candidate, published=False))
    reports = output.parent / "logs"
    reports.mkdir(parents=True, exist_ok=True)
    for i, entry in enumerate(load(plan_path)):
        if platform not in entry["todo"]:
            continue
        item = identity(entry["name"], entry["version"])
        with tempfile.TemporaryDirectory() as tmp, (reports / f"{i}.log").open("wb") as log:
            temp = Path(tmp)
            shelf = temp / "registry"
            for dirname in ("packages", "git-index"):
                if (root / dirname).is_dir():
                    shutil.copytree(root / dirname, shelf / dirname)
            try:
                name, version = item
                if item not in published:
                    copy_release(candidate, shelf, item, proposed[item])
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
                if adjusted or item not in published:
                    write(path, shard)
                    (shelf / "git-index/v1/manifest.json").unlink(missing_ok=True)
                    run(index, "build", "--root", str(shelf), "--registry", REGISTRY,
                        "--previous", str(root), stdout=log, stderr=subprocess.STDOUT)
                run("git", "init", "-q", "--object-format=sha256", "-b", "main", str(shelf))
                run("git", "-C", str(shelf), "add", "--", "git-index", "packages")
                run("git", "-C", str(shelf), "-c", "user.name=Dorn", "-c",
                    "user.email=registry@example.invalid", "commit", "-qm", "Validation snapshot")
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
                run(*args, "lock", **kwargs)
                with (temp / "dorn.lock").open("rb") as locked:
                    if not any((p["name"], p["version"]) == item for p in tomllib.load(locked)["package"]):
                        raise ValueError(f"lockfile does not contain {name}@{version}")
                run(*args, "build", **kwargs)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError) as error:
                log.write(f"\n{error}\n".encode())
                record[entry["keys"][platform]] = "fail"
            else:
                record[entry["keys"][platform]] = "pass"
    write(output, record)


def finalize(root, candidate, entries, results, mode, dry_run_record=None):
    record = load(root / RECORD, {})
    proposed = dict(releases(candidate, published=False))
    failures, accepted = [], []
    for entry in entries:
        item = identity(entry["name"], entry["version"])
        for platform in entry["todo"]:
            validation_key = entry["keys"][platform]
            result = results[platform].get(validation_key)
            if result not in ("pass", "fail"):
                raise ValueError(f"missing {platform} validation for {item}")
            record[validation_key] = result
        failed = [p for p, k in entry["keys"].items() if record.get(k) != "pass"]
        if failed:
            failures.append(f"{item[0]}@{item[1]}: build validation failed on {', '.join(failed)}")
        elif mode != "revalidate":
            if dry_run_record is None:
                copy_release(candidate, root, item, proposed[item])
            accepted.append(item)
    if dry_run_record is not None:
        write(dry_run_record, record)
    elif entries:
        write(root / RECORD, record)
    return accepted, failures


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
    parser.add_argument("--dry-run", action="store_true", help="Write a proposed validation record without updating the registry")
    args = parser.parse_args()
    root, work = args.root.resolve(), args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    candidate, plan_path = work / "candidate", work / "plan.json"
    if args.command == "discover":
        changed = args.mode != "incremental"
        if args.mode != "revalidate":
            changed = discover(root, work, args.mode, args.offline, args.snapshot_cache) or changed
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
        accepted, failures = finalize(
            root, candidate, load(plan_path),
            {p: load(work / "results" / p / "result.json", {}) for p in PLATFORMS}, args.mode,
            dry_run_record=work / RECORD.name if args.dry_run else None,
        )
        if args.mode != "revalidate" and not args.dry_run:
            shutil.copyfile(work / "next.toml", root / "import/config.toml")
        (work / "failures.txt").write_text("\n".join(failures) + ("\n" if failures else ""))
        status = "Would accept" if args.dry_run else "Accepted"
        print(f"{status} {len(accepted)} releases; {len(failures)} did not pass.")


if __name__ == "__main__":
    main()
