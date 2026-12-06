"""Materialize metadata only; never evaluate recipes or unpack source trees."""

from concurrent.futures import ThreadPoolExecutor
from configparser import ConfigParser
from hashlib import sha256
from io import BytesIO
import json
import lzma
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen


def download(url, limit, missing=False):
    try:
        with urlopen(url, timeout=60) as response:
            data = response.read(limit + 1)
    except HTTPError as error:
        if missing and error.code == 404:
            return None
        raise
    if len(data) > limit:
        raise ValueError(f"snapshot file too large: {url}")
    return data


def cached(cache, key, load, target):
    path = cache / key
    if not path.exists():
        data = load()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"" if data is None else b"+" + data)
    payload = path.read_bytes()
    if payload:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload[1:])


def materialize_all(worker, tasks, workers=12):
    with ThreadPoolExecutor(max_workers=workers) as pool:
        try:
            for _ in pool.map(worker, tasks):
                pass
        except BaseException:
            pool.shutdown(cancel_futures=True)
            raise


def arch_slug(name):
    return name.replace("+", "plus")


def arch_download(request):
    for attempt in range(4):
        try:
            return download(request, 16 * 1024 * 1024)
        except HTTPError as error:
            if attempt == 3 or not (error.code == 429 or 500 <= error.code < 600):
                raise
            delay = error.headers.get("Retry-After", "")
            delay = int(delay) if delay.isdecimal() else 0
            if delay > 60:
                raise
            time.sleep(max(2 ** attempt, delay))


def arch_blobs(packages):
    projects = []
    for i, (name, revision) in enumerate(packages):
        path = json.dumps(f"archlinux/packaging/packages/{arch_slug(name)}")
        projects.append(f'p{i}:project(fullPath:{path}){{repository{{'
                        f'blobs(paths:[".SRCINFO"],ref:"{revision}"){{nodes{{rawBlob}}}}}}}}')
    request = Request("https://gitlab.archlinux.org/api/graphql",
                      json.dumps({"query": "{" + "".join(projects) + "}"}).encode(),
                      {"Content-Type": "application/json"})
    response = json.loads(arch_download(request))
    if response.get("errors"):
        raise ValueError(f"Arch metadata query failed: {response['errors']}")
    for i in range(len(packages)):
        project = response["data"][f"p{i}"]
        nodes = project["repository"]["blobs"]["nodes"] if project else []
        yield nodes[0]["rawBlob"].encode() if nodes else None


def materialize_arch(index, target, cache):
    packages = set()
    for channel in ("core-any", "core-x86_64", "extra-any", "extra-x86_64"):
        for entry in (index / channel).iterdir():
            name, _, _, revision = entry.read_text().split()
            if not re.fullmatch(r"[a-z0-9@_+-][a-z0-9@._+-]*", name) or not re.fullmatch(r"[a-f0-9]{40}", revision):
                raise ValueError(f"invalid Arch state entry: {entry}")
            packages.add((name, revision))

    def key(name, revision):
        return Path("arch", revision, arch_slug(name), ".SRCINFO")

    def copy(name, revision, blob=None):
        cached(cache, key(name, revision), lambda: blob, target / name / revision / ".SRCINFO")

    missing = []
    for name, revision in sorted(packages):
        if (cache / key(name, revision)).exists():
            copy(name, revision)
        else:
            missing.append((name, revision))

    # Twelve projects stay below GitLab's unauthenticated GraphQL complexity limit (200).
    for i in range(0, len(missing), 12):
        if i:
            time.sleep(1)
        batch = missing[i:i + 12]
        for (name, revision), blob in zip(batch, arch_blobs(batch), strict=True):
            copy(name, revision, blob)


def materialize_git(ecosystem, index, target, cache):
    target.mkdir(parents=True)
    if ecosystem == "arch":
        materialize_arch(index, target, cache)
        return
    modules = ConfigParser(interpolation=None)
    with (index / ".gitmodules").open() as config:
        modules.read_file(config)
    urls = {modules[section]["path"]: modules[section]["url"] for section in modules.sections()}
    tasks = []
    entries = subprocess.check_output(["git", "-C", index, "ls-tree", "HEAD:feedstocks"], text=True)
    for line in entries.splitlines():
        match = re.fullmatch(r"160000 commit ([0-9a-f]{40})\t([A-Za-z0-9_.-]+)", line)
        if not match or match[2] in (".", ".."):
            raise ValueError(f"invalid conda-forge feedstock gitlink: {line!r}")
        revision, name = match.groups()
        repo = re.fullmatch(r"https://github\.com/conda-forge/([A-Za-z0-9_.-]+-feedstock)\.git",
                            urls[f"feedstocks/{name}"])
        if not repo:
            raise ValueError(f"invalid conda-forge feedstock URL: {name}")
        tasks.append((name, revision, repo[1]))

    def recipe(task):
        name, revision, repo = task
        endpoint = f"https://raw.githubusercontent.com/conda-forge/{repo}/{revision}/recipe"
        directory = target / name / "recipe"
        def get(filename):
            cached(cache, Path(ecosystem, revision, name, filename),
                   lambda: download(f"{endpoint}/{filename}", 2 * 1024 * 1024, missing=True),
                   directory / filename)
        get("recipe.yaml")
        if not (directory / "recipe.yaml").exists():
            get("meta.yaml")

    materialize_all(recipe, tasks)


def debian_sources(url):
    data = download(url, 32 * 1024 * 1024)
    with lzma.open(BytesIO(data)) as file:
        sources = file.read(128 * 1024 * 1024 + 1)
    if len(sources) > 128 * 1024 * 1024:
        raise ValueError("decompressed Debian Sources index too large")
    return sha256(data).hexdigest(), sources


def materialize_debian(sources, target, cache):
    target.mkdir(parents=True)
    (target / "Sources").write_bytes(sources)
    tasks = []
    for stanza in sources.decode().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in stanza.splitlines()
                      if re.match(r"^[A-Za-z-]+: ", line))
        # Native and legacy sources have no separate Debian metadata tarball.
        if fields.get("Format") != "3.0 (quilt)":
            continue
        name, version, directory = (fields[key] for key in ("Package", "Version", "Directory"))
        files = re.search(r"^Checksums-Sha256:\s*\n((?: [^\n]+\n?)+)", stanza, re.M)
        if not re.fullmatch(r"[a-z0-9][a-z0-9+.-]*", name) or not re.fullmatch(r"[0-9][A-Za-z0-9:.+~-]*", version):
            raise ValueError(f"invalid Debian source identity: {name} {version}")
        if not re.fullmatch(r"pool/main/[a-z0-9]+/[a-z0-9][a-z0-9+.-]*", directory):
            raise ValueError(f"invalid Debian pool path: {directory}")
        matches = re.findall(r"^ ([0-9a-f]{64}) (\d+) ([A-Za-z0-9_+.~:-]+\.debian\.tar\.(?:xz|gz|bz2))$",
                             files[1] if files else "", re.M)
        if len(matches) == 1:
            pin, size, filename = matches[0]
            if int(size) > 1024 * 1024 * 1024:
                raise ValueError(f"Debian metadata archive exceeds 1 GiB: {filename}")
            tasks.append((name, version, f"https://deb.debian.org/debian/{directory}/{quote(filename)}", pin, int(size)))

    def metadata(task):
        name, version, url, pin, size = task
        path = cache / "debian" / pin
        if not path.exists():
            with tempfile.TemporaryDirectory(dir=cache) as tmp:
                dest = Path(tmp) / "metadata"
                dest.mkdir()
                with tempfile.TemporaryFile() as data:
                    with urlopen(url, timeout=60) as response:
                        digest = sha256()
                        while chunk := response.read(1024 * 1024):
                            if data.tell() + len(chunk) > size:
                                raise ValueError(f"unexpected Debian archive size: {url}")
                            digest.update(chunk)
                            data.write(chunk)
                    if data.tell() != size or digest.hexdigest() != pin:
                        raise ValueError(f"Debian archive does not match Sources SHA-256: {url}")
                    data.seek(0)
                    with tarfile.open(fileobj=data, mode="r|*") as archive:
                        for member in archive:
                            if member.offset > 1024 * 1024 * 1024:
                                raise ValueError(f"Debian archive expands beyond 1 GiB: {url}")
                            filename = member.name.removeprefix("./")
                            if member.isfile() and filename in {"debian/watch", "debian/copyright", "debian/rules"}:
                                if member.size > 2 * 1024 * 1024:
                                    continue
                                (dest / Path(filename).name).write_bytes(archive.extractfile(member).read())
                path.parent.mkdir(parents=True, exist_ok=True)
                if not path.exists():
                    dest.rename(path)
        if (path / "watch").is_file():
            output = target / "metadata" / name / version.replace(":", "_") / "debian"
            output.mkdir(parents=True)
            for file in path.iterdir():
                (output / file.name).write_bytes(file.read_bytes())

    materialize_all(metadata, tasks)
