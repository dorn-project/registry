# Maintaining the Dorn registry

Run `./scripts/validate.sh` from the checkout. It builds a pinned
`dorn-index` revision using Git (with SHA-256 object support) and Cargo,
then requires Python 3 and standard shell tools. Set `DORN_INDEX` to the
path of an already-built compatible binary to validate without fetching or
building anything. The validator rebuilds the index in a temporary copy,
checks it against the checkout, then verifies the snapshot and signature.
It always checks the [golden example](examples/golden/), not just production.

To set the publication baseline explicitly, run
`VALIDATE_BASE=HEAD ./scripts/validate.sh` when validating edits against
the snapshot at `HEAD`. For a committed batch, set `VALIDATE_BASE` to
the prior published commit or ref in the tooling checkout instead. If unset,
the validator uses the tooling checkout's `origin/main`, not any candidate ref.
If the tooling checkout lacks an explicitly trusted full commit ID, the
validator can fetch only that exact commit from the candidate checkout.
It extracts that immutable Git snapshot and checks both registries for rewritten or
removed releases. A trusted baseline is required even for a first publication.
Only a registry's first signed snapshot skips its history check. If there is
no local `origin/main`, fetch it in the tooling checkout or set `VALIDATE_BASE` explicitly.
CI reads the baseline and candidate directly from stored Git blobs, so
checkout filters and export attributes cannot change the bytes it validates.
Local scripts read candidate working files so they include uncommitted edits,
but materialize the baseline from stored blobs. PR validation fetches the base
SHA and runs that commit's validator against the PR tree. It uses the PR
validator only for bootstrap when the base has no scripts. Configure branch protection to require the
`Validate registry / validate` check. Validation after a push to main
uses the previous main commit.

Signing and validation use pins from that baseline, never from the proposed
checkout. When the baseline has no registry pins, set
`DORN_REGISTRY_BOOTSTRAP_PIN` to an independently authorized public pin.
The candidate must contain exactly that pin in its final set unless a
maintainer approves a different set through `DORN_REGISTRY_APPROVED_PINS`.
For CI, the registry owner configures it as a repository variable, not in
the PR. Once the baseline has pins, the bootstrap variable is ignored.

## Trust roots and key storage

The coordinator/registry owner authorizes production keys; none have been
provisioned here. An authorized maintainer generates the production Ed25519
seed offline using `dorn-index keygen`. Keep the raw seed in an encrypted
maintainer or release secret store, with backups and access restricted to
authorized signers. A signer or protected release job mounts it as a private
file (mode 0600) outside all checkouts and sets `DORN_REGISTRY_SEED_FILE` to
its path. Expose the seed only to tooling from a trusted ref (protected
`main` or an explicitly reviewed, pinned commit), never to candidate
scripts, PR jobs, logs or Git. The publisher passes an open file descriptor
to `dorn-index`, not the value or original path.

Real snapshots currently use the **pre-release staging key** in
`keys/staging.pub`. The staging signing host keeps its seed at
`~/.config/dorn-registry/staging.seed` outside Git; ecosystem contributors
who do not have signing access hand batches to the staging signer. The
golden key is separate, public and **test-only**.

For a disposable key rehearsal against the golden registry,
`dorn_index` is the path to the pinned binary, and `key_dir` is a new
directory outside both checkouts.

```sh
mkdir -m 700 "$key_dir"
umask 077
"$dorn_index" keygen --key "$key_dir/active.seed" --public-key "$key_dir/active.pin"
```

Check public pins through an independent channel before trusting them.
For production validation, commit only authorized public pins under
[`keys/production/`](keys/README.md). If those pins exist, the validator
does not fall back to the staging pin. The client owner ships the public
pins in Dorn's built-in default registry configuration: staging for
pre-release builds and an authorized production pin for release. An explicit
project pin list replaces the built-in list. Clients never take trust roots
from the registry itself.

## Publish an importer batch

1. On a branch from the current registry tip, add or update canonical
   `packages/<name>/index.json` and put any recipes and patches in the
   [specified release directories](SPEC.md#recipes-and-patches).
   Check upstream archive digests, license notices and provenance. Do not
   rewrite or drop published versions; only their yank flag may change.
2. Reserve the next sequence against the last published snapshot. Any
   changed snapshot, including a validity-only refresh, needs a higher
   signed sequence. Set UTC issuance and expiry times explicitly. Renewal
   must land before expiry; choose a production validity window with the
   registry owner that leaves time for review and renewal.
3. From a separate checkout at a trusted ref, the signer builds, signs
   and verifies in one command. Pass the contributor checkout as data
   with `--registry`; never run its scripts with the seed available.

   ```sh
   DORN_REGISTRY_SEED_FILE="$HOME/.config/dorn-registry/staging.seed" \
     ./scripts/publish.sh --registry "$candidate"
   ```

   By default the publisher explicitly fetches `origin/main` from the
   trusted tooling checkout and uses it as the baseline, not the candidate
   or the local `HEAD`. Set `VALIDATE_BASE` to use a specific trusted ref
   available in the tooling checkout instead. It starts at sequence 1,
   otherwise advances by one, and defaults
   to current UTC issuance and the format's maximum 30-day validity window.
   An unchanged snapshot is a no-op only if it still passes all validation
   pin checks, including approval and signatures for newly added pins.
   When signing changed inputs,
   the publisher also checks the working manifest's signature with OpenSSL
   (3.x) and advances past its sequence even if it has not been committed.
   Set `DORN_REGISTRY_REFRESH=1` to renew intentionally. You may set
   `DORN_REGISTRY_SEQUENCE` above both the published and working signed
   sequences, or set `DORN_REGISTRY_ISSUED_AT` and
   `DORN_REGISTRY_EXPIRES_AT` explicitly (UTC Unix seconds).
   An expired snapshot must be renewed. For existing imports that contain
   only generated shards, the publisher and validator stage those bytes as
   authoring inputs only if the shard exists in the trusted baseline,
   even if that baseline predates signed snapshots.
   Deleting a draft package's authoring input withdraws it on the next
   publish; remove any draft sidecars as well. Neither script edits
   `packages/` or `import/`. If a package has an authoring input, update it
   instead of hand-editing the generated shard. If both exist and disagree,
   publishing fails unless the generated shard is unchanged from the baseline.
4. Commit the authoring inputs, sidecars and generated index (including
   its signature) together. Open a PR with the provenance and validation
   results. If a different batch lands first, rebase and publish against
   the new tip with a fresh sequence before merging.

## Rotate a key

Authorize and distribute the new public pin out of band before retiring the
old pin. A key change must verify under the base pins, the final pin set,
and independently under every newly added pin.
Before merging a rotation PR, a repository admin must set the Actions
variable `DORN_REGISTRY_APPROVED_PINS` to the complete final production
pin set (or the staging pin if falling back to staging). Supply explicit
`ed25519:...` pins separated by whitespace or commas; order does not
matter. Clear the variable after the rotation merges and validation on
`main` passes.

For a staging-to-production rotation, keep `keys/staging.pub` in the
candidate and add the authorized new pin to `keys/production/`. From the
trusted checkout, publish with both seed files (kept outside all checkouts).
`DORN_REGISTRY_REFRESH=1` forces signing even when package inputs have
not changed. Then validate against the same trusted baseline.

```sh
DORN_REGISTRY_REFRESH=1 \
  DORN_REGISTRY_APPROVED_PINS=$(<"$key_dir/next.pin") \
  DORN_REGISTRY_SEED_FILE="$HOME/.config/dorn-registry/staging.seed" \
  DORN_REGISTRY_SEED_FILE_2="$key_dir/next.seed" \
  ./scripts/publish.sh --registry "$candidate"
DORN_REGISTRY_APPROVED_PINS=$(<"$key_dir/next.pin") \
  VALIDATE_BASE=origin/main ./scripts/validate.sh --registry "$candidate"
```

Once consumers have the new pin, stop signing with the old one. Retain the
old verification pin in clients that must replay historical locks; remove
it from other trusted sets through a separately reviewed pin update.
