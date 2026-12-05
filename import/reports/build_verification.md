# Linux Build Verification Report (Dorn)

- **Total standalone packages build-tested on Linux:** 612
- **Passed (`dorn publish` + `dorn install`):** 447 (73.0%)
- **Failed:** 165
- **New Batch 3 packages published (100% build-verified):** 183
- **Pre-existing `main` packages yanked (`yanked: true`):** 110 (273 releases, including `lz4`, `libuv`, `enet`, `clipper`, `ada`)
- **New failing packages quarantined (not published):** 55
- **New unverified packages with external deps quarantined (not published):** 164

## Failure Breakdown

| Category | Count |
| --- | ---: |
| `build_error` | 96 |
| `missing_or_failed_configure` | 38 |
| `patch_failed` | 20 |
| `missing_cmakelists` | 9 |
| `download_error` | 1 |
| `publish_failed` | 1 |
