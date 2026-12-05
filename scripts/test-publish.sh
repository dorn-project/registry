#!/usr/bin/env bash
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
export DORN_INDEX
DORN_INDEX=$(command -v -- "${DORN_INDEX:-dorn-index}")
unset DORN_REGISTRY_REFRESH DORN_REGISTRY_SEQUENCE DORN_REGISTRY_ISSUED_AT DORN_REGISTRY_EXPIRES_AT
unset DORN_REGISTRY_SEED_FILE_2 DORN_REGISTRY_APPROVED_PINS
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
fixture="$tmp/registry"
git init -q --object-format=sha256 "$fixture"
GIT_AUTHOR_NAME=Dorn GIT_COMMITTER_NAME=Dorn GIT_AUTHOR_EMAIL=test@example.test \
    GIT_COMMITTER_EMAIL=test@example.test git -C "$fixture" commit -q --allow-empty -m 'Empty baseline'
export VALIDATE_BASE=HEAD
mkdir "$fixture/scripts"
cp "$root/scripts/"{common.sh,materialize-tree.py,publish.sh,signed-sequence.py,validate.sh} "$fixture/scripts/"
mkdir "$fixture/examples"
cp -a "$root/examples/golden" "$fixture/examples/"
export DORN_REGISTRY_SEED_FILE="$tmp/test.seed"
"$DORN_INDEX" keygen --key "$DORN_REGISTRY_SEED_FILE" --public-key "$tmp/test.pin"
export DORN_REGISTRY_BOOTSTRAP_PIN
DORN_REGISTRY_BOOTSTRAP_PIN=$(<"$tmp/test.pin")
mkdir "$fixture/keys"
cp "$tmp/test.pin" "$fixture/keys/staging.pub"

add_package() {
    python3 - "$root/examples/golden/packages/madler/zlib/index.json" "$fixture/packages/$1" <<'PY'
import json
import sys
from pathlib import Path

source, target = map(Path, sys.argv[1:])
shard = json.loads(source.read_bytes())
shard["name"] = target.name
shard["versions"][0]["build"]["patches"] = []
target.mkdir(parents=True)
(target / "index.json").write_text(json.dumps(shard, sort_keys=True, separators=(",", ":")) + "\n")
PY
}

add_package first
issued=$(date -u +%s)
expires=$((issued + 30 * 86400))
first_publish=(env DORN_REGISTRY_SEQUENCE=1 DORN_REGISTRY_ISSUED_AT="$issued"
    DORN_REGISTRY_EXPIRES_AT="$expires" "$fixture/scripts/publish.sh")
"${first_publish[@]}"
manifest=("$fixture"/git-index/*/manifest.json)
signature="${manifest%/*}/manifest.sig.json"
before=$(git hash-object --no-filters "$manifest" "$signature")
env -u DORN_REGISTRY_SEED_FILE "${first_publish[@]}"
test "$before" = "$(git hash-object --no-filters "$manifest" "$signature")"
echo 'publish regression: identical explicit sequence and timestamps were a byte-identical no-op'
cp "$manifest" "$tmp/first.json"
add_package second
if "${first_publish[@]}" >"$tmp/reuse.log" 2>&1; then
    echo 'publish regression: reused a signed sequence' >&2
    exit 1
fi
grep -F 'publication: sequence must be at least 2' "$tmp/reuse.log"
cmp "$tmp/first.json" "$manifest"
"$fixture/scripts/publish.sh"
python3 - "$tmp/first.json" "$manifest" <<'PY'
import json
import sys
from pathlib import Path

first, second = (json.loads(Path(path).read_bytes()) for path in sys.argv[1:])
assert first["sequence"] == 1 and second["sequence"] == 2
assert set(first["packages"]) == {"first"}
assert set(second["packages"]) == {"first", "second"}
PY
before=$(git hash-object --no-filters "$manifest" "$signature")
"$fixture/scripts/publish.sh"
test "$before" = "$(git hash-object --no-filters "$manifest" "$signature")"
echo 'publish regression: changed candidate advanced the sequence; unchanged rerun was byte-identical'

rm -- "$fixture/packages/second/index.json"
if "$fixture/scripts/validate.sh" >"$tmp/withdraw.log" 2>&1; then
    echo 'publish regression: validator accepted a draft without authoring input' >&2
    exit 1
fi
grep -F 'a changed snapshot requires the same registry identity and a higher sequence' "$tmp/withdraw.log"
"$fixture/scripts/publish.sh"
test ! -e "${manifest%/*}/packages/second.json"
python3 - "$manifest" <<'PY'
import json
import sys
from pathlib import Path

manifest = json.loads(Path(sys.argv[1]).read_bytes())
assert manifest["sequence"] == 3
assert set(manifest["packages"]) == {"first"}
PY
"$fixture/scripts/validate.sh"
echo 'publish regression: bootstrap accepted exactly the bootstrap pin'
echo 'publish regression: withdrawn draft is absent from the signed manifest and generated shards'

if env -u VALIDATE_BASE "$fixture/scripts/validate.sh" >"$tmp/no-base.log" 2>&1; then
    echo 'publish regression: validator accepted an unresolved baseline' >&2
    exit 1
fi
grep -F 'no trusted baseline: fetch origin/main in the tooling checkout or set VALIDATE_BASE to a trusted commit' "$tmp/no-base.log"

if [[ ${DORN_TEST_PINNED_BUILD:-0} == 1 ]]; then
    mkdir "$fixture/.cargo"
    printf '[build]\nrustc = "/candidate-rustc-must-not-run"\n' >"$fixture/.cargo/config.toml"
    (cd -- "$fixture" && env -u DORN_INDEX ./scripts/validate.sh)
    echo 'publish regression: pinned Cargo build ignored candidate configuration'
fi

shards="${manifest%/*}/packages"
cp "$shards/first.json" "$shards/stale.json"
before=$(git hash-object --no-filters "$manifest" "$signature")
"$fixture/scripts/publish.sh"
test ! -e "$shards/stale.json"
test "$before" = "$(git hash-object --no-filters "$manifest" "$signature")"
echo 'publish regression: stale unsigned shard removed without re-signing'

mkdir -p "$fixture/keys/production"
"$DORN_INDEX" keygen --key "$tmp/next.seed" --public-key "$fixture/keys/production/next.pin"
next_pin=$(<"$fixture/keys/production/next.pin")
cp "$tmp/test.pin" "$fixture/keys/production/active.pin"
bootstrap_approval="$DORN_REGISTRY_BOOTSTRAP_PIN, $next_pin"
if DORN_REGISTRY_APPROVED_PINS="$bootstrap_approval" "$fixture/scripts/validate.sh" >"$tmp/overlap.log" 2>&1; then
    echo 'publish regression: validator accepted a new pin without its signature' >&2
    exit 1
fi
grep -F 'no valid signature from a pinned registry key' "$tmp/overlap.log"
before=$(git hash-object --no-filters "$manifest" "$signature")
if DORN_REGISTRY_APPROVED_PINS="$bootstrap_approval" "$fixture/scripts/publish.sh" >"$tmp/publish-overlap.log" 2>&1; then
    echo 'publish regression: publisher accepted an approved pin without its signature' >&2
    exit 1
fi
grep -F 'checking overlap signature for keys/production/next.pin' "$tmp/publish-overlap.log"
grep -F 'no valid signature from a pinned registry key' "$tmp/publish-overlap.log"
test "$before" = "$(git hash-object --no-filters "$manifest" "$signature")"
"$DORN_INDEX" sign --root "$fixture" --key "$DORN_REGISTRY_SEED_FILE" --key "$tmp/next.seed"
status=0
"$fixture/scripts/validate.sh" >"$tmp/bootstrap-extra.log" 2>&1 || status=$?
test "$status" -eq 1
grep -Fx 'pin set change requires maintainer approval' "$tmp/bootstrap-extra.log"
echo 'publish regression: bootstrap rejected an extra overlap-signed pin without approval'
if DORN_REGISTRY_SEED_FILE_2="$tmp/next.seed" "$fixture/scripts/publish.sh" >"$tmp/publish-approval.log" 2>&1; then
    echo 'publish regression: publisher accepted an unapproved pin set' >&2
    exit 1
fi
grep -Fx 'pin set change requires maintainer approval' "$tmp/publish-approval.log"
DORN_REGISTRY_BOOTSTRAP_PIN=$' \t'"$DORN_REGISTRY_BOOTSTRAP_PIN"$'\r\n' \
    DORN_REGISTRY_APPROVED_PINS=$'\t'"$bootstrap_approval"$'\r\n' "$fixture/scripts/publish.sh"
DORN_REGISTRY_APPROVED_PINS="$bootstrap_approval" "$fixture/scripts/validate.sh"
echo 'publish regression: publisher required both approval and the new pin signature'
echo 'publish regression: new pin required an overlapping signature'

export GIT_AUTHOR_NAME=Dorn GIT_COMMITTER_NAME=Dorn GIT_AUTHOR_EMAIL=test@example.test GIT_COMMITTER_EMAIL=test@example.test
git -C "$fixture" add -- keys git-index
git -C "$fixture" commit -qm 'Published overlap with two pins'
"$DORN_INDEX" sign --root "$fixture" --key "$DORN_REGISTRY_SEED_FILE"
rm -- "$fixture/keys/production/active.pin"
if DORN_REGISTRY_APPROVED_PINS="$next_pin" "$fixture/scripts/validate.sh" >"$tmp/retired.log" 2>&1; then
    echo 'publish regression: validator accepted a snapshot signed only by a retired pin' >&2
    exit 1
fi
grep -F 'checking candidate final pin set' "$tmp/retired.log"
grep -F 'no valid signature from a pinned registry key' "$tmp/retired.log"
before=$(git hash-object --no-filters "$manifest" "$signature")
if DORN_REGISTRY_APPROVED_PINS="$next_pin" "$fixture/scripts/publish.sh" >"$tmp/retired-publish.log" 2>&1; then
    echo 'publish regression: publisher accepted an unchanged snapshot signed only by a retired pin' >&2
    exit 1
fi
grep -F 'checking candidate final pin set' "$tmp/retired-publish.log"
grep -F 'publication: signing seeds did not satisfy all candidate pin checks' "$tmp/retired-publish.log"
test "$before" = "$(git hash-object --no-filters "$manifest" "$signature")"
DORN_REGISTRY_APPROVED_PINS="$next_pin" DORN_REGISTRY_SEED_FILE_2="$tmp/next.seed" "$fixture/scripts/publish.sh"
test "$before" != "$(git hash-object --no-filters "$manifest" "$signature")"
DORN_REGISTRY_APPROVED_PINS="$next_pin" "$fixture/scripts/validate.sh"
echo 'publish regression: retiring the signing pin requires a signature from a remaining pin'

mv -- "$fixture/keys" "$tmp/rotation-keys"
mkdir "$fixture/keys"
cp "$tmp/test.pin" "$fixture/keys/staging.pub"
published="$tmp/published"
git init -q --object-format=sha256 -b main "$published"
git -C "$published" commit -q --allow-empty -m 'Empty published main'
git -C "$fixture" remote add origin "$published"
git -C "$fixture" add -- git-index packages
git -C "$fixture" commit -qm 'Unpublished draft snapshot'
rm -- "$fixture/packages/first/index.json"
env -u VALIDATE_BASE "$fixture/scripts/publish.sh"
test ! -e "$shards/first.json"
echo 'publish regression: local draft commit did not become the published baseline'

add_package legacy
env -u VALIDATE_BASE "$fixture/scripts/publish.sh"
mkdir -p "$published/${shards#"$fixture"/}"
cp "$shards/legacy.json" "$published/${shards#"$fixture"/}/legacy.json"
git -C "$published" add -- git-index
git -C "$published" commit -qm 'Legacy shards without a signed snapshot'
rm -- "$fixture/packages/legacy/index.json"
env -u VALIDATE_BASE DORN_REGISTRY_REFRESH=1 "$fixture/scripts/publish.sh"
cmp "$shards/legacy.json" "$published/${shards#"$fixture"/}/legacy.json"
VALIDATE_BASE=origin/main "$fixture/scripts/validate.sh"
echo 'publish regression: unsigned trusted baseline preserved its shard-only package'

mkdir "$published/keys"
cp "$tmp/test.pin" "$published/keys/staging.pub"
cp "$manifest" "$signature" "$published/${shards#"$fixture"/}/.."
printf '%s export-ignore\n' "${manifest#"$fixture"/}" "${signature#"$fixture"/}" >"$published/.gitattributes"
git -C "$published" add -- .gitattributes keys git-index
git -C "$published" commit -qm 'Published legacy shard signed by staging'
mkdir -p "$fixture/keys/production"
cp "$tmp/rotation-keys/production/next.pin" "$fixture/keys/production/next.pin"
cp "$tmp/test.pin" "$fixture/keys/production/active.pin"
git -C "$fixture" fetch -q origin main
cp "$shards/legacy.json" "$fixture/packages/legacy/index.json"
"$DORN_INDEX" sign --root "$fixture" --key "$DORN_REGISTRY_SEED_FILE" --key "$tmp/next.seed"
rm -- "$fixture/packages/legacy/index.json"
cmp "$manifest" "$published/${manifest#"$fixture"/}"

expect_unapproved_rotation() {
    local status=0
    env -u DORN_REGISTRY_BOOTSTRAP_PIN "$@" VALIDATE_BASE=origin/main \
        "$fixture/scripts/validate.sh" >"$tmp/approval.log" 2>&1 || status=$?
    test "$status" -eq 1
    grep -Fx 'pin set change requires maintainer approval' "$tmp/approval.log"
}

expect_unapproved_rotation -u DORN_REGISTRY_APPROVED_PINS
expect_unapproved_rotation DORN_REGISTRY_APPROVED_PINS="$next_pin"
env -u DORN_REGISTRY_BOOTSTRAP_PIN VALIDATE_BASE=origin/main \
    DORN_REGISTRY_APPROVED_PINS="$next_pin, $DORN_REGISTRY_BOOTSTRAP_PIN" "$fixture/scripts/validate.sh"
echo 'publish regression: added pin required exact maintainer approval despite a valid overlap signature'

rm -- "$fixture/keys/production/active.pin"
env -u VALIDATE_BASE -u DORN_REGISTRY_BOOTSTRAP_PIN DORN_REGISTRY_REFRESH=1 \
    DORN_REGISTRY_APPROVED_PINS="$next_pin" DORN_REGISTRY_SEED_FILE_2="$tmp/next.seed" "$fixture/scripts/publish.sh"
env -u DORN_REGISTRY_BOOTSTRAP_PIN VALIDATE_BASE=origin/main DORN_REGISTRY_APPROVED_PINS="$next_pin" "$fixture/scripts/validate.sh" |
    tee "$tmp/signed-base.log"
test -z "$(grep -F 'production: baseline has no signed snapshot' "$tmp/signed-base.log" || :)"
echo 'publish regression: export-ignore did not hide the signed baseline'
echo 'publish regression: staging-to-production rotation verified under base, new, and final pins'

legacy_shard="${shards#"$fixture"/}/legacy.json"
printf 'smudged bytes\n' >"$tmp/smudged-shard"
printf '%s filter=repair\n' "$legacy_shard" >>"$published/.gitattributes"
cp -a "$fixture/examples" "$published/"
git -C "$published" add -- .gitattributes examples
git -C "$published" commit -qm 'Candidate shard with a smudge filter'
rm -- "$published/$legacy_shard"
git -C "$published" -c "filter.repair.smudge=cat '$tmp/smudged-shard'" checkout-index --force -- "$legacy_shard"
cmp "$published/$legacy_shard" "$tmp/smudged-shard"
python3 "$root/scripts/materialize-tree.py" "$published" HEAD "$tmp/raw"
cmp "$tmp/raw/$legacy_shard" <(git -C "$published" cat-file blob "HEAD:$legacy_shard")
VALIDATE_BASE=origin/main "$fixture/scripts/validate.sh" --registry "$tmp/raw"
echo 'publish regression: raw candidate validation ignored the shard smudge filter'

tooling="$tmp/tooling"
candidate="$tmp/candidate-clone"
git clone -q --no-local "$published" "$tooling"
git clone -q --no-local "$published" "$candidate"
cp -a "$fixture/scripts" "$tooling/"
cp "$root/keys/golden-test.pin" "$candidate/keys/golden-test.pin"
git -C "$candidate" add -- keys/golden-test.pin
git -C "$candidate" commit -qm 'Candidate clone has a newer baseline'
candidate_base=$(git -C "$candidate" rev-parse HEAD)
git -C "$candidate" update-ref refs/remotes/origin/main "$candidate_base"
git -C "$candidate" commit -q --allow-empty -m 'Candidate changes'
if git -C "$tooling" cat-file -e "$candidate_base^{commit}" 2>/dev/null; then
    echo 'publish regression: tooling unexpectedly has the candidate baseline'
    exit 1
fi
env -u DORN_REGISTRY_BOOTSTRAP_PIN VALIDATE_BASE="$candidate_base" "$tooling/scripts/validate.sh" --registry "$candidate"
echo 'publish regression: trusted tooling fetched the explicitly trusted OID from the candidate clone'

cp "$tmp/rotation-keys/production/next.pin" "$candidate/keys/staging.pub"
mkdir -p "$candidate/packages/legacy"
cp "$candidate/$legacy_shard" "$candidate/packages/legacy/index.json"
"$DORN_INDEX" sign --root "$candidate" --key "$tmp/next.seed"
rm -- "$candidate/packages/legacy/index.json"
git -C "$candidate" add -- keys git-index
git -C "$candidate" commit -qm 'Candidate proposes a different signing key'
git -C "$candidate" update-ref refs/remotes/origin/main HEAD
if env -u VALIDATE_BASE -u DORN_REGISTRY_BOOTSTRAP_PIN "$tooling/scripts/validate.sh" --registry "$candidate" >"$tmp/candidate-ref.log" 2>&1; then
    echo 'publish regression: validator trusted the candidate clone baseline ref' >&2
    exit 1
fi
grep -F 'no valid signature from a pinned registry key' "$tmp/candidate-ref.log"
echo 'publish regression: trusted tooling ignored the candidate origin/main pin set'

git -C "$fixture" add -- keys git-index
git -C "$fixture" commit -qm 'Published production rotation with staging pin retained'
export DORN_REGISTRY_SEED_FILE="$tmp/next.seed"
DORN_REGISTRY_REFRESH=1 "$fixture/scripts/publish.sh"
"$fixture/scripts/validate.sh"
rm -- "$fixture/keys/staging.pub"
git -C "$fixture" -c core.autocrlf=true checkout-index -- keys/staging.pub
cmp "$fixture/keys/staging.pub" <(printf '%s\r\n' "$DORN_REGISTRY_BOOTSTRAP_PIN")
printf ' \t%s\r\n' "$next_pin" >"$fixture/keys/production/next.pin"
before=$(git hash-object --no-filters "$manifest" "$signature")
"$fixture/scripts/validate.sh"
"$fixture/scripts/publish.sh"
test "$before" = "$(git hash-object --no-filters "$manifest" "$signature")"
echo 'publish regression: CRLF on the retained staging pin did not require a staging signature'
