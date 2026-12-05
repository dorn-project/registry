# Package Ecosystem Import Summary

- **Published packages:** 1053
- **Published releases:** 2002 (1283 preserved from existing registry)
- **Cross-ecosystem deduplicated overlaps:** 23
- **Quarantined entries:** 18077
- **Archive cache hits / live fetches / failures:** 2004 / 0 / 0

## Raw Candidates by Ecosystem

| Ecosystem | Raw Candidates | Quarantined |
| --- | ---: | ---: |
| conan | 758 | 4132 |
| spack | 1204 | 9018 |
| vcpkg | 457 | 2475 |
| wrapdb | 0 | 367 |
| xmake | 207 | 2085 |

## Quarantine Breakdown by Category

| Category | Count |
| --- | ---: |
| `archive_verification_failed` | 98 |
| `custom_source_path` | 20 |
| `dynamic_dependencies` | 176 |
| `dynamic_options` | 46 |
| `dynamic_portfile` | 1234 |
| `dynamic_recipe` | 4604 |
| `dynamic_source` | 24 |
| `invalid_dependency` | 35 |
| `invalid_license` | 106 |
| `missing_file` | 11 |
| `missing_license` | 908 |
| `missing_root_build_file` | 3 |
| `missing_source` | 358 |
| `multiple_sources` | 27 |
| `non_semver` | 557 |
| `parse_error` | 230 |
| `profile_options` | 17 |
| `unsupported_archive` | 350 |
| `unsupported_backend` | 8807 |
| `unsupported_patch` | 466 |
