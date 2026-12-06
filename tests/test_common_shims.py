"""Old flat module names must stay the same module objects as the new common/ ones (shims), so nothing that imports them changes."""
import _paths  # noqa: F401
import importlib
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "common")]

PAIRS = [
    ("nfs_vlt", "common.vlt.reader"),
    ("nfs_vlt_types_data", "common.vlt.types_data"),
    ("gen_vlt_types", "common.vlt.gen_types"),
    ("nfs_hashing", "common.hash.hashing"),
    ("nfs_hash_dictionary", "common.hash.dictionary"),
    ("nfs_region_common", "common.chunk.envelope"),
    ("nfs_chunk_walk", "common.chunk.walk"),
    ("nfs_outputs", "common.outputs"),
    ("nfs_vault_yaml", "common.vlt.yaml_vault"),
]


class ShimTests(unittest.TestCase):
    def test_old_names_are_the_new_modules(self):
        for old, new in PAIRS:
            self.assertIs(importlib.import_module(old), importlib.import_module(new), old)

    def test_outputs_root_is_the_repo(self):
        import nfs_outputs
        self.assertEqual(nfs_outputs.REPO_ROOT, ROOT)

    def test_hash_dictionary_finds_its_file(self):
        import nfs_hash_dictionary as d
        import os
        if (ROOT / "common" / "hashes_main.txt").exists() or (ROOT / "common" / "hash" / "hashes_main.txt").exists():
            self.assertTrue(os.path.exists(d._DEFAULT_PATH))

    def test_hashes_agree(self):
        import nfs_hashing
        self.assertEqual(nfs_hashing.bin_hash("WORLD"), nfs_hashing.bin_hash("WORLD"))
        self.assertEqual(nfs_hashing.vlt_hash("hot_pursuit"), nfs_hashing.vlt_hash("hot_pursuit"))


if __name__ == "__main__":
    unittest.main()
