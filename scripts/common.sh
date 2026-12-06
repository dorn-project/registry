shopt -s nullglob

tool_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
root=$tool_root
if (( $# != 0 )); then
    if [[ $# != 2 || $1 != --registry ]]; then
        printf 'usage: %s [--registry <candidate-checkout>]\n' "${0##*/}" >&2
        exit 1
    fi
    root=$(CDPATH= cd -- "$2" && pwd -P)
fi
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT

if [[ ${use_published_main:-0} == 1 && -z ${VALIDATE_BASE:-} ]]; then
    git -C "$tool_root" fetch --no-tags origin '+refs/heads/main:refs/remotes/origin/main'
    VALIDATE_BASE=refs/remotes/origin/main
fi

if [[ -n ${VALIDATE_BASE:-} ]]; then
    if [[ $VALIDATE_BASE =~ ^[0-9a-f]{64}$ ]]; then
        base=$VALIDATE_BASE
    elif ! base=$(git --no-replace-objects -C "$tool_root" rev-parse --verify --end-of-options "${VALIDATE_BASE}^{commit}"); then
        printf 'cannot resolve VALIDATE_BASE: %s\n' "$VALIDATE_BASE" >&2
        exit 1
    fi
elif ! base=$(git --no-replace-objects -C "$tool_root" rev-parse --verify --quiet refs/remotes/origin/main); then
    echo 'no trusted baseline: fetch origin/main in the tooling checkout or set VALIDATE_BASE to a trusted commit' >&2
    exit 1
fi
index_root=git-index
snapshot_format=1
index_dir="$index_root/v$snapshot_format"
manifest_path="$index_dir/manifest.json"

previous="$tmp/previous"
if [[ "$root" == "$tool_root" ]]; then
    python3 "$tool_root/scripts/materialize-tree.py" "$tool_root" "$base^{commit}" "$previous"
elif ! python3 "$tool_root/scripts/materialize-tree.py" "$tool_root" "$base^{commit}" "$previous" 2>"$tmp/base.log"; then
    git init -q --bare --object-format=sha256 "$tmp/base.git"
    if ! git --no-replace-objects -C "$tmp/base.git" -c fetch.fsckObjects=true fetch \
        --no-tags --no-write-fetch-head --no-recurse-submodules "$root" "$base"; then
        cat "$tmp/base.log" >&2
        exit 1
    fi
    previous="$tmp/previous-from-candidate"
    python3 "$tool_root/scripts/materialize-tree.py" "$tmp/base.git" "$base^{commit}" "$previous"
fi
printf 'published baseline: %s\n' "$base"

# Keep the exact maintainer revision pinned, not a moving branch.
dorn_rev=d4cd573e78cfe26421dd520334db4995e191641a8480b887dcf292d52451d85b
if [[ -n ${DORN_INDEX:-} ]]; then
    dorn_index=$(command -v -- "$DORN_INDEX")
else
    git init -q --object-format=sha256 "$tmp/dorn"
    git -C "$tmp/dorn" fetch --no-tags --depth=1 https://github.com/dorn-project/dorn.git "$dorn_rev"
    git -C "$tmp/dorn" checkout --quiet --detach "$dorn_rev"
    (
        cd -P -- "$tmp"
        if [[ "$PWD/" == "${root%/}/"* ]]; then
            echo 'Cargo build directory must be outside the candidate checkout; set TMPDIR accordingly' >&2
            exit 1
        fi
        cargo build --locked --manifest-path dorn/Cargo.toml \
            --package dorn-index --bin dorn-index --target-dir target
    )
    dorn_index="$tmp/target/debug/dorn-index"
fi

registry=https://github.com/dorn-project/registry

copy_snapshot() {
    local source=$1 work=$2
    mkdir -p -- "$work"
    if [[ -e "$source/$index_root" || -L "$source/$index_root" ]]; then
        cp -a -- "$source/$index_root" "$work/"
    fi
    if [[ -e "$source/packages" || -L "$source/packages" ]]; then
        cp -a -- "$source/packages" "$work/"
    fi
}

import_shards() {
    python3 - "$1" "$previous" "$index_dir" <<'PY'
import os
import shutil
import sys
from pathlib import Path

work = Path(sys.argv[1])
previous = Path(sys.argv[2])
shards = work / sys.argv[3] / "packages"
for path in (work / "packages", shards.parent.parent, shards.parent, shards):
    if path.is_symlink():
        sys.exit(f"{path}: expected a real directory")
for shard in shards.rglob("*.json"):
    relative = shard.relative_to(shards)
    target = work / "packages" / relative.with_suffix("") / "index.json"
    old = previous / shards.relative_to(work) / relative
    if not shard.is_file() or shard.is_symlink() or any(
        path.is_symlink() for path in (target, *target.parents) if path.is_relative_to(work)
    ):
        sys.exit(f"{shard}: expected a regular file in real directories")
    if not target.exists():
        if old.is_file() and not old.is_symlink():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(shard, target)
        else:
            shard.unlink()
            sys.stdout.buffer.write(os.fsencode(shard.relative_to(work)) + b"\0")
    elif not target.is_file():
        sys.exit(f"{target}: expected a regular file")
    else:
        contents = shard.read_bytes()
        if target.read_bytes() != contents and (not old.is_file() or old.read_bytes() != contents):
            sys.exit(f"{relative}: generated shard diverges from {target}; reconcile the inputs before publishing")
PY
}
