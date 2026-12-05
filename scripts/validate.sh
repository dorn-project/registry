#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"

validate() {
    local source=$1 label=$2 identity=$3 prior=$4 work="$tmp/$2"
    shift 4
    local manifest="$source/$manifest_path" fields sequence issued expires
    if [[ ! -d "$source/$index_root" || -L "$source/$index_root" || ! -d "$source/$index_dir" ||
          -L "$source/$index_dir" || ! -f "$manifest" || -L "$manifest" ]]; then
        echo "$manifest: expected a regular manifest in real directories" >&2
        return 1
    fi
    copy_snapshot "$source" "$work"
    if [[ "$label" == production ]]; then
        import_shards "$work" >/dev/null
    fi
    fields=$(manifest_fields "$manifest")
    read -r sequence issued expires <<< "$fields"
    "$dorn_index" build --root "$work" --registry "$identity" \
        --sequence "$sequence" --issued-at "$issued" --expires-at "$expires"
    diff -r -- "$source/$index_dir" "$work/$index_dir"
    if has_snapshot "$prior"; then
        set -- "$@" --previous "$prior"
    else
        printf '%s: baseline has no signed snapshot; skipping history check for first publication\n' "$label"
    fi
    "$dorn_index" verify --root "$work" --registry "$identity" "$@"
    printf '%s: deterministic index and pinned signature verified\n' "$label"
}

keys="$root/keys"
check_pin_dirs "$keys"
keys_changed=0
if [[ -d "$keys" && -d "$previous/keys" ]]; then
    git -C "$tool_root" diff --no-index --no-ext-diff --no-textconv --quiet -- "$previous/keys" "$keys" || {
        status=$?
        (( status == 1 )) || exit "$status"
        keys_changed=1
    }
elif [[ -d "$keys" || -d "$previous/keys" ]]; then
    keys_changed=1
fi

verify_new_pin() {
    local pin=$1 checkout=$2 identity=$3 old="$previous/keys/${1#"$keys"/}"
    shift 3
    if [[ ! -f "$pin" || -L "$pin" ]]; then
        printf '%s: expected a regular verification pin\n' "$pin" >&2
        return 1
    fi
    if [[ -f "$old" && ! -L "$old" ]] && cmp -s -- "$old" "$pin"; then
        return
    fi
    printf 'checking overlap signature for %s\n' "${pin#"$root"/}"
    "$dorn_index" verify --root "$checkout" --registry "$identity" --trusted-key "$pin" "$@"
}

check_pin_approval() {
    python3 - "$@" <<'PY'
import os
from pathlib import Path
import re
import sys

def pin_set(args):
    return {Path(path).read_bytes().rstrip(b"\r\n").decode("utf-8") for path in args[1::2]}

args = sys.argv[1:]
boundary = args.index("--")
baseline = pin_set(args[:boundary])
candidate = pin_set(args[boundary + 1:])
approved = set(re.findall(r"[^,\s]+", os.environ.get("DORN_REGISTRY_APPROVED_PINS", "")))
if candidate != baseline and (not approved or approved != candidate):
    sys.exit("pin set change requires maintainer approval")
PY
}

if (( keys_changed )) || [[ -e "$root/$index_root" || -L "$root/$index_root" ]] || has_snapshot "$previous" ||
    [[ -e "$root/packages" || -L "$root/packages" ]]; then
    trust_args
    validate "$root" production "$registry" "$previous" "${trusted[@]}"
    if (( keys_changed )); then
        registry_pin_args "$keys"
        if [[ ${trusted[1]} != "$tmp/bootstrap.pin" ]]; then
            check_pin_approval "${trusted[@]}" -- ${pin_args[@]+"${pin_args[@]}"}
        fi
        if [[ -z ${pin_args[0]:-} ]]; then
            echo 'candidate has no production or staging pin' >&2
            exit 1
        fi
        for pin in "${pin_paths[@]}"; do
            verify_new_pin "$pin" "$tmp/production" "$registry"
        done
        if [[ "${pin_paths[0]}" != "$keys/staging.pub" ]] &&
           [[ -e "$keys/staging.pub" || -L "$keys/staging.pub" ]]; then
            verify_new_pin "$keys/staging.pub" "$tmp/production" "$registry"
        fi
        echo 'checking candidate final pin set'
        "$dorn_index" verify --root "$tmp/production" --registry "$registry" "${pin_args[@]}"
    fi
else
    echo 'production: no snapshot or package inputs yet'
fi

golden_pin="$previous/keys/golden-test.pin"
if [[ -L "$previous/keys" || -L "$golden_pin" ]]; then
    echo 'golden: baseline pin must not be a symlink' >&2
    exit 1
fi
if [[ ! -e "$golden_pin" ]] && ! has_snapshot "$previous/examples/golden"; then
    golden_pin="$tmp/golden-test.pin"
    printf '%s\n' 'ed25519:GX9rI+FshTLGq8g4+s1ep4m+DHaykgM0A5v6iz02jWE=' >"$golden_pin"
fi
validate "$root/examples/golden" golden https://golden.example.test/registry \
    "$previous/examples/golden" --trusted-key "$golden_pin" --now 1735689600
if (( keys_changed )) && [[ -e "$keys/golden-test.pin" || -L "$keys/golden-test.pin" ||
    -f "$previous/keys/golden-test.pin" ]]; then
    verify_new_pin "$keys/golden-test.pin" "$tmp/golden" https://golden.example.test/registry --now 1735689600
fi
