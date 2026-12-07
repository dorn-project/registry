import importlib.util
import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import unittest
from unittest.mock import patch
from urllib.error import HTTPError


spec = importlib.util.spec_from_file_location("import_sync", Path(__file__).with_name("import-sync.py"))
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)


class ImportSyncTest(unittest.TestCase):
    def test_validation_snapshot_preserves_patch_bytes_with_autocrlf(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shelf = root / "shelf"
            patch_path = "packages/fixture/v-fixture/fixture.patch"
            patch_bytes = b"diff --git a/demo b/demo\r\n"
            (shelf / patch_path).parent.mkdir(parents=True)
            (shelf / patch_path).write_bytes(patch_bytes)
            (shelf / "git-index").mkdir()
            (shelf / "git-index/manifest.json").write_bytes(b"{}\n")
            (root / ".gitattributes").write_bytes(b"/git-index/** -text\n/packages/** -text\n")
            with patch.dict(os.environ, {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.autocrlf",
                                         "GIT_CONFIG_VALUE_0": "true"}):
                sync.commit_validation_snapshot(root, shelf)
                stored = subprocess.check_output(["git", "-C", shelf, "show", f"HEAD:{patch_path}"])
            self.assertEqual(stored, patch_bytes)

    def test_dry_run_writes_validation_artifact_without_changing_registry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "registry"
            work = Path(tmp) / "work"
            record = root / sync.RECORD
            sync.write(record, {"old": "pass"})
            config = root / "import/config.toml"
            config.write_text("# unchanged\n")
            keys = {p: f"new-{p}" for p in sync.PLATFORMS}
            sync.write(work / "candidate/packages/fixture/index.json", {
                "name": "fixture", "versions": [{"version": "1.0.0", "dependencies": []}],
            })
            sync.write(work / "plan.json", [{
                "name": "fixture", "version": "1.0.0", "keys": keys, "todo": list(keys),
            }])
            for platform, key in keys.items():
                sync.write(work / "results" / platform / "result.json", {key: "pass"})
            argv = ["import-sync.py", "finalize", "--root", str(root), "--work", str(work),
                    "--mode", "full", "--dry-run"]
            with patch("sys.argv", argv), patch("builtins.print"):
                sync.main()
            self.assertEqual(sync.load(work / "validation.json"),
                             {"old": "pass", **{k: "pass" for k in keys.values()}})
            self.assertEqual(sync.load(record), {"old": "pass"})
            self.assertEqual(config.read_text(), "# unchanged\n")
            self.assertFalse((root / "packages").exists())
            self.assertEqual((work / "failures.txt").read_text(), "")

    def test_windows_timeout_kills_validation_tree_before_waiting_for_exit(self):
        timeout = subprocess.TimeoutExpired(("dorn", "build"), 600)
        with patch.object(sync.sys, "platform", "win32"), \
             patch.object(sync.subprocess, "Popen") as popen, \
             patch.object(sync.subprocess, "run") as taskkill:
            process = popen.return_value.__enter__.return_value
            process.pid = 42
            process.wait.side_effect = [timeout, 1]
            process.poll.return_value = 1

            def kill_tree(*args, **kwargs):
                process.wait.assert_called_once_with(timeout=600)
                process.kill.assert_not_called()

            taskkill.side_effect = kill_tree
            with self.assertRaises(subprocess.TimeoutExpired):
                sync.run_validation("dorn", "build", timeout=600, stdout=subprocess.DEVNULL)
            taskkill.assert_called_once_with(["taskkill", "/PID", "42", "/T", "/F"],
                                             stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
            self.assertEqual(process.wait.call_count, 2)

    def test_validation_registry_contains_only_the_planned_closure_on_each_platform(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "registry"
            candidate = Path(tmp) / "candidate"
            for name in ("app", "dependency", "published", "unrelated", "unplanned"):
                release = {"version": "1.0.0", "yanked": False, "dependencies": (
                    [{"name": "dependency", "req": "*"}] if name == "app" else [])}
                if name == "published":
                    sync.write(root / "git-index/v1/packages/published.json",
                               {"name": name, "versions": [release]})
                    continue
                sync.write(candidate / f"packages/{name}/index.json", {"name": name, "versions": [release]})
                sync.write(candidate / f"import/provenance/{name}.json",
                           {"name": name, "versions": {"1.0.0": {}}})
            keys = {p: f"app-{p}" for p in sync.PLATFORMS}
            plan_path = Path(tmp) / "plan.json"
            sync.write(plan_path, [
                {"name": "app", "version": "1.0.0", "keys": keys, "todo": list(keys)},
                {"name": "dependency", "version": "1.0.0", "todo": []},
                {"name": "unrelated", "version": "1.0.0", "todo": []},
            ])

            def run(*args, **kwargs):
                if args[0] == "index":
                    shelf = Path(args[3])
                    self.assertEqual(set(dict(sync.releases(shelf))), {("published", "1.0.0")})
                    self.assertEqual(set(dict(sync.releases(shelf, published=False))),
                                     {("app", "1.0.0"), ("dependency", "1.0.0")})
                elif args[-1] == "lock":
                    (kwargs["cwd"] / "dorn.lock").write_text('[[package]]\nname="app"\nversion="1.0.0"\n')
            with patch.object(sync, "run", side_effect=run), \
                 patch.object(sync, "run_validation", side_effect=run), \
                 patch.object(sync, "commit_validation_snapshot"):
                for platform in sync.PLATFORMS:
                    output = Path(tmp) / platform / "result.json"
                    sync.validate(root, candidate, plan_path, "dorn", "index", platform, output)
                    self.assertEqual(sync.load(output), {keys[platform]: "pass"})
                temporary_directory = tempfile.TemporaryDirectory

                class LockedTemporaryDirectory(temporary_directory):
                    def __exit__(self, *args):
                        super().__exit__(*args)
                        raise PermissionError("injected cleanup failure")

                with patch.object(sync.tempfile, "TemporaryDirectory", LockedTemporaryDirectory):
                    with self.assertRaises(PermissionError):
                        sync.validate(root, candidate, plan_path, "dorn", "index", "windows", output)
                self.assertEqual(sync.load(output), {keys["windows"]: "pass"})

    def test_publication_needs_all_three_platforms(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "registry"
            candidate = Path(tmp) / "candidate"
            release = {
                "version": "1.0.0", "yanked": False, "build": {"patches": []},
                "source": {"blake3": "fixture", "strip_components": 1},
                "features": {}, "dependencies": [],
            }
            path = Path("packages/fixture/index.json")
            sync.write(candidate / path, {"schema": 1, "name": "fixture", "versions": [release]})
            sync.write(candidate / "import/provenance/fixture.json",
                       {"name": "fixture", "versions": {"1.0.0": {"fixture": True}}})
            entries = sync.plan(root, candidate, "rev", "full", 0, 20)
            self.assertEqual(entries[0]["todo"], list(sync.PLATFORMS))
            keys = entries[0]["keys"]
            results = {p: {keys[p]: "pass"} for p in sync.PLATFORMS}
            results["windows"][keys["windows"]] = "fail"
            accepted, failures = sync.finalize(root, candidate, entries, results, "full")
            self.assertEqual(accepted, [])
            self.assertIn("windows", failures[0])
            self.assertFalse((root / path).exists())
            self.assertEqual(sync.load(root / sync.RECORD)[keys["windows"]], "fail")
            self.assertEqual(sync.plan(root, candidate, "rev", "incremental", 0, 20), [])
            entries = sync.plan(root, candidate, "rev2", "incremental", 0, 20)
            self.assertEqual(entries[0]["todo"], list(sync.PLATFORMS))
            results = {p: {entries[0]["keys"][p]: "pass"} for p in sync.PLATFORMS}
            accepted, failures = sync.finalize(root, candidate, entries, results, "full")
            self.assertEqual(accepted, [("fixture", "1.0.0")])
            self.assertEqual(failures, [])
            self.assertNotEqual(keys["linux"], sync.key(release, "new-rev", "linux"))
            sync.write(root / "git-index/v1/packages/fixture.json", sync.load(root / path))
            day = sync.bucket("fixture", "1.0.0")
            entries = sync.plan(root, candidate, "new-rev", "revalidate", day, 20)
            self.assertEqual(len(entries), 1)
            self.assertFalse(sync.plan(root, candidate, "new-rev", "revalidate", (day + 1) % 30, 20))
            updated_results = {p: {entries[0]["keys"][p]: "fail"} for p in sync.PLATFORMS}
            before = (root / path).read_bytes()
            accepted, failures = sync.finalize(root, candidate, entries, updated_results, "revalidate")
            self.assertEqual(accepted, [])
            self.assertTrue(failures)
            self.assertEqual((root / path).read_bytes(), before)
            self.assertEqual(sync.plan(root, candidate, "new-rev", "revalidate", day, 20), [])

    def test_dry_run_records_missing_platform_results_without_publishing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, candidate, work = (Path(tmp) / name for name in ("registry", "candidate", "work"))
            dry_record = work / "validation.json"
            keys = {p: f"demo-{p}" for p in sync.PLATFORMS}
            entry = {"name": "demo", "version": "1.0.0", "keys": keys, "todo": list(keys)}
            previous = {keys["windows"]: "pass"}
            sync.write(root / sync.RECORD, previous)
            results = {"linux": {keys["linux"]: "pass"}, "macos": {keys["macos"]: "fail"}}
            accepted, failures = sync.finalize(root, candidate, [entry], results, "full", dry_record)
            self.assertFalse(accepted)
            self.assertEqual(failures, ["demo@1.0.0: build validation failed on macos; missing build validation on windows"])
            self.assertEqual(sync.load(dry_record), {
                keys["linux"]: "pass", keys["macos"]: "fail", keys["windows"]: "missing",
            })
            self.assertEqual(sync.load(root / sync.RECORD), previous)
            with self.assertRaisesRegex(ValueError, "missing windows validation"):
                sync.finalize(root, candidate, [entry], results, "full")
            accepted, failures = sync.finalize(root, candidate, [entry], {}, "full", dry_record)
            self.assertFalse(accepted)
            self.assertEqual(failures, ["demo@1.0.0: missing build validation on linux, macos, windows"])
            self.assertEqual(sync.load(dry_record), dict.fromkeys(keys.values(), "missing"))

    def test_finalize_holds_transitive_dependents_when_a_batch_dependency_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, candidate = Path(tmp) / "registry", Path(tmp) / "candidate"
            entries = []
            results = {p: {} for p in sync.PLATFORMS}
            for name, dep in (("app", "middle"), ("middle", "leaf"), ("leaf", None), ("unrelated", None)):
                dependencies = [{"name": dep, "req": "^1.0"}] if dep else []
                version = "1.0.0"
                sync.write(candidate / f"packages/{name}/index.json", {
                    "name": name, "versions": [{"version": version, "dependencies": dependencies}],
                })
                sync.write(candidate / f"import/provenance/{name}.json",
                           {"name": name, "versions": {version: {}}})
                keys = {p: f"{name}-{p}" for p in sync.PLATFORMS}
                entries.append({"name": name, "version": version, "keys": keys, "todo": list(keys)})
                for p, key in keys.items():
                    results[p][key] = "fail" if name == "leaf" and p == "windows" else "pass"
            accepted, failures = sync.finalize(root, candidate, entries, results, "incremental")
            self.assertEqual(accepted, [("unrelated", "1.0.0")])
            self.assertIn("app@1.0.0: pending proposed dependency middle@1.0.0", failures)
            self.assertIn("middle@1.0.0: pending proposed dependency leaf@1.0.0", failures)
            self.assertEqual(sync.load(root / sync.RECORD)["app-windows"], "pass")
            self.assertEqual(set(dict(sync.releases(root, published=False))), set(accepted))

    def test_finalize_holds_dependents_until_batch_upgrades_are_validated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, candidate = Path(tmp) / "registry", Path(tmp) / "candidate"
            base = {"build": {"patches": []}, "source": {"blake3": "fixture", "strip_components": 1},
                    "features": {}, "dependencies": []}
            app = dict(base, version="1.0.0", dependencies=[{"name": "lib", "req": "*"}])
            older, newer = dict(base, version="1.0.0"), dict(base, version="2.0.0")
            lib_shard = root / "git-index/v1/packages/lib.json"
            sync.write(lib_shard, {"name": "lib", "versions": [older]})
            for name, versions in (("app", [app]), ("lib", [older, newer])):
                sync.write(candidate / f"packages/{name}/index.json", {"name": name, "versions": versions})
                sync.write(candidate / f"import/provenance/{name}.json",
                           {"versions": {release["version"]: {} for release in versions}})
            entries = sync.plan(root, candidate, "rev", "full", 0, 2)
            self.assertEqual([(e["name"], e["version"]) for e in entries], [("app", "1.0.0"), ("lib", "2.0.0")])
            results = {p: {entry["keys"][p]: "pass" for entry in entries} for p in sync.PLATFORMS}
            failed_results = {**results, "windows": {**results["windows"], entries[1]["keys"]["windows"]: "fail"}}
            accepted, failures = sync.finalize(root, candidate, entries, failed_results, "full", Path(tmp) / "dry")
            self.assertEqual(accepted, [("app", "1.0.0")])
            self.assertEqual(failures, ["lib@2.0.0: build validation failed on windows"])
            accepted, failures = sync.finalize(root, candidate, entries, results, "full")
            self.assertEqual(accepted, [("lib", "2.0.0")])
            self.assertEqual(failures, ["app@1.0.0: dependency candidates changed; revalidation required"])
            sync.write(lib_shard, {"name": "lib", "versions": [older, newer]})
            retry, = sync.plan(root, candidate, "rev", "full", 0, 2)
            self.assertEqual(retry["name"], "app")
            self.assertEqual(retry["todo"], list(sync.PLATFORMS))
            self.assertNotEqual(retry["keys"], entries[0]["keys"])
            results = {p: {retry["keys"][p]: "pass"} for p in sync.PLATFORMS}
            self.assertEqual(sync.finalize(root, candidate, [retry], results, "full"), ([("app", "1.0.0")], []))

    def test_finalize_does_not_hold_upgrade_for_an_inactive_optional_dependency(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, candidate = Path(tmp) / "registry", Path(tmp) / "candidate"
            base = {"build": {"patches": []}, "source": {"blake3": "fixture", "strip_components": 1},
                    "features": {}, "dependencies": []}
            app = dict(base, version="1.0.0", features={"extras": ["dep:lib"]},
                       dependencies=[{"name": "lib", "req": "*", "optional": True}])
            older = dict(base, version="1.0.0")
            newer = dict(base, version="2.0.0", dependencies=[{"name": "app", "req": "*"}])
            sync.write(root / "git-index/v1/packages/lib.json", {"name": "lib", "versions": [older]})
            for name, versions in (("app", [app]), ("lib", [older, newer])):
                sync.write(candidate / f"packages/{name}/index.json", {"name": name, "versions": versions})
                sync.write(candidate / f"import/provenance/{name}.json",
                           {"versions": {release["version"]: {} for release in versions}})
            entries = sync.plan(root, candidate, "rev", "full", 0, 2)
            results = {p: {entry["keys"][p]: "pass" for entry in entries} for p in sync.PLATFORMS}
            self.assertEqual(sync.finalize(root, candidate, entries, results, "full"),
                             ([("app", "1.0.0"), ("lib", "2.0.0")], []))

    def test_revalidation_keeps_exact_versions_separate_and_retains_legacy_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            name = "zlib"
            versions = ("1.4.0", "1.4.0+dorn.1")
            source = {"blake3": "same-archive", "strip_components": 1}
            build = {"patches": []}
            payload = {"source": source, "build": build, "features": {}, "dependencies": []}
            sync.write(root / f"git-index/v1/packages/{name}.json",
                       {"name": name, "versions": [dict(payload, version=v) for v in versions]})
            old_key = sync.digest([source["blake3"], 1, build, [], {}, "dorn", "linux"])
            sync.write(root / sync.RECORD, {old_key: "pass"})
            self.assertNotEqual(sync.bucket(name, versions[0]), sync.bucket(name, versions[1]))
            expected = {old_key: "pass"}
            for version, status in zip(versions, ("pass", "fail"), strict=True):
                entries = sync.plan(root, root / "candidate", "dorn", "revalidate", sync.bucket(name, version), 20)
                self.assertEqual([entry["version"] for entry in entries], [version])
                keys = entries[0]["keys"]
                self.assertTrue(set(keys.values()).isdisjoint(expected))
                results = {p: {key: status} for p, key in keys.items()}
                sync.finalize(root, root / "candidate", entries, results, "revalidate")
                expected.update({key: status for key in keys.values()})
                self.assertEqual(sync.load(root / sync.RECORD), expected)

    def test_offline_discovery_keeps_existing_revision(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "work"
            work.mkdir()
            path = root / "import/config.toml"
            path.parent.mkdir()
            path.write_text('[[sources]]\necosystem = "vcpkg"\npath = "ports"\n'
                            'upstream_url = "https://example.org/ports"\nupstream_revision = "pinned"\n')
            self.assertFalse(sync.discover(root, work, "incremental", offline=True))
            self.assertEqual((work / "next.toml").read_text(), path.read_text())
            self.assertIn(str(root / "ports"), (work / "current.toml").read_text())

    def test_unchanged_dry_run_stages_inputs_and_writes_empty_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "work"
            config = root / "import/config.toml"
            config.parent.mkdir()
            config.write_text('[[sources]]\necosystem = "vcpkg"\npath = "ports"\n'
                              'upstream_url = "https://example.org/ports"\nupstream_revision = "same"\n')
            flags = ["--root", str(root), "--work", str(work), "--mode", "incremental"]
            with patch.object(sys, "argv", ["import-sync.py", "discover", *flags, "--run-unchanged"]), \
                 patch.object(sync, "probe_source", return_value=("same", None)), \
                 patch.object(sync, "stage_source", return_value=False) as stage, \
                 patch("builtins.print") as printed:
                sync.main()
                stage.assert_called_once()
                printed.assert_called_once_with("true")
            with patch.object(sys, "argv", ["import-sync.py", "plan", *flags, "--revision", "dorn"]), \
                 patch("builtins.print"):
                sync.main()
            self.assertEqual(sync.load(work / "plan.json"), [])
            with patch.object(sys, "argv", ["import-sync.py", "finalize", *flags, "--dry-run"]), \
                 patch("builtins.print"):
                sync.main()
            self.assertEqual(sync.load(work / "validation.json"), {})
            self.assertFalse((root / sync.APPLIED_CONFIG).exists())

    def test_full_dry_run_does_not_overwrite_a_pending_http_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "sync"
            cache = root / "source-metadata-cache"
            config = root / "import/config.toml"
            config.parent.mkdir()
            url = sync.SNAPSHOTS["homebrew"][1]
            old = hashlib.sha256(b"pinned").hexdigest()
            new = hashlib.sha256(b"latest").hexdigest()
            config.write_text('[[sources]]\necosystem = "homebrew"\npath = "formulae"\n'
                              f'upstream_url = "{url}"\nupstream_revision = "{old}"\n')
            pending = root / sync.PENDING_SOURCES
            sync.write(pending, [["homebrew", url, old]])
            relative = Path("http-snapshots") / sync.digest(["homebrew", url])
            pinned = cache / relative
            pinned.parent.mkdir(parents=True)
            pinned.write_bytes(b"pinned")
            args = ["import-sync.py", "discover", "--root", str(root), "--work", str(work),
                    "--mode", "full", "--snapshot-cache", str(cache), "--dry-run"]
            with patch.object(sys, "argv", args), patch.object(sync, "probe_source", return_value=(new, b"latest")), \
                 patch("builtins.print"):
                sync.main()
            self.assertEqual((work / "sources/0/formula.json").read_bytes(), b"latest")
            scratch = work.with_name(work.name + "-dry-run-source-metadata-cache")
            self.assertEqual((scratch / relative).read_bytes(), b"latest")
            self.assertEqual(pinned.read_bytes(), b"pinned")
            self.assertEqual(sync.load(pending), [["homebrew", url, old]])

    def test_import_plan_caps_releases_not_packages(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "registry"
            work = Path(tmp) / "work"
            sync.write(work / "candidate/packages/fixture/index.json", {
                "name": "fixture",
                "versions": [{
                    "version": f"1.0.{i}", "build": {"patches": []},
                    "source": {"blake3": str(i), "strip_components": 1},
                    "dependencies": [], "features": {},
                } for i in range(25)],
            })
            for mode in ("full", "incremental"):
                entries = sync.plan(root, work / "candidate", "rev", mode, 0, 20)
                self.assertEqual(len(entries), 20)
                self.assertEqual([item["version"] for item in entries],
                                 [f"1.0.{i}" for i in range(20)])

    def test_cap_does_not_separate_a_release_from_its_required_proposed_closure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, candidate = Path(tmp) / "registry", Path(tmp) / "candidate"
            build = {"patches": []}
            source = {"blake3": "fixture", "strip_components": 1}
            payload = {"build": build, "source": source, "features": {}}
            for name, version, deps in (
                ("app", "1.0.0", [{"name": "library", "req": ">=2, <3"}]),
                ("library", "2.0.0+dorn.1", [{"name": "runtime", "req": "*"}]),
                ("runtime", "1.0.0", []),
            ):
                sync.write(candidate / f"packages/{name}/index.json", {
                    "name": name, "versions": [dict(payload, version=version, dependencies=deps)],
                })
            sync.write(root / "git-index/v1/packages/library.json", {
                "name": "library", "versions": [dict(payload, version="1.0.0", dependencies=[])],
            })
            limited = sync.plan(root, candidate, "dorn", "incremental", 0, 2)
            self.assertEqual([entry["name"] for entry in limited], ["library", "runtime"])
            complete = sync.plan(root, candidate, "dorn", "incremental", 0, 3)
            self.assertEqual([entry["name"] for entry in complete], ["app", "library", "runtime"])
            sync.write(root / sync.RECORD, {key: "fail" for key in limited[0]["keys"].values()})
            unblocked = sync.plan(root, candidate, "dorn", "incremental", 0, 3)
            self.assertEqual([entry["name"] for entry in unblocked], ["runtime"])

    def test_plan_chooses_one_viable_alternative_and_requires_its_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, candidate = Path(tmp) / "registry", Path(tmp) / "candidate"
            base = {"build": {"patches": []}, "source": {"blake3": "fixture", "strip_components": 1},
                    "features": {}, "dependencies": []}
            app = dict(base, version="1.0.0", dependencies=[{"name": "openblas", "req": "*"}])
            older = dict(base, version="0.3.9")
            viable = dict(base, version="0.3.10")
            blocked = dict(base, version="0.3.11", dependencies=[{"name": "missing", "req": "*"}])
            for name, versions in (("bandicoot", [app]), ("openblas", [older, viable, blocked])):
                sync.write(candidate / f"packages/{name}/index.json", {"name": name, "versions": versions})
            entries = sync.plan(root, candidate, "rev", "full", 0, 2)
            self.assertEqual({(e["name"], e["version"]) for e in entries},
                             {("bandicoot", "1.0.0"), ("openblas", "0.3.10")})

            entries = sync.plan(root, candidate, "rev", "full", 0, 3)
            results = {p: {entry["keys"][p]: "pass" for entry in entries} for p in sync.PLATFORMS}
            chosen = next(entry for entry in entries if entry["version"] == "0.3.10")
            results["windows"][chosen["keys"]["windows"]] = "fail"
            accepted, failures = sync.finalize(root, candidate, entries, results, "full", Path(tmp) / "record")
            self.assertEqual(accepted, [("openblas", "0.3.9")])
            self.assertIn("bandicoot@1.0.0: pending proposed dependency openblas@0.3.10", failures)

            sync.write(root / "git-index/v1/packages/openblas.json", {"name": "openblas", "versions": [older]})
            entries = sync.plan(root, candidate, "rev", "full", 0, 1)
            self.assertEqual([(e["name"], e["version"]) for e in entries], [("bandicoot", "1.0.0")])

    def test_plan_selects_a_dependency_with_the_requested_feature(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, candidate = Path(tmp) / "registry", Path(tmp) / "candidate"
            base = {"build": {"patches": []}, "source": {"blake3": "fixture", "strip_components": 1},
                    "features": {}, "dependencies": []}
            app = dict(base, version="1.0.0", dependencies=[{"name": "lib", "req": "*", "features": ["tls"]}])
            published = dict(base, version="1.0.0")
            compatible = dict(base, version="2.0.0", features={"tls": []})
            newer = dict(base, version="3.0.0")
            sync.write(root / "git-index/v1/packages/lib.json", {"name": "lib", "versions": [published]})
            for name, versions in (("app", [app]), ("lib", [published, newer, compatible])):
                sync.write(candidate / f"packages/{name}/index.json", {"name": name, "versions": versions})
            entries = sync.plan(root, candidate, "rev", "full", 0, 2)
            self.assertEqual([(e["name"], e["version"]) for e in entries], [("app", "1.0.0"), ("lib", "2.0.0")])

    def test_plan_ignores_quarantined_dependencies_of_inactive_features(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, candidate = Path(tmp) / "registry", Path(tmp) / "candidate"
            base = {"build": {"patches": []}, "source": {"blake3": "fixture", "strip_components": 1},
                    "features": {}, "dependencies": []}
            app = dict(base, version="1.0.0", features={"extras": ["dep:lib"]},
                       dependencies=[{"name": "lib", "req": "*", "optional": True, "features": ["tls"]}])
            compatible = dict(base, version="1.0.0", features={"tls": []})
            newer = dict(base, version="2.0.0")
            app_path = candidate / "packages/app/index.json"
            sync.write(app_path, {"name": "app", "versions": [app]})
            sync.write(candidate / "packages/lib/index.json", {"name": "lib", "versions": [compatible, newer]})
            sync.write(root / sync.RECORD, {sync.key(compatible, "rev", "windows"): "fail"})
            entries = sync.plan(root, candidate, "rev", "full", 0, 2)
            self.assertEqual([(e["name"], e["version"]) for e in entries], [("app", "1.0.0"), ("lib", "2.0.0")])
            app["features"]["default"] = ["extras"]
            sync.write(app_path, {"name": "app", "versions": [app]})
            entries = sync.plan(root, candidate, "rev", "full", 0, 2)
            self.assertEqual([(e["name"], e["version"]) for e in entries], [("lib", "2.0.0")])

    def test_validation_cache_retries_after_dependency_fallback(self):
        for previous_result in ("pass", "fail"):
            with self.subTest(previous_result=previous_result), tempfile.TemporaryDirectory() as tmp:
                root, candidate = Path(tmp) / "registry", Path(tmp) / "candidate"
                base = {"build": {"patches": []}, "source": {"blake3": "fixture", "strip_components": 1},
                        "features": {}, "dependencies": []}
                app = dict(base, version="1.0.0", dependencies=[{"name": "lib", "req": "*"}])
                older, newer = dict(base, version="1.0.0"), dict(base, version="2.0.0")
                for name, versions in (("app", [app]), ("lib", [older, newer])):
                    sync.write(candidate / f"packages/{name}/index.json", {"name": name, "versions": versions})
                entries = sync.plan(root, candidate, "rev", "full", 0, 2)
                first = next(e for e in entries if e["name"] == "app")
                failed = next(e for e in entries if e["name"] == "lib")
                self.assertEqual(failed["version"], "2.0.0")
                sync.write(root / sync.RECORD, dict.fromkeys(first["keys"].values(), previous_result) |
                           {failed["keys"]["windows"]: "fail"})
                entries = sync.plan(root, candidate, "rev", "full", 0, 2)
                self.assertEqual([(e["name"], e["version"]) for e in entries], [("app", "1.0.0"), ("lib", "1.0.0")])
                fallback = entries[0]
                self.assertNotEqual(fallback["keys"], first["keys"])
                self.assertEqual(fallback["todo"], list(sync.PLATFORMS))
                sync.write(root / "git-index/v1/packages/lib.json", {"name": "lib", "versions": [older]})
                self.assertEqual(sync.plan(root, candidate, "rev", "full", 0, 2), [fallback])

    def test_missing_dependency_settles_checkpoint_and_replays_when_available(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "work"
            candidate = work / "candidate"
            src = ("feed", "https://example.org/feed")
            config = ('[[sources]]\necosystem = "feed"\npath = "feed"\n'
                      'upstream_url = "https://example.org/feed"\nupstream_revision = "old"\n')
            payload = {"version": "1.0.0", "build": {"patches": []}, "features": {},
                       "source": {"blake3": "fixture", "strip_components": 1}}
            sync.write(candidate / "packages/app/index.json", {"name": "app", "versions": [
                dict(payload, dependencies=[{"name": "library", "req": "*"},
                                            {"name": "optional", "req": "*", "optional": True}])]})
            sync.write(candidate / "import/provenance/app.json", {"versions": {
                "1.0.0": {"candidates": [dict(zip(("ecosystem", "upstream_url"), src))]}}})
            (root / "import").mkdir()
            (root / "import/config.toml").write_text(config)
            (work / "next.toml").write_text(config.replace('"old"', '"scanned"'))
            entries = sync.plan(root, candidate, "dorn", "incremental", 0, 20)
            self.assertEqual(entries, [])
            accepted, failures = sync.finalize(root, candidate, entries, {}, "incremental")
            self.assertEqual(failures, ["app@1.0.0: missing_dependency: library"])
            sync.advance_checkpoint(root, work, candidate, accepted, "dorn")
            self.assertIn('upstream_revision = "scanned"', (root / sync.APPLIED_CONFIG).read_text())
            self.assertFalse((root / sync.PENDING_SOURCES).exists())
            self.assertFalse((root / sync.RECORD).exists())
            self.assertEqual(sync.load(root / sync.MISSING_DEPENDENCIES), [
                {"name": "app", "version": "1.0.0", "dependencies": ["library"],
                 "reason": "missing_dependency: library",
                 "sources": [list(src)]}])
            retry = root / "retry"
            retry.mkdir()
            self.assertFalse(sync.discover(root, retry, "incremental", offline=True))
            self.assertNotIn("[[sources]]", (retry / "baseline.toml").read_text())
            sync.write(candidate / "packages/library/index.json", {"name": "library", "versions": [
                dict(payload, dependencies=[])]})
            self.assertEqual([entry["name"] for entry in
                              sync.plan(root, candidate, "dorn", "incremental", 0, 20)], ["app", "library"])
            sync.write(root / "git-index/v1/packages/library.json", {"name": "library", "versions": [
                dict(payload, dependencies=[])]})
            self.assertTrue(sync.discover(root, retry, "incremental", offline=True))
            self.assertEqual([entry["name"] for entry in
                              sync.plan(root, candidate, "dorn", "incremental", 0, 20)], ["app"])

    def test_failed_validation_keeps_first_compiler_error_and_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            candidate = work / "candidate"
            sync.write(candidate / "packages/app/index.json", {"name": "app", "versions": [
                {"version": "1.0.0", "yanked": False, "dependencies": []}]})
            sync.write(candidate / "import/provenance/app.json", {"versions": {"1.0.0": {}}})
            plan = work / "plan.json"
            sync.write(plan, [{"name": "app", "version": "1.0.0", "keys": {"linux": "key"}, "todo": ["linux"]}])

            def run_validation(*args, **kwargs):
                temp = kwargs["cwd"]
                if args[-1] == "lock":
                    (temp / "dorn.lock").write_text('[[package]]\nname="app"\nversion="1.0.0"\n')
                    return
                debug = temp / "cache/build/unit/build/dorn-build.log"
                debug.parent.mkdir(parents=True)
                debug.write_text("foo.cpp:42: error: invalid conversion\n" + "warning: noisy\n" * 60)
                kwargs["stdout"].write(b"ninja: build stopped: subcommand failed.\n")
                raise subprocess.CalledProcessError(1, args)

            with patch.object(sync, "run"), patch.object(sync, "commit_validation_snapshot"), \
                 patch.object(sync, "run_validation", side_effect=run_validation):
                output = work / "result.json"
                sync.validate(work, candidate, plan, "dorn", "index", "linux", output)
            log = (work / "logs/0.log").read_text()
            self.assertIn("foo.cpp:42: error: invalid conversion", log)
            self.assertIn("ninja: build stopped: subcommand failed.", log)
            self.assertEqual(sync.load(output), {"key": "fail"})

    def test_full_discovery_keeps_comparable_and_unavailable_baselines(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "work"
            work.mkdir()
            path = root / "import/config.toml"
            path.parent.mkdir()
            path.write_text('[[sources]]\necosystem = "vcpkg"\npath = "ports"\n'
                            'upstream_url = "https://example.org/ports"\nupstream_revision = "old"\n'
                            '[[sources]]\necosystem = "debian"\npath = "debian"\n'
                            'upstream_url = "https://example.org/Sources.xz"\nupstream_revision = "old-index"\n')
            with patch.object(sync, "run") as git, patch.object(sync, "checkout") as checkout, \
                 patch.object(sync.import_snapshots, "debian_sources", return_value=("new-index", b"index")), \
                 patch.object(sync.import_snapshots, "materialize_debian"):
                git.return_value.stdout = "new\tHEAD\n"
                checkout.side_effect = lambda url, revision, target: target.mkdir()
                self.assertTrue(sync.discover(root, work, "full", offline=False))
                self.assertEqual([call.args[1] for call in checkout.call_args_list], ["new", "old"])
            baseline = tomllib.loads((work / "baseline.toml").read_text())["sources"]
            self.assertEqual([(s["upstream_revision"], s["path"]) for s in baseline],
                             [("old", "baseline/0"), ("old-index", "")])

    def test_override_only_incremental_discovery_materializes_cached_unchanged_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "import/config.toml"
            path.parent.mkdir()
            rev = "a" * 64
            config = ('[hunter_licenses]\ntiny = "{license}"\n'
                      '[[sources]]\necosystem = "hunter"\npath = "hunter"\n'
                      'upstream_url = "https://example.org/hunter"\nupstream_revision = "same"\n'
                      '[[sources]]\necosystem = "debian"\npath = "debian"\n'
                      'upstream_url = "https://example.org/Sources.xz"\nupstream_revision = "{rev}"\n')
            before = config.format(license="BSD-3-Clause", rev=rev)
            path.write_text(before)
            (root / sync.APPLIED_CONFIG).write_text(before)
            warm, work, idle = (root / name for name in ("warm", "work", "idle"))
            for directory in (warm, work, idle):
                directory.mkdir()
            with patch.object(sync, "run") as git, patch.object(sync, "checkout") as checkout, \
                 patch.object(sync.import_snapshots, "debian_sources", return_value=(rev, b"")):
                git.return_value.stdout = "same\tHEAD\n"

                def populate(url, revision, target):
                    target.mkdir()
                    (target / "recipe").write_text("cached recipe")

                checkout.side_effect = populate
                self.assertFalse(sync.discover(root, warm, "full", offline=False))
                self.assertFalse(sync.discover(root, idle, "incremental", offline=False))
                self.assertFalse((idle / "sources").exists())
                path.write_text(config.format(license="MIT", rev=rev))
                self.assertTrue(sync.discover(root, work, "incremental", offline=False))
                checkout.assert_called_once()
            baseline = tomllib.loads((work / "baseline.toml").read_text())
            current = tomllib.loads((work / "current.toml").read_text())
            self.assertEqual(baseline["hunter_licenses"], {"tiny": "BSD-3-Clause"})
            self.assertEqual(current["hunter_licenses"], {"tiny": "MIT"})
            self.assertEqual(baseline["sources"], current["sources"])
            self.assertEqual((work / "sources/0/recipe").read_text(), "cached recipe")
            self.assertTrue((work / "sources/1/Sources").is_file())

    def test_only_publication_persists_applied_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "import").mkdir()
            applied = root / sync.APPLIED_CONFIG
            applied.write_text("# old\n")
            work = root / "work"
            sync.write(work / "plan.json", [])
            (work / "next.toml").write_text("# new\n")
            args = ["import-sync.py", "finalize", "--root", str(root), "--work", str(work),
                    "--mode", "incremental", "--revision", "dorn"]
            with patch.object(sys, "argv", args + ["--dry-run"]):
                sync.main()
            self.assertEqual(applied.read_text(), "# old\n")
            with patch.object(sys, "argv", args):
                sync.main()
            self.assertEqual(applied.read_text(), "# new\n")
            self.assertEqual((root / "import/config.toml").read_text(), "# new\n")

    def test_checkpoint_retries_only_capped_sources_and_weekly_uses_latest_revisions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "work"
            candidate = work / "candidate"
            sources = ("a-ready", "b-failed", "c-capped")
            config = "".join(
                f'[[sources]]\necosystem = "{name}"\npath = "{name}"\n'
                f'upstream_url = "https://example.org/{name}"\nupstream_revision = "old"\n'
                for name in sources
            )
            for name in sources:
                release = {"version": "1.0.0", "build": {"patches": []},
                           "source": {"blake3": name, "strip_components": 0},
                           "features": {}, "dependencies": []}
                sync.write(candidate / f"packages/{name}/index.json", {"name": name, "versions": [release]})
                provenance = {"candidates": [{"ecosystem": name, "upstream_url": f"https://example.org/{name}"}]}
                sync.write(candidate / f"import/provenance/{name}.json",
                           {"name": name, "versions": {"1.0.0": provenance}})
            (root / "import").mkdir()
            (root / "import/config.toml").write_text(config)
            (work / "next.toml").write_text(config.replace('"old"', '"scanned"'))
            entries = sync.plan(root, candidate, "dorn", "incremental", 0, 2)
            self.assertEqual([entry["name"] for entry in entries], list(sources[:2]))
            results = {p: {entry["keys"][p]: "pass" for entry in entries} for p in sync.PLATFORMS}
            results["windows"][entries[1]["keys"]["windows"]] = "fail"
            accepted, failures = sync.finalize(root, candidate, entries, results, "incremental")
            self.assertEqual(len(failures), 1)
            sync.advance_checkpoint(root, work, candidate, accepted, "dorn")
            saved = tomllib.loads((root / sync.APPLIED_CONFIG).read_text())["sources"]
            self.assertEqual([src["upstream_revision"] for src in saved], ["scanned", "scanned", "old"])
            self.assertEqual(sync.load(root / sync.PENDING_SOURCES),
                             [["c-capped", "https://example.org/c-capped", "scanned"]])
            retry = root / "retry"
            retry.mkdir()
            self.assertTrue(sync.discover(root, retry, "incremental", offline=True))
            current = tomllib.loads((retry / "current.toml").read_text())["sources"]
            baseline = tomllib.loads((retry / "baseline.toml").read_text())["sources"]
            self.assertEqual([src["upstream_revision"] for src in current], ["scanned"] * 3)
            self.assertEqual([src["ecosystem"] for src in baseline], ["a-ready", "b-failed"])
            weekly = root / "weekly"
            weekly.mkdir()
            with patch.object(sync, "probe_source", return_value=("latest", None)) as probe, \
                 patch.object(sync, "stage_source", return_value=False):
                self.assertTrue(sync.discover(root, weekly, "full", offline=False))
                self.assertEqual([call.args[1] for call in probe.call_args_list], [None] * 3)
            current = tomllib.loads((weekly / "current.toml").read_text())["sources"]
            self.assertEqual([src["upstream_revision"] for src in current], ["latest"] * 3)

    def test_arch_batches_are_paced_and_retry_transient_http_errors(self):
        snapshots = sync.import_snapshots
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            index = root / "index"
            channels = ("core-any", "core-x86_64", "extra-any", "extra-x86_64")
            for channel in channels:
                (index / channel).mkdir(parents=True)
            revision = "a" * 40
            for i in range(13):
                (index / channels[0] / f"fixture{i}").write_text(f"fixture{i} 1.0 1.0 {revision}\n")
            def transient(code, headers):
                return HTTPError("https://example.org", code, "fixture", headers, None)
            with patch.object(snapshots.time, "sleep") as sleep, \
                 patch.object(snapshots, "download", side_effect=[
                     transient(429, {"Retry-After": "3"}), transient(503, {}), b"{}"]):
                self.assertEqual(snapshots.arch_download("fixture"), b"{}")
                self.assertEqual([call.args[0] for call in sleep.call_args_list], [3, 2])
            with patch.object(snapshots.time, "sleep") as sleep, \
                 patch.object(snapshots, "arch_blobs", side_effect=lambda pkg: [b"metadata"] * len(pkg)) as blobs:
                snapshots.materialize_arch(index, root / "arch", root / "cache")
                self.assertEqual([len(call.args[0]) for call in blobs.call_args_list], [12, 1])
                sleep.assert_called_once_with(1)

    def test_failed_discovery_source_does_not_block_healthy_checkpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "work"
            work.mkdir()
            path = root / "import/config.toml"
            path.parent.mkdir()
            path.write_text("".join(
                f'[[sources]]\necosystem = "{name}"\npath = "{name}"\n'
                f'upstream_url = "https://example.org/{name}"\nupstream_revision = "old"\n'
                for name in ("arch", "vcpkg")
            ))
            def materialize(source, revision, data, here, *args):
                if source["ecosystem"] == "arch":
                    raise ValueError("GraphQL unavailable")
                here.mkdir(parents=True)
                return False
            with patch.object(sync, "probe_source", return_value=("new", None)), \
                 patch.object(sync, "stage_source", side_effect=materialize):
                self.assertTrue(sync.discover(root, work, "incremental", offline=False))
            current = tomllib.loads((work / "current.toml").read_text())["sources"]
            self.assertFalse(current[0]["enabled"])
            self.assertTrue((work / "sources/1").is_dir())
            self.assertEqual(sync.load(work / sync.DISCOVERY_FAILURES),
                             [["arch", "https://example.org/arch", "GraphQL unavailable"]])
            sync.advance_checkpoint(root, work, work / "candidate", [], "dorn")
            applied = tomllib.loads((root / sync.APPLIED_CONFIG).read_text())["sources"]
            self.assertEqual([src["upstream_revision"] for src in applied], ["old", "new"])

    def test_git_metadata_uses_pinned_commits_and_reuses_cache(self):
        snapshots = sync.import_snapshots
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            index = root / "index"
            revision = "a" * 40
            for channel in ("core-any", "core-x86_64", "extra-any", "extra-x86_64"):
                (index / channel).mkdir(parents=True)
            for channel in ("core-x86_64", "extra-x86_64"):
                (index / channel / "binary-name").write_text(f"source++ 1.0-1 1.0-1 {revision}\n")
            response = b'{"data":{"p0":{"repository":{"blobs":{"nodes":[{"rawBlob":"arch"}]}}}}}'
            with patch.object(snapshots, "download", return_value=response) as download:
                target = root / "arch"
                snapshots.materialize_git("arch", index, target, root / "cache")
                self.assertEqual((target / "source++" / revision / ".SRCINFO").read_bytes(), b"arch")
                self.assertEqual(download.call_count, 1)
                self.assertIn(b"archlinux/packaging/packages/sourceplusplus", download.call_args.args[0].data)
                self.assertIn(revision.encode(), download.call_args.args[0].data)
                snapshots.materialize_git("arch", index, root / "arch-again", root / "cache")
                self.assertEqual(download.call_count, 1)
            (index / ".gitmodules").write_text('[submodule "fixture"]\npath = feedstocks/fixture\n'
                                               'url = https://github.com/conda-forge/renamed-feedstock.git\n')
            with patch.object(snapshots.subprocess, "check_output",
                              return_value=f"160000 commit {revision}\tfixture\n"), \
                 patch.object(snapshots, "download", side_effect=[None, b"conda"]) as download:
                target = root / "conda"
                snapshots.materialize_git("conda-forge", index, target, root / "cache")
                self.assertEqual((target / "fixture/recipe/meta.yaml").read_bytes(), b"conda")
                self.assertIn("renamed-feedstock", download.call_args.args[0])
                self.assertEqual([call.args[0].split(revision)[1] for call in download.call_args_list],
                                 ["/recipe/recipe.yaml", "/recipe/meta.yaml"])

    def test_debian_materializes_only_pinned_metadata_at_exact_version(self):
        snapshots = sync.import_snapshots
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w:xz") as archive:
            for name, contents in (("./debian/watch", b"watch"), ("debian/patches/series", b"ignored")):
                entry = tarfile.TarInfo(name)
                entry.size = len(contents)
                archive.addfile(entry, io.BytesIO(contents))
        tar = data.getvalue()
        pin = hashlib.sha256(tar).hexdigest()
        def sources(pin):
            return (f"Package: fixture\nVersion: 2:1.1-3\nFormat: 3.0 (quilt)\n"
                    f"Directory: pool/main/f/fixture\nChecksums-Sha256:\n"
                    f" {pin} {len(tar)} fixture_1.1-3.debian.tar.xz\n").encode()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = root / "cache"
            cache.mkdir()
            with patch.object(snapshots, "urlopen", side_effect=lambda *a, **k: io.BytesIO(tar)):
                output = root / "output"
                snapshots.materialize_debian(sources(pin), output, cache)
                metadata = output / "metadata/fixture/2_1.1-3/debian"
                self.assertEqual(list(metadata.iterdir()), [metadata / "watch"])
                self.assertEqual((metadata / "watch").read_bytes(), b"watch")
                with self.assertRaisesRegex(ValueError, "does not match Sources SHA-256"):
                    snapshots.materialize_debian(sources("0" * 64), root / "invalid", cache)


if __name__ == "__main__":
    unittest.main()
