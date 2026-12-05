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
the prior published commit or ref instead. If unset, the validator uses the
merge-base of `HEAD` and local `origin/main`, when available. It extracts
that immutable Git snapshot and checks both registries for rewritten or
removed releases. Only a missing baseline or a registry's first snapshot
skips its history check; an explicitly supplied ref that cannot be resolved
is an error. PR validation fetches and uses the PR base SHA.

## Trust roots and key storage

The coordinator/registry owner authorizes production keys; none have been
provisioned here. The golden key is public and **test-only**.
Generate private seeds outside the checkout in a directory restricted to the
signer; control access to backups as well. Never commit or transmit a seed
with a batch. The examples below use disposable keys and the golden registry;
`dorn_index` is the path to the pinned binary, and `key_dir` is a new
directory outside both checkouts.

```sh
mkdir -m 700 "$key_dir"
umask 077
"$dorn_index" keygen --key "$key_dir/active.seed" --public-key "$key_dir/active.pin"
```

Check public pins through an independent channel before trusting them.
For production validation, commit only authorized public pins under
[`keys/production/`](keys/README.md). Clients get their pins out of band;
they must not trust keys simply because the registry serves them.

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
   registry owner that leaves time for review and renewal. The rehearsal
   below uses a 24-hour window, not a production policy.
3. Build, sign and verify. Set `root` to the candidate checkout, `previous`
   to a trusted copy of the published checkout, `registry` to the registry
   ID and `sequence` to the reserved number. For the first-ever snapshot,
   omit `--previous`; there is no published baseline.

   ```sh
   issued_at=$(date -u +%s)
   expires_at=$((issued_at + 86400))
   "$dorn_index" build --root "$root" --registry "$registry" --sequence "$sequence" --issued-at "$issued_at" --expires-at "$expires_at" --previous "$previous"
   "$dorn_index" sign --root "$root" --key "$key_dir/active.seed"
   "$dorn_index" verify --root "$root" --registry "$registry" --trusted-key "$key_dir/active.pin" --previous "$previous"
   ```

4. Commit the authoring inputs, sidecars and generated index (including
   its signature) together. Open a PR with the provenance and validation
   results. If a different batch lands first, rebuild, sign and verify
   against the new published tip with a fresh sequence before merging.

## Rotate a key

Authorize and distribute the new public pin out of band before retiring the
old pin. During overlap, sign each batch with both seeds and verify
separately with each pin; one verification with both pins would only show
that at least one is valid.

```sh
"$dorn_index" keygen --key "$key_dir/next.seed" --public-key "$key_dir/next.pin"
"$dorn_index" sign --root "$root" --key "$key_dir/active.seed" --key "$key_dir/next.seed"
"$dorn_index" verify --root "$root" --registry "$registry" --trusted-key "$key_dir/active.pin" --previous "$previous"
"$dorn_index" verify --root "$root" --registry "$registry" --trusted-key "$key_dir/next.pin" --previous "$previous"
```

Once consumers have the new pin, stop signing with the old one and remove
it from the trusted set through a separately reviewed pin update.
