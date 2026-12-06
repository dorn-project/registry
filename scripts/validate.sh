#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"

validate() {
    local source=$1 label=$2 identity=$3 prior=$4 work="$tmp/$2"
    local manifest="$source/$manifest_path"
    if [[ ! -d "$source/$index_root" || -L "$source/$index_root" || ! -d "$source/$index_dir" ||
          -L "$source/$index_dir" || ! -f "$manifest" || -L "$manifest" ]]; then
        echo "$manifest: expected a regular manifest in real directories" >&2
        return 1
    fi
    copy_snapshot "$source" "$work"
    if [[ "$label" == production ]]; then
        import_shards "$work" >/dev/null
    fi
    "$dorn_index" build --root "$work" --registry "$identity" --previous "$prior"
    diff -r -- "$source/$index_dir" "$work/$index_dir"
    "$dorn_index" verify --root "$work" --registry "$identity"
    printf '%s: deterministic index and content digests verified\n' "$label"
}

if [[ -e "$root/$index_root" || -L "$root/$index_root" ||
    -e "$previous/$index_root" || -L "$previous/$index_root" ]] ||
    [[ -e "$root/packages" || -L "$root/packages" ]]; then
    validate "$root" production "$registry" "$previous"
else
    echo 'production: no snapshot or package inputs yet'
fi
validate "$root/examples/golden" golden https://golden.example.test/registry "$previous/examples/golden"
