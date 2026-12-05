#!/usr/bin/env bash
set -euo pipefail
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

validate() {
    local source=$1 label=$2 registry=$3 prior=$4 work="$tmp/$2"
    shift 4
    local manifest="$source/index/v2/manifest.json" fields sequence issued expires
    if [[ ! -d "$source/index" || -L "$source/index" || ! -d "$source/index/v2" ||
          -L "$source/index/v2" || ! -f "$manifest" || -L "$manifest" ]]; then
        echo "$manifest: expected a regular manifest in real directories" >&2
        return 1
    fi
    mkdir -p -- "$work/index"
    cp -a -- "$source/index/v2" "$work/index/"
    if [[ -e "$source/packages" || -L "$source/packages" ]]; then
        cp -a -- "$source/packages" "$work/"
    fi
    fields=$(python3 - "$manifest" <<'PY'
import json
import sys

with open(sys.argv[1], "rb") as f:
    manifest = json.load(f)
values = [manifest[k] for k in ("sequence", "issued_at", "expires_at")]
if any(type(value) is not int for value in values):
    sys.exit(f"{sys.argv[1]}: expected integer sequence, issued_at and expires_at")
print(*values)
PY
)
    read -r sequence issued expires <<< "$fields"
    "$dorn_index" build --root "$work" --registry "$registry" \
        --sequence "$sequence" --issued-at "$issued" --expires-at "$expires"
    diff -r -- "$source/index/v2" "$work/index/v2"
    if has_index "$prior"; then
        set -- "$@" --previous "$prior"
    elif [[ -n "$base" ]]; then
        printf '%s: baseline has no snapshot; skipping history check for first publication\n' "$label"
    fi
    "$dorn_index" verify --root "$work" --registry "$registry" "$@"
    printf '%s: deterministic index and pinned signature verified\n' "$label"
}

pins=("$root"/keys/production/*.pin)
if has_index "$root" || has_index "$previous" ||
    [[ -e "$root/packages" || -L "$root/packages" || ${#pins[@]} -gt 0 ]]; then
    if (( ${#pins[@]} == 0 )); then
        echo 'production: pin at least one authorized key under keys/production/' >&2
        exit 1
    fi
    args=()
    for pin in "${pins[@]}"; do
        args+=(--trusted-key "$pin")
    done
    validate "$root" production https://github.com/dorn-project/registry "$previous" "${args[@]}"
else
    echo 'production: no snapshot or production pins yet'
fi

validate "$root/examples/golden" golden https://golden.example.test/registry \
    "$previous/examples/golden" --trusted-key "$root/keys/golden-test.pin" --now 1735689600
