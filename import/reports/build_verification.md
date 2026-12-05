# Linux Build Verification Report

Verified with `dorn publish` + `dorn install` (`CMAKE_POLICY_VERSION_MINIMUM=3.5`).

- **Standalone packages tested:** 612 (447 passed / 165 failed — **73.0%**)
- **Pre-existing dependency-bearing packages tested (topological):** 29 (21 passed / 8 failed; 248 unresolvable due to missing/yanked deps)
- **Total non-yanked Linux-build-verified packages on branch:** **468** (447 standalone + 21 dependency-bearing)
- **Total yanked pre-existing packages:** 366 (110 standalone failures + 256 dependency-bearing failures/unresolvable)
- **Quarantined new failing packages (not published):** 0
- **Quarantined new unverified dependency packages (not published):** 0

## Verified Dependency-Bearing Packages (21)

`btoon`, `continuable`, `daw-utf-range`, `ebml`, `hdrhistogram-c`, `knncolle`, `knncolle-annoy`, `knncolle-hnsw`, `knncolle-kmknn`, `libdvdnav`, `libdvdread`, `libid3tag`, `libspatialindex`, `libxdf`, `ltla-cppkmeans`, `ltla-powerit`, `ltla-subpar`, `matajoh-libnpy`, `ms-ifc-sdk`, `neko-event`, `osmanip`

## Dependency-Bearing Build Failures (8)

| Package | Version | Ecosystem | Backend | Error |
| --- | --- | --- | --- | --- |
| `capnproto` | `1.1.0` | xmake | cmake | build failed: error: invalid, duplicate, or unsupported artifact path: "/tmp/upstream/dep-verify/cache/build/3a4831467b2 |
| `d3d12-memory-allocator` | `3.3.0` | vcpkg | cmake | build failed: compilation terminated. \| ninja: build stopped: subcommand failed. \|   hint: re-run with `-v` or inspect |
| `jpegoptim` | `1.4.6` | spack | autotools | build failed: make: *** Waiting for unfinished jobs.... \| make: *** [<builtin>: misc.o] Error 1 \|   hint: re-run with  |
| `libgcrypt` | `1.10.0` | xmake | autotools | build failed: configure: error: libgpg-error is needed. \|                 See ftp://ftp.gnupg.org/gcrypt/libgpg-error/  |
| `libmo_unpack` | `3.1.2` | spack | cmake | build failed: [17/20] Building C object src/CMakeFiles/mo_unpack.dir/wgdos_pack.c.o \| ninja: build stopped: subcommand  |
| `libpipeline` | `1.5.7` | spack | autotools | build failed: error: invalid, duplicate, or unsupported artifact path: "/tmp/upstream/dep-verify/cache/build/4c914c5c735 |
| `lunasvg` | `3.5.0` | conan | cmake | build failed: error: install conflicts at ["/tmp/upstream/dep-verify/consumer/lunasvg/prefix/include/plutovg/plutovg.h", |
| `mbits-utfconv` | `1.0.4` | conan | cmake | build failed:  \| -- Configuring incomplete, errors occurred! \|   hint: re-run with `-v` or inspect `dorn-*.log` in the |

## Re-verified Fixed Revisions (`+dorn.1` via `dorn#59` & `-p0`->`-p1` Patch Normalization)

- **49** additional empty-root packages are now automatically quarantined at import time (`missing_root_build_file`), raising the standalone pass rate to **457 / 563 (81.2%)**.
- **10** previously yanked pre-existing packages now pass Linux build verification and are published as new `<version>+dorn.1` revisions (old broken releases remain `yanked: true` per SPEC):
  `cppcodec`, `entityx`, `gsl`, `jsonformoderncpp`, `libaom-av1`, `libffi`, `libproperties`, `libtasn1`, `libuuid`, `nanomsg`
- **Updated total non-yanked Linux-build-verified packages:** **478** (457 standalone + 21 dependency-bearing)
