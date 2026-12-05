import os
from pathlib import Path
import subprocess
import sys


repo, revision, destination = sys.argv[1:]
git = ["git", "--no-replace-objects", "-C", repo]
root = Path(destination)
root.mkdir(parents=True, exist_ok=True)
entries = subprocess.check_output([*git, "ls-tree", "-r", "-z", revision, "--"])
for entry in entries.split(b"\0")[:-1]:
    metadata, name = entry.split(b"\t", 1)
    mode, kind, oid = metadata.split()
    if any(part.lower() in (b"", b".", b"..", b".git") for part in name.split(b"/")):
        sys.exit(f"unsafe Git tree path: {name!r}")
    if kind != b"blob" or mode not in (b"100644", b"100755", b"120000"):
        sys.exit(f"unsupported Git tree entry: {name!r} ({metadata!r})")
    path = root / os.fsdecode(name)
    if any(parent.is_symlink() for parent in path.parents if parent.is_relative_to(root)):
        sys.exit(f"unsafe Git tree parent: {name!r}")
    path.parent.mkdir(parents=True, exist_ok=True)
    blob = [*git, "cat-file", "blob", oid.decode("ascii")]
    if mode == b"120000":
        path.symlink_to(os.fsdecode(subprocess.check_output(blob)))
    else:
        with path.open("xb") as file:
            subprocess.run(blob, stdout=file, check=True)
        if mode == b"100755":
            path.chmod(0o755)
