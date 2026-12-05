# Golden mini-registry

This complete registry is a local example, not a production source.
`scripts/validate.sh` checks its signature with the public fixture key at
`keys/golden-test.pin` (relative to the repository root) and uses the
manifest's signed issuance time for deterministic fixture checks. Live
clients enforce current-time freshness and the 30-day validity limit.
The key is **test-only**.

| Package | Upstream archive | SPDX |
| --- | --- | --- |
| `lz4/lz4` 1.10.0 | [GitHub release](https://github.com/lz4/lz4/releases/download/v1.10.0/lz4-1.10.0.tar.gz) | BSD-2-Clause (library sources used by the recipe) |
| `madler/zlib` 1.3.1 | [zlib fossil archive](https://zlib.net/fossils/zlib-1.3.1.tar.gz) | Zlib |

SHA-256 and BLAKE3 were computed from the downloaded archives. The upstream
license notices are retained alongside each package. Both entries are
hand-authored, so they use `provenance.status: "native"` rather than
`"verified"`, which denotes a reviewed conversion from another ecosystem.
On Linux, both static libraries were compiled from the pinned archives and
used in compression/decompression round trips.
