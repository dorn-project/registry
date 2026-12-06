import importlib.util
from pathlib import Path
import tempfile
import unittest


spec = importlib.util.spec_from_file_location("import_sync", Path(__file__).with_name("import-sync.py"))
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)


class ImportSyncTest(unittest.TestCase):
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
            entries = sync.plan(root, candidate, "rev", "incremental", 0, 20)
            self.assertEqual(entries[0]["todo"], ["windows"])
            results["windows"][keys["windows"]] = "pass"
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


if __name__ == "__main__":
    unittest.main()
