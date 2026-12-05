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
    elif [[ -n "$base" ]]; then
        printf '%s: baseline has no signed snapshot; skipping history check for first publication\n' "$label"
    fi
    "$dorn_index" verify --root "$work" --registry "$identity" "$@"
    printf '%s: deterministic index and pinned signature verified\n' "$label"
}

keys="$root/keys"
if [[ -L "$keys" || -L "$keys/production" ||
      ( -e "$keys" && ! -d "$keys" ) ||
      ( -e "$keys/production" && ! -d "$keys/production" ) ]]; then
    echo 'candidate key directories must be real directories' >&2
    exit 1
fi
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

if (( keys_changed )) || [[ -e "$root/$index_root" || -L "$root/$index_root" ]] || has_snapshot "$previous" ||
    [[ -e "$root/packages" || -L "$root/packages" ]]; then
    trust_args
    validate "$root" production "$registry" "$previous" "${trusted[@]}"
    if (( keys_changed )); then
        production_pins=("$keys"/production/*.pin)
        if [[ -z ${production_pins[0]:-} ]]; then
            production_pins=("$keys/staging.pub")
        fi
        final_pins=()
        for pin in "${production_pins[@]}"; do
            verify_new_pin "$pin" "$tmp/production" "$registry"
            final_pins+=(--trusted-key "$pin")
        done
        if [[ "${production_pins[0]}" != "$keys/staging.pub" ]] &&
           [[ -e "$keys/staging.pub" || -L "$keys/staging.pub" ]]; then
            verify_new_pin "$keys/staging.pub" "$tmp/production" "$registry"
        fi
        echo 'checking candidate final pin set'
        "$dorn_index" verify --root "$tmp/production" --registry "$registry" "${final_pins[@]}"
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
