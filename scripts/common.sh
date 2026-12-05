shopt -s nullglob

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT

base=
if [[ -n ${VALIDATE_BASE:-} ]]; then
    if ! base=$(git -C "$root" rev-parse --verify --end-of-options "${VALIDATE_BASE}^{commit}"); then
        printf 'cannot resolve VALIDATE_BASE: %s\n' "$VALIDATE_BASE" >&2
        exit 1
    fi
elif git -C "$root" rev-parse --verify --quiet 'refs/remotes/origin/main^{commit}' >/dev/null; then
    base=$(git -C "$root" merge-base HEAD refs/remotes/origin/main) || {
        status=$?
        if (( status != 1 )); then
            exit "$status"
        fi
    }
fi
previous="$tmp/previous"
if [[ -n "$base" ]]; then
    mkdir -- "$previous"
    git -C "$root" archive "$base" | tar -xf - -C "$previous"
    printf 'published baseline: %s\n' "$base"
else
    echo 'no published baseline: no merge-base with origin/main; skipping snapshot history checks'
fi

# Keep the exact maintainer revision pinned, not a moving branch.
dorn_rev=953116cb438a75f125ad38f6ef39599ca52c021488b3cbcff3f28c947a379691
if [[ -n ${DORN_INDEX:-} ]]; then
    dorn_index=$(command -v -- "$DORN_INDEX")
else
    git init -q --object-format=sha256 "$tmp/dorn"
    git -C "$tmp/dorn" fetch --no-tags --depth=1 https://github.com/dorn-project/dorn.git "$dorn_rev"
    git -C "$tmp/dorn" checkout --quiet --detach "$dorn_rev"
    cargo build --locked --manifest-path "$tmp/dorn/Cargo.toml" \
        --package dorn-index --bin dorn-index --target-dir "$tmp/target"
    dorn_index="$tmp/target/debug/dorn-index"
fi

has_index() {
    [[ -e "$1/index/v2" || -L "$1/index/v2" ]]
}

has_snapshot() {
    [[ -e "$1/index/v2/manifest.json" || -L "$1/index/v2/manifest.json" ||
       -e "$1/index/v2/manifest.sig.json" || -L "$1/index/v2/manifest.sig.json" ]]
}

registry=https://github.com/dorn-project/registry

trust_args() {
    local pin
    if [[ -L "$previous/keys" || -L "$previous/keys/production" ]]; then
        echo 'production: baseline pin directories must not be symlinks' >&2
        return 1
    fi
    local pins=("$previous"/keys/production/*.pin)
    if (( ${#pins[@]} == 0 )) &&
        [[ -e "$previous/keys/staging.pub" || -L "$previous/keys/staging.pub" ]]; then
        pins=("$previous/keys/staging.pub")
    fi
    if (( ${#pins[@]} == 0 )); then
        if [[ -z ${DORN_REGISTRY_BOOTSTRAP_PIN:-} ]]; then
            echo 'production: no baseline pins; set DORN_REGISTRY_BOOTSTRAP_PIN out of band' >&2
            return 1
        fi
        printf '%s\n' "$DORN_REGISTRY_BOOTSTRAP_PIN" >"$tmp/bootstrap.pin"
        pins=("$tmp/bootstrap.pin")
    fi
    trusted=()
    for pin in "${pins[@]}"; do
        if [[ ! -f "$pin" || -L "$pin" ]]; then
            printf '%s: expected a regular verification pin\n' "$pin" >&2
            return 1
        fi
        trusted+=(--trusted-key "$pin")
    done
}

copy_snapshot() {
    local source=$1 work=$2
    mkdir -p -- "$work"
    if [[ -e "$source/index" || -L "$source/index" ]]; then
        cp -a -- "$source/index" "$work/"
    fi
    if [[ -e "$source/packages" || -L "$source/packages" ]]; then
        cp -a -- "$source/packages" "$work/"
    fi
}

import_shards() {
    # Published importer shards double as authoring inputs in the temp checkout.
    python3 - "$1" "$previous" <<'PY'
import shutil
import sys
from pathlib import Path

work = Path(sys.argv[1])
previous = Path(sys.argv[2])
shards = work / "index/v2/packages"
for path in (work / "packages", work / "index", shards.parent, shards):
    if path.is_symlink():
        sys.exit(f"{path}: expected a real directory")
for shard in shards.rglob("*.json"):
    relative = shard.relative_to(shards)
    target = work / "packages" / relative.with_suffix("") / "index.json"
    if not shard.is_file() or shard.is_symlink() or any(
        path.is_symlink() for path in (target, *target.parents) if path.is_relative_to(work)
    ):
        sys.exit(f"{shard}: expected a regular file in real directories")
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(shard, target)
    elif not target.is_file():
        sys.exit(f"{target}: expected a regular file")
    else:
        contents = shard.read_bytes()
        old = previous / shards.relative_to(work) / relative
        if target.read_bytes() != contents and (not old.is_file() or old.read_bytes() != contents):
            sys.exit(f"{relative}: generated shard diverges from {target}; reconcile the inputs before publishing")
PY
}

manifest_fields() {
    python3 - "$1" <<'PY'
import json
import sys

with open(sys.argv[1], "rb") as f:
    manifest = json.load(f)
values = [manifest[k] for k in ("sequence", "issued_at", "expires_at")]
if any(type(value) is not int for value in values):
    sys.exit(f"{sys.argv[1]}: expected integer sequence, issued_at and expires_at")
print(*values)
PY
}
