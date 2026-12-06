# Dorn Registry Build Verification Report (Batch 4 — Clean Environment)

- **Environment:** Linux (Ubuntu), CMake 4.5.1, clean environment (`CMAKE_POLICY_VERSION_MINIMUM` unset)
- **Catalog totals:** **837** packages (**1,710** releases) — **487** active non-yanked packages (**769** active releases), **0** unverified active releases

## Clean-Environment CMake 4.5 Re-Verification (All 609 Active Standalone CMake Releases)

- **Passed as-is (clean env):** 497
- **Fixed by embedding `cmake.CMAKE_POLICY_VERSION_MINIMUM = "3.5"` in recipe (`+dorn.N` revisions, old broken versions yanked):** 87 (including `cjson` `1.7.15+dorn.1`, `1.7.17+dorn.1`, `1.7.18+dorn.1`)
- **Still failed and canonically yanked:** 25 standalone CMake releases + 2 active dependency-bearing packages (`continuable, libid3tag`)

## Foundational Dependencies & Newly Unblocked Dependents (+11 Verified Packages)

- **Foundational packages added & clean-env verified (3):** `eigen3`, `nlohmann-json`, `oatpp`
- **Newly unblocked dependents verified topologically & published as `+dorn.1` revisions (8):** `autodiff`, `cgal`, `frugally-deep`, `inja`, `oatpp-consul`, `oatpp-mongo`, `oatpp-ssdp`, `oatpp-zlib`
