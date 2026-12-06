# Dorn Git registry format v1

This contract describes a plain Git repository with SHA-256 object format
(`git init --object-format=sha256`). It requires no registry server. A
Git registry configuration supplies a stable registry identity (an HTTPS URL
used as an identifier, compared byte-for-byte), a Git fetch URL/path, an
explicit update ref (normally `refs/heads/main`). Fetch location need not equal identity; normal Git transports,
mirrors, and local repositories are allowed. A package is identified by
(registry identity, name, version), never by a mirror URL or a namespace
alone.

## Layout

```text
git-index/v1/
  manifest.json
  packages/<name>.json
packages/<name>/v-<version-hash>/
  recipe.toml                     # only if backend = "recipe"
  patches/0001.patch              # only if listed in build.patches
  patches/0002.patch
  ...
import/                           # ecosystem tooling/config/reports; not trusted as runtime input
```

The [schemas](spec/) describe the shape of the two JSON documents; the
[canonical fixture](fixtures/) shows their exact encoding. Semantic constraints
below also apply (e.g. parsed SemVer, cfg and digest checks).
Only these derived paths are looked up; metadata never supplies arbitrary Git
file paths. Read raw bytes from ordinary Git file blobs (mode `100644`) at one
commit. Do not follow Git symlinks, gitlinks, filters or worktree substitutions.
The ecosystem owner owns `packages/**` and `import/**` in production.

A name has one to four slash-separated segments. Each matches
`[a-z][a-z0-9_-]{0,63}` and is not a DOS device name (`con`, `prn`,
`aux`, `nul`, `com1`–`com9`, `lpt1`–`lpt9`). An unscoped name,
`zlib`, and `madler/zlib` are distinct. Namespace allocation is registry
policy, not an implicit alias, trust boundary, or dependency fallback. The
release directory hash is lowercase hex BLAKE3-256 of the canonical,
case-sensitive SemVer version string (including prerelease and build
metadata). This avoids file-system case collisions without narrowing SemVer.

## Package shards

Each manifest key is a package name and its value is the BLAKE3 digest of the
canonical package JSON at `git-index/v1/packages/<name>.json`. The shard's
`name` must equal the manifest key. It contains a nonempty array `versions`.
Releases use SemVer 2.0.0 and retain build metadata as part of identity. The
array ordering is a serialization rule, not resolver precedence. Do not
rewrite a published release except to set or clear its `yanked` bit; publish
a new version for a correction. Do not remove a published release from a
later snapshot. Exclude yanked releases from fresh version selection;
exact historical locks still replay at their pinned commit.

- `metadata.license`: SPDX license expression, not a free-form license name
  (use a `LicenseRef-...` for non-listed licenses with the applicable terms
  retained by the publisher). `homepage` is an HTTP(S) URL or null;
  `language` is a nonempty string without control characters or null.
- `dependencies`: each entry has a name, Dorn SemVer requirement (`req`),
  optional `cfg` target condition (Dorn's normalized `cfg(...)` grammar),
  `features` list, and explicit `optional` and `default_features` booleans.
  `source` is null for the containing registry or an explicit Dorn registry
  source ID (`registry+<protocol>+<url>`), never a path or unconfigured
  registry. Cfg filters on the target; it is not a feature condition.
- `features`: map local feature names to sets of local feature names or
  `dep:<full-package-name>` to activate declared optional dependencies
  (all matching active edges). Feature names use ASCII letters, digits,
  underscore and hyphen, with at least one character. Missing `default`
  means empty; other local implications must be declared in the same release.
  No foreign recipe code is evaluated for features, dependencies, or cfg.
- `source`: one HTTPS archive URL, a `blake3:<64 lowercase hex>` content
  address, lowercase-hex `sha256` and/or `sha512` pins (64 and 128 digits;
  use null for the absent algorithm), and unsigned `strip_components`.
  All pins address the **same raw archive bytes** before decompression,
  extraction, repacking, or patching. The publisher verifies or establishes
  the upstream pins and computes BLAKE3 over the verified bytes before
  publication. Clients lock these checksums directly from metadata.
  On archive acquisition (including a CAS hit), verify the BLAKE3 and every
  present SHA pin before the bytes can be used; no placeholder digest is
  admissible. HTTPS URL fields must have a host and no user credentials,
  whitespace, control characters, or backslashes. Registry identity and
  archive URLs must not have fragments; the registry identity is never
  dereferenced to validate the registry identity.
- `build`: existing backend name (`autotools`, `cmake`, `meson`, `msbuild`
  or `recipe`), backend options as string values, a `recipe` digest or null,
  and ordered `patches` digests (maximum 9999). An option name must be
  nonempty with no control characters; values may not contain NUL. Options
  have the existing backend meanings; this format does not change their
  target support. Optional `source_subdir` selects a directory relative to the
  staged source root after stripping and patching. Omission means the staged
  root. Slash-separated components must not be empty, `.` or `..` and must
  not contain a colon, backslash, or control character. The resolved directory
  must stay inside the staged tree.
- `provenance`: `ecosystem` (single name segment, e.g. `vcpkg`,
  `conan`, `xmake`, `spack`), `upstream_url` (HTTP(S) upstream recipe
  repository or archive), `upstream_ref` (recipe/port path or upstream
  recipe reference), `upstream_revision` (full upstream commit OID for
  Git; immutable upstream recipe revision/pin otherwise), SemVer
  `importer_version`, and `status`. References/revisions are nonempty
  strings without whitespace or control characters. `verified` requires
  all upstream fields and a non-`dorn` ecosystem; it asserts conversion
  review/validation, not just successful parsing. `native` requires
  `ecosystem: "dorn"` and all four upstream/importer fields null.
  Incomplete, rejected and ambiguous conversions are not in resolver
  shards, including as yanked placeholders. Keep their diagnostics under
  `import/` or outside the runtime tree. Published packages retain
  applicable upstream license notices and terms; the SPDX expression is
  an index field, not a substitute for those terms.

### Recipes and patches

For backend `recipe` the digest is required and authenticates the exact UTF-8
`recipe.toml` blob. Other backends require it to be null. Dorn recipe v1 is
shared with the local/sparse TOML registry. Its name, version, source URL,
BLAKE3 source pin, strip count and patch list must match the release;
paths in its patch list are exactly `patches/0001.patch`, … in declared order.
Patch file names are always 1-based, four decimal digits. The digests bind
raw patch bytes in application order. Both recipe and patch blobs must be
verified before use; recipes are not reserialized for hashing. A recipe is
not downloaded on metadata-only resolution.

For Git registry releases, extract the verified archive privately, honoring
the strip count, and apply each verified unified-diff patch (the standard `a/` and `b/` prefixes
are stripped) to the private source tree in order. Paths and resulting
file accesses must stay within the source root; fail on escape, reject patch
failure, and never mutate archive CAS content. The sidecar, not any
archive-supplied `recipe.toml`, is the build recipe. Preserve existing recipe
sandbox/target semantics. This staging is a client responsibility. Local and
sparse TOML registries use embedded recipes with pre-applied patches and no
stripping by the recipe backend. Git registry build/cache identity must commit
to recipe and ordered patch digests, strip count, and source subdirectory, in addition to the raw source
digest, build options, and existing toolchain/dependency inputs.

## Deterministic encoding

The manifest and package shards are canonical UTF-8 JSON,
with no BOM: no insignificant whitespace except for exactly one terminal
LF; object keys recursively sorted by unsigned UTF-8 byte order; duplicate
keys and unknown fields rejected. All stated fields are required unless explicitly optional. Omit an absent
`source_subdir`; elsewhere absence is represented by JSON `null` only where specified. Use the
short escapes for quotation mark, backslash, backspace, tab, LF, form feed
and CR; encode other U+0000–U+001F controls as lowercase `\u00xx`. Emit
other Unicode scalars unescaped, without normalization. All numeric values
are unsigned decimal integers without leading zeroes (except `0`) and at
most 2^53−1; no floats or exponents. BLAKE3 and SHA pins use lowercase
hex.

Order version arrays lexically by canonical SemVer string (Dorn's SemVer
serialization, not precedence), and dependency arrays by the unique tuple
(name, source, cfg), with null before strings. A SemVer requirement uses
Dorn's canonical SemVer requirement display (comma-space between comparators);
cfg uses `dorn-core::cfg::CfgExpr` display. Sort dependency feature requests,
and feature implications as unique lexical sets. Patch
arrays retain declared application order. Each digest written as
`blake3:<hex>` is an unkeyed BLAKE3-256 of the exact bytes it identifies.
The top-level snapshot digest is BLAKE3 of canonical `manifest.json`,
including its LF. The manifest digest indirectly commits to all package
metadata, recipes and patches.
For the same input snapshot, encoders must
emit identical output irrespective of traversal order or platform.

## Manifest and trust boundary

The manifest contains `schema`, `registry`, and `packages`, a map from package
names to BLAKE3 shard digests. Read it from the exact Git commit. A new
resolution relies on the configured Git origin and the review controls on
its ref. Digests detect inconsistent content; they do not identify a publisher
or prove that a ref is current. A lock selects an exact historical snapshot.

## Sync and locking

1. Fetch the configured ref into temporary/private client state via Git.
   Verify SHA-256 object format and resolve the ref to a commit, not a tag
   or blob masquerading as a revision. Do not use a mutable worktree.
2. Read the canonical manifest at that OID and check its registry identity.
   A depth-one shallow fetch suffices; ancestry is not required. A server
   supporting partial clone can omit blobs via `blob:none`. Ordinary full
   Git fetch is the fallback.
3. Compare manifest package keys and digests to the accepted snapshot.
   Reuse validated shards by digest after checking name, fetch only changed
   or missing shards needed by the resolver, and lazily fetch sidecar blobs
   needed to build. A missing name is absent from that snapshot. No Git diff
   driver, change list, or traversal of `import/` is required. Keep cached
   shard/digest data scoped to the current manifest; never use an old
   shard as a fallback after a new snapshot removes or changes its digest.
4. Promote the accepted head. Retain Git objects needed by local locks;
   private refs can protect locked commits from pruning. Offline resolution
   requires a cached snapshot and the shards it uses. Offline locked install
   requires the exact locked commit and manifest digest, its metadata and
   sidecars, and either verified archives in CAS or reusable build artifacts.
   Missing data must not move a lock to another commit.

**Implementation guidance (non-normative):** The manifest digest map
is sufficient to find changed package shards; publishers need not generate
per-commit change lists. In a
[local scale check](https://github.com/dorn-project/dorn/tree/953116cb438a75f125ad38f6ef39599ca52c021488b3cbcff3f28c947a379691/crates/dorn-index/bench)
with a negotiated Git base and 50,000 packages, the manifest contributed under
5 KB to the thin pack after 100 packages changed. A server sending the manifest
without a delta base can cost more; measure the transport before changing the
manifest layout.

### Lockfile contract for clients

Per registry snapshot record the canonical registry source ID (a Dorn
registry identity, not a new Git dependency ID), format 1, full lowercase
64-hex SHA-256 **commit OID** and the manifest BLAKE3 digest.
The revision is nonzero and never an abbreviated hash, ref, or tree OID.
Per selected package record the usual source ID, name, version, resolved
dependency graph and per-target features, referencing its registry snapshot.
Retain the archive URL, BLAKE3 checksum, present SHA-256/SHA-512 pins, and the
selected release provenance for offline SBOMs. Use the pinned commit and
manifest digest for all remaining build metadata (strip count, source subdirectory, backend,
options, recipe and patch digests); never resolve these from a current
ref. The Git transport URL and update ref are local policy. Clients may share a snapshot record across
packages. This specifies semantic lock fields, not their lockfile spelling.

## Versioning and format selection

Every JSON document has `schema: 1`; reject unknown versions and fields.
New incompatible semantics require a new schema and path. The local/sparse TOML registry v1 (`config.toml`,
`index/<name>.toml`) is a separate format. Select the Git
registry explicitly, not through HTTP negotiation. Missing files or failed
verification are errors; do not fall back to the TOML registry. Both formats
use the same source-scoped package model, resolver and recipe v1 schema.
