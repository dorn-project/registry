#!/usr/bin/env bash
set -euo pipefail
use_published_main=1
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"

trust_args
registry_pin_args "$root/keys"
if [[ -z ${pin_args[0]:-} ]]; then
    if [[ ${trusted[1]} != "$tmp/bootstrap.pin" ]]; then
        echo 'publication: candidate has no production or staging pin' >&2
        exit 1
    fi
    pin_args=("${trusted[@]}")
fi
work="$tmp/candidate"
copy_snapshot "$root" "$work"
import_shards "$work" >"$tmp/withdrawn"

remove_withdrawn_shards() {
    local path
    while IFS= read -r -d '' path; do
        rm -f -- "$root/$path"
    done <"$tmp/withdrawn"
}

verify=("$dorn_index" verify --root "$work" --registry "$registry" "${trusted[@]}")
verify_final=("$dorn_index" verify --root "$work" --registry "$registry" "${pin_args[@]}")
sequence=1
if has_snapshot "$previous"; then
    fields=$(manifest_fields "$previous/$manifest_path")
    read -r prior_sequence _ <<< "$fields"
    sequence=$((prior_sequence + 1))
    verify+=(--previous "$previous")
fi

manifest="$work/$manifest_path"
signatures="$work/$signatures_path"
issued=${DORN_REGISTRY_ISSUED_AT:-$(date -u +%s)}
expires=${DORN_REGISTRY_EXPIRES_AT:-$((issued + 30 * 86400))}
if "${verify[@]}" >"$tmp/no-op.log" 2>&1 && "${verify_final[@]}" >>"$tmp/no-op.log" 2>&1; then
    fields=$(manifest_fields "$manifest")
    read -r working_sequence working_issued working_expires <<< "$fields"
    if [[ ${DORN_REGISTRY_REFRESH:-0} == 0 && -z ${DORN_REGISTRY_SEQUENCE:-} &&
          -z ${DORN_REGISTRY_ISSUED_AT:-} && -z ${DORN_REGISTRY_EXPIRES_AT:-} ]] ||
       [[ ${DORN_REGISTRY_SEQUENCE:-} == "$working_sequence" &&
          $issued == "$working_issued" && $expires == "$working_expires" ]]; then
        remove_withdrawn_shards
        echo 'publication: signed snapshot unchanged'
        exit 0
    fi
fi

observed=$(python3 "$tool_root/scripts/signed-sequence.py" "$manifest" "$signatures" "$registry" "$snapshot_format" "$tmp" "${trusted[@]}")
if [[ -n "$observed" ]] && (( observed >= sequence )); then
    sequence=$((observed + 1))
fi
if [[ -n ${DORN_REGISTRY_SEQUENCE:-} ]]; then
    if [[ ! $DORN_REGISTRY_SEQUENCE =~ ^[1-9][0-9]{0,15}$ ]] || (( DORN_REGISTRY_SEQUENCE < sequence )); then
        printf 'publication: sequence must be at least %s\n' "$sequence" >&2
        exit 1
    fi
    sequence=$DORN_REGISTRY_SEQUENCE
fi
rm -f -- "$manifest" "$signatures"
build=("$dorn_index" build --root "$work" --registry "$registry"
    --sequence "$sequence" --issued-at "$issued" --expires-at "$expires")
if has_snapshot "$previous"; then
    build+=(--previous "$previous")
fi
"${build[@]}"

: "${DORN_REGISTRY_SEED_FILE:?set DORN_REGISTRY_SEED_FILE to an authorized seed path outside the checkout}"
if [[ -n ${DORN_REGISTRY_SEED_FILE_2:-} ]]; then
    "$dorn_index" sign --root "$work" --key /dev/fd/3 --key /dev/fd/4 \
        3< "$DORN_REGISTRY_SEED_FILE" 4< "$DORN_REGISTRY_SEED_FILE_2"
else
    "$dorn_index" sign --root "$work" --key /dev/fd/3 3< "$DORN_REGISTRY_SEED_FILE"
fi
"${verify[@]}"
if ! "${verify_final[@]}"; then
    echo 'publication: signing seeds did not produce a signature trusted by the candidate final pin set' >&2
    exit 1
fi

mkdir -p -- "$root/$index_dir"
cp -a -- "$work/$index_dir/." "$root/$index_dir/"
remove_withdrawn_shards
printf 'publication: verified signed snapshot at sequence %s\n' "$sequence"
