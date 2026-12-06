#!/usr/bin/env bash
set -euo pipefail
use_published_main=1
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"

work="$tmp/candidate"
copy_snapshot "$root" "$work"
import_shards "$work" >"$tmp/withdrawn"

remove_withdrawn_shards() {
    local path
    while IFS= read -r -d '' path; do
        rm -f -- "$root/$path"
    done <"$tmp/withdrawn"
}

rm -f -- "$work/$manifest_path"
"$dorn_index" build --root "$work" --registry "$registry" --previous "$previous"
"$dorn_index" verify --root "$work" --registry "$registry"

if [[ ! -s "$tmp/withdrawn" && -d "$root/$index_dir" ]] &&
   diff -rq -- "$root/$index_dir" "$work/$index_dir" >/dev/null; then
    echo 'publication: snapshot unchanged'
else
    mkdir -p -- "$root/$index_dir"
    cp -a -- "$work/$index_dir/." "$root/$index_dir/"
    remove_withdrawn_shards
    echo 'publication: deterministic snapshot verified'
fi
