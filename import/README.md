# Ecosystem Import Pipeline

Packages in `git-index/v1/packages/` and sidecar patches in `packages/` are generated
statically from ConanCenter, vcpkg, Xmake (`xmake-repo`), Spack (`spack-packages`),
and Meson WrapDB using `dorn-import` (`crates/dorn-import` in `dorn-project/dorn`).

- Foreign recipe code is never executed; incomplete or dynamic recipes are quarantined
  in `import/reports/quarantine.json` and summarized in `import/reports/summary.md`.
- Every published release is archive-verified (upstream SHA-256/SHA-512 checked +
  BLAKE3 content digest computed) and validated with `dorn-index`.
- Cross-ecosystem deduplication provenance is recorded in `import/provenance/<name>.json`.

## Re-running or updating

```bash
dorn-import run --config import/config.toml --output . --cache /tmp/upstream/archive-cache.json --jobs 16
dorn-import validate --registry .
```
