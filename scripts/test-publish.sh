#!/usr/bin/env bash
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
export DORN_INDEX
DORN_INDEX=$(command -v -- "${DORN_INDEX:-dorn-index}")
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
fixture="$tmp/registry"
git init -q --object-format=sha256 "$fixture"
GIT_AUTHOR_NAME=Dorn GIT_COMMITTER_NAME=Dorn GIT_AUTHOR_EMAIL=test@example.test \
    GIT_COMMITTER_EMAIL=test@example.test git -C "$fixture" commit -q --allow-empty -m 'Empty baseline'
export VALIDATE_BASE=HEAD
mkdir "$fixture/scripts"
cp "$root/scripts/"{common.sh,materialize-tree.py,publish.sh,validate.sh} "$fixture/scripts/"
mkdir "$fixture/examples"
mkdir "$fixture/examples/golden"
cp -a "$root/examples/golden/packages" "$fixture/examples/golden/"
"$DORN_INDEX" build --root "$fixture/examples/golden" --registry https://golden.example.test/registry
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

export GIT_AUTHOR_NAME=Dorn GIT_COMMITTER_NAME=Dorn GIT_AUTHOR_EMAIL=test@example.test GIT_COMMITTER_EMAIL=test@example.test

add_package first
"$fixture/scripts/publish.sh"
manifest="$fixture/git-index/v1/manifest.json"
shards="${manifest%/*}/packages"
cp "$manifest" "$tmp/first.json"
"$fixture/scripts/publish.sh"
cmp "$manifest" "$tmp/first.json"
echo 'publish regression: identical inputs left manifest bytes unchanged'

add_package second
"$fixture/scripts/publish.sh"
python3 - "$tmp/first.json" "$manifest" <<'PY'
import json
import sys
from pathlib import Path

first, second = (json.loads(Path(path).read_bytes()) for path in sys.argv[1:])
assert set(first["packages"]) == {"first"}
assert set(second["packages"]) == {"first", "second"}
PY
rm -- "$fixture/packages/second/index.json"
if "$fixture/scripts/validate.sh" >"$tmp/withdraw.log" 2>&1; then
    echo 'publish regression: validator accepted a draft without authoring input' >&2
    exit 1
fi
grep -F 'published package second was removed' "$tmp/withdraw.log"
"$fixture/scripts/publish.sh"
test ! -e "$shards/second.json"
cmp "$manifest" "$tmp/first.json"
echo 'publish regression: withdrawn draft is absent from the manifest and generated shards'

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
legacy_shard="${shards#"$fixture"/}/legacy.json"
mkdir -p "$published/${legacy_shard%/*}"
cp "$shards/legacy.json" "$published/$legacy_shard"
git -C "$published" add -- git-index
git -C "$published" commit -qm 'Legacy shards without a manifest'
rm -- "$fixture/packages/legacy/index.json"
env -u VALIDATE_BASE "$fixture/scripts/publish.sh"
cmp "$shards/legacy.json" "$published/$legacy_shard"
VALIDATE_BASE=origin/main "$fixture/scripts/validate.sh"
echo 'publish regression: trusted baseline without a manifest preserved its shard-only package'

manifest_path="${manifest#"$fixture"/}"
cp "$manifest" "$published/$manifest_path"
printf '%s export-ignore\n' "$manifest_path" "$legacy_shard" >"$published/.gitattributes"
cp -a "$fixture/examples" "$published/"
git -C "$published" add -- .gitattributes examples git-index
git -C "$published" commit -qm 'Published legacy shard'
git -C "$fixture" fetch -q origin main

# The publisher still checks immutability when the baseline shard is export-ignored.
sed 's/"license":"Zlib"/"license":"MIT"/' "$shards/legacy.json" >"$tmp/changed-shard"
test "$(git hash-object "$shards/legacy.json")" != "$(git hash-object "$tmp/changed-shard")"
mkdir -p "$fixture/packages/legacy"
cp "$tmp/changed-shard" "$fixture/packages/legacy/index.json"
if VALIDATE_BASE=origin/main "$fixture/scripts/publish.sh" >"$tmp/immutability.log" 2>&1; then
    echo 'publish regression: changed a published release' >&2
    exit 1
fi
grep -F 'published version 1.3.1 is immutable except for yanked' "$tmp/immutability.log"
rm -- "$fixture/packages/legacy/index.json"
echo 'publish regression: export-ignore did not hide the baseline shard'

printf 'smudged bytes\n' >"$tmp/smudged-shard"
printf '%s filter=repair\n' "$legacy_shard" >>"$published/.gitattributes"
git -C "$published" add -- .gitattributes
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
git -C "$candidate" commit -q --allow-empty -m 'Candidate clone has a newer baseline'
candidate_base=$(git -C "$candidate" rev-parse HEAD)
if git -C "$tooling" cat-file -e "$candidate_base^{commit}" 2>/dev/null; then
    echo 'publish regression: tooling unexpectedly has the candidate baseline' >&2
    exit 1
fi
VALIDATE_BASE="$candidate_base" "$tooling/scripts/validate.sh" --registry "$candidate"
echo 'publish regression: tooling fetched the explicitly trusted OID from the candidate clone'

# Publish an altered release against a draft baseline controlled by the candidate.
git -C "$candidate" rm -q -r -- git-index
git -C "$candidate" commit -qm 'Candidate baseline without published releases'
git -C "$candidate" update-ref refs/remotes/origin/main HEAD
mkdir -p "$candidate/packages/legacy"
cp "$tmp/changed-shard" "$candidate/packages/legacy/index.json"
cp -a "$fixture/scripts" "$candidate/"
VALIDATE_BASE=HEAD "$candidate/scripts/publish.sh"
if env -u VALIDATE_BASE "$tooling/scripts/validate.sh" --registry "$candidate" >"$tmp/candidate-base.log" 2>&1; then
    echo 'publish regression: tooling accepted the candidate origin/main' >&2
    exit 1
fi
grep -F 'published version 1.3.1 is immutable except for yanked' "$tmp/candidate-base.log"
echo 'publish regression: trusted tooling ignored the candidate origin/main'
