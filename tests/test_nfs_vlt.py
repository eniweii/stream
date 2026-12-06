import _paths  # noqa: F401
import os
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "common")]

import gen_vlt_types as gen  # noqa: E402
import nfs_vlt  # noqa: E402
from nfs_hashing import vlt_hash  # noqa: E402


class GeneratorTests(unittest.TestCase):
    def test_enum_values_with_implicit_steps_hex_and_shift(self):
        vals = gen._enum_values("A = 0x0, B, C = 5, D, E = 1 << 3, F = A")
        self.assertEqual(vals[0], "A")
        self.assertEqual(vals[1], "B")
        self.assertEqual(vals[5], "C")
        self.assertEqual(vals[6], "D")
        self.assertEqual(vals[8], "E")

    def test_struct_fields_nested_and_keys(self):
        fields = gen._struct_fields("public float X, Y; public BinKey32 K; public Mode M; public Vector3 V;", "S", {"Mode": {}})
        self.assertEqual(fields, [["X", "float"], ["Y", "float"], ["K", "key"], ["M", "type:S.Mode"], ["V", "vec3"]])

    def test_struct_with_unsupported_field_is_none(self):
        self.assertIsNone(gen._struct_fields("public string Name;", "S", {}))


class ReaderPieces(unittest.TestCase):
    def setUp(self):
        self.db = nfs_vlt.Database("CARBON")

    def test_export_type_hashes(self):
        self.assertEqual(vlt_hash("Attrib::ClassLoadData"), 0x5E970CBC)

    def test_profiles_have_files_and_layout(self):
        for name in ("CARBON", "MOSTWANTED", "PROSTREET", "UNDERCOVER"):
            cfg = nfs_vlt.PROFILES[name]
            self.assertIn("attributes.bin", cfg["files"])
            self.assertIn(cfg["layout"], ("modern", "legacy"))
        self.assertEqual(nfs_vlt.PROFILES["MOSTWANTED"]["layout"], "legacy")
        self.assertEqual(nfs_vlt.PROFILES["MOSTWANTED"]["stringkey"], 64)

    def test_struct_size_follows_csharp_alignment(self):
        spec = {"kind": "struct", "fields": [["a", "ushort"], ["b", "float"]]}
        self.assertEqual(self.db._spec_size(spec), 8)          # 2 + 2 padding + 4
        spec = {"kind": "struct", "fields": [["a", "byte"], ["b", "byte"], ["c", "ushort"], ["d", "ushort"]]}
        self.assertEqual(self.db._spec_size(spec), 6)

    def test_records_shape_matches_the_vault_export(self):
        arr = nfs_vlt.Array([1.5, 2.0])
        arr.capacity = 4
        plain = nfs_vlt._plain(arr)
        self.assertEqual(plain["Capacity"], 4)
        self.assertEqual(plain["Data"], [1.5, 2])               # a whole float is written as an integer in the export
        self.assertEqual(dict(nfs_vlt._plain((1.0, 2.5, 3.0))), {"X": 1, "Y": 2.5, "Z": 3})

    def test_unknown_profile(self):
        with self.assertRaises(KeyError):
            nfs_vlt.Database("NOPE")


@unittest.skipUnless(os.environ.get("NFS_VLT_TEST_DIR"), "set NFS_VLT_TEST_DIR to a folder with the Carbon attribute bins")
class RealCarbonBins(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = nfs_vlt.load_game(os.environ["NFS_VLT_TEST_DIR"], "CARBON")

    def test_no_read_errors(self):
        self.assertEqual(self.db.errors, [])

    def test_counts(self):
        self.assertEqual(len(self.db.vaults), 192)
        self.assertEqual(len(self.db.classes), 80)
        self.assertEqual(len(self.db.rows), 10180)

    def test_race_roots(self):
        roots = [r for f, r in self.db.records("gameplay") if f.startswith("race_bin_") and "EventID" in r["Data"]]
        self.assertEqual(len(roots), 178)


if __name__ == "__main__":
    unittest.main()
