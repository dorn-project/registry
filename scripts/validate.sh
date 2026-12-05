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
    if [[ "$label" == golden ]]; then
        golden_now=$issued
        set -- "$@" --now "$golden_now"
    fi
    "$dorn_index" build --root "$work" --registry "$identity" \
        --sequence "$sequence" --issued-at "$issued" --expires-at "$expires"
    diff -r -- "$source/$index_dir" "$work/$index_dir"
    if ! has_snapshot "$prior"; then
        printf '%s: baseline has no signed snapshot; skipping history check for first publication\n' "$label"
    fi
    verify_snapshot "$work" "$identity" "$prior" "$@"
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

if (( keys_changed )) || [[ -e "$root/$index_root" || -L "$root/$index_root" ]] || has_snapshot "$previous" ||
    [[ -e "$root/packages" || -L "$root/packages" ]]; then
    trust_args
    validate "$root" production "$registry" "$previous" "${trusted[@]}"
    candidate_trust_args
    verify_candidate_pins "$tmp/production"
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
golden_pin=$(canonical_pin_file "$golden_pin")
validate "$root/examples/golden" golden https://golden.example.test/registry \
    "$previous/examples/golden" --trusted-key "$golden_pin"
if (( keys_changed )) && [[ -e "$keys/golden-test.pin" || -L "$keys/golden-test.pin" ||
    -f "$previous/keys/golden-test.pin" ]]; then
    verify_new_pin "$keys/golden-test.pin" "$tmp/golden" https://golden.example.test/registry --now "$golden_now"
fi
