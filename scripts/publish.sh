#!/usr/bin/env bash
set -euo pipefail
VALIDATE_BASE=${VALIDATE_BASE:-HEAD}
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"

trust_args
work="$tmp/candidate"
copy_snapshot "$root" "$work"
import_shards "$work"

verify=("$dorn_index" verify --root "$work" --registry "$registry" "${trusted[@]}")
sequence=1
if has_snapshot "$previous"; then
    if [[ ! -f "$previous/index/v2/manifest.sig.json" ]]; then
        echo 'published baseline is missing its manifest signature' >&2
        exit 1
    fi
    fields=$(manifest_fields "$previous/index/v2/manifest.json")
    read -r prior_sequence _ <<< "$fields"
    sequence=$((prior_sequence + 1))
    verify+=(--previous "$previous")
fi

if [[ ${DORN_REGISTRY_REFRESH:-0} == 0 && -z ${DORN_REGISTRY_SEQUENCE:-} &&
      -z ${DORN_REGISTRY_ISSUED_AT:-} && -z ${DORN_REGISTRY_EXPIRES_AT:-} ]] &&
    "${verify[@]}" >"$tmp/no-op.log" 2>&1; then
    echo 'publication: signed snapshot unchanged'
    exit 0
fi

manifest="$work/index/v2/manifest.json"
signatures="$work/index/v2/manifest.sig.json"
observed=$(python3 "$root/scripts/signed-sequence.py" "$manifest" "$signatures" "$registry" "$tmp" "${trusted[@]}")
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
issued=${DORN_REGISTRY_ISSUED_AT:-$(date -u +%s)}
expires=${DORN_REGISTRY_EXPIRES_AT:-$((issued + 30 * 86400))}
rm -f -- "$manifest" "$signatures"
build=("$dorn_index" build --root "$work" --registry "$registry"
    --sequence "$sequence" --issued-at "$issued" --expires-at "$expires")
if has_snapshot "$previous"; then
    build+=(--previous "$previous")
fi
"${build[@]}"

: "${DORN_REGISTRY_SEED_FILE:?set DORN_REGISTRY_SEED_FILE to an authorized seed path outside the checkout}"
exec {signing_fd}< "$DORN_REGISTRY_SEED_FILE"
"$dorn_index" sign --root "$work" --key "/dev/fd/$signing_fd"
exec {signing_fd}<&-
"${verify[@]}"

mkdir -p -- "$root/index/v2"
cp -a -- "$work/index/v2/." "$root/index/v2/"
printf 'publication: verified signed snapshot at sequence %s\n' "$sequence"
