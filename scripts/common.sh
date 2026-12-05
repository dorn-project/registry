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
signatures_path="$index_dir/manifest.sig.json"

has_snapshot() {
    [[ -e "$1/$manifest_path" || -L "$1/$manifest_path" ||
       -e "$1/$signatures_path" || -L "$1/$signatures_path" ]]
}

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
for prior in "$previous" "$previous/examples/golden"; do
    if has_snapshot "$prior"; then
        for required in "$prior/$manifest_path" "$prior/$signatures_path"; do
            if [[ ! -f "$required" || -L "$required" ]]; then
                printf 'published baseline: expected a regular file at %s\n' "$required" >&2
                exit 1
            fi
        done
    fi
done
printf 'published baseline: %s\n' "$base"

# Keep the exact maintainer revision pinned, not a moving branch.
dorn_rev=76bef6d5fe9ad100dbe54281c9d49acec5ba66e42652384fe107647fd7390b90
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

check_pin_dirs() {
    local keys=$1
    if [[ -L "$keys" || -L "$keys/production" ||
          ( -e "$keys" && ! -d "$keys" ) ||
          ( -e "$keys/production" && ! -d "$keys/production" ) ]]; then
        printf '%s: pin directories must be real directories\n' "$keys" >&2
        return 1
    fi
}

canonical_pin_file() {
    local pin=$1 canonical
    if [[ ! -f "$pin" || -L "$pin" ]]; then
        printf '%s: expected a regular verification pin\n' "$pin" >&2
        return 1
    fi
    canonical=$(mktemp "$tmp/pin.XXXXXX") || return
    python3 - "$pin" >"$canonical" <<'PY' || return
import base64
from pathlib import Path
import sys

path = Path(sys.argv[1])
pin = path.read_text(encoding="utf-8").strip()
prefix, _, encoded = pin.partition(":")
try:
    raw = base64.b64decode(encoded, validate=True)
    if prefix != "ed25519" or len(raw) != 32 or base64.b64encode(raw).decode("ascii") != encoded:
        raise ValueError
except ValueError:
    sys.exit(f"{path}: expected a canonical Ed25519 pin")
print(pin)
PY
    printf '%s\n' "$canonical"
}

registry_pin_args() {
    local keys=$1 pin canonical
    check_pin_dirs "$keys"
    pin_paths=("$keys"/production/*.pin)
    if [[ -z ${pin_paths[0]:-} ]] &&
        [[ -e "$keys/staging.pub" || -L "$keys/staging.pub" ]]; then
        pin_paths=("$keys/staging.pub")
    fi
    pin_args=()
    if [[ -n ${pin_paths[0]:-} ]]; then
        for pin in "${pin_paths[@]}"; do
            canonical=$(canonical_pin_file "$pin") || return
            pin_args+=(--trusted-key "$canonical")
        done
    fi
}

trust_args() {
    local canonical
    registry_pin_args "$previous/keys"
    if [[ -z ${pin_args[0]:-} ]]; then
        if [[ -z ${DORN_REGISTRY_BOOTSTRAP_PIN:-} ]]; then
            echo 'production: no baseline pins; set DORN_REGISTRY_BOOTSTRAP_PIN out of band' >&2
            return 1
        fi
        printf '%s\n' "$DORN_REGISTRY_BOOTSTRAP_PIN" >"$tmp/bootstrap.pin"
        canonical=$(canonical_pin_file "$tmp/bootstrap.pin") || return
        pin_args=(--trusted-key "$canonical")
    fi
    trusted=("${pin_args[@]}")
}

candidate_trust_args() {
    registry_pin_args "$root/keys"
    python3 - "${trusted[@]}" -- ${pin_args[@]+"${pin_args[@]}"} <<'PY'
import os
from pathlib import Path
import re
import sys

def pin_set(args):
    return {Path(path).read_text(encoding="utf-8").strip() for path in args[1::2]}

args = sys.argv[1:]
boundary = args.index("--")
baseline = pin_set(args[:boundary])
candidate = pin_set(args[boundary + 1:])
approved = set(re.findall(r"[^,\s]+", os.environ.get("DORN_REGISTRY_APPROVED_PINS", "")))
if candidate != baseline and (not approved or approved != candidate):
    sys.exit("pin set change requires maintainer approval")
PY
    if [[ -z ${pin_args[0]:-} ]]; then
        echo 'candidate has no production or staging pin' >&2
        return 1
    fi
}

verify_snapshot() {
    local checkout=$1 identity=$2 prior=$3
    shift 3
    if has_snapshot "$prior"; then
        set -- "$@" --previous "$prior"
    fi
    "$dorn_index" verify --root "$checkout" --registry "$identity" "$@"
}

verify_new_pin() {
    local pin=$1 checkout=$2 identity=$3 old="$previous/keys/${1#"$root"/keys/}"
    local canonical canonical_old
    shift 3
    canonical=$(canonical_pin_file "$pin") || return
    if [[ -f "$old" && ! -L "$old" ]]; then
        canonical_old=$(canonical_pin_file "$old") || return
        if cmp -s -- "$canonical_old" "$canonical"; then
            return
        fi
    fi
    printf 'checking overlap signature for %s\n' "${pin#"$root"/}"
    "$dorn_index" verify --root "$checkout" --registry "$identity" --trusted-key "$canonical" "$@"
}

verify_candidate_pins() {
    local checkout=$1 pin staging="$root/keys/staging.pub"
    for pin in "${pin_paths[@]}"; do
        verify_new_pin "$pin" "$checkout" "$registry" || return
    done
    if [[ "${pin_paths[0]}" != "$staging" ]] && [[ -e "$staging" || -L "$staging" ]]; then
        verify_new_pin "$staging" "$checkout" "$registry" || return
    fi
    echo 'checking candidate final pin set'
    "$dorn_index" verify --root "$checkout" --registry "$registry" "${pin_args[@]}"
}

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
