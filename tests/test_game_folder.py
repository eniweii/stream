import _paths  # noqa: F401
import os
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "common"), str(ROOT / "gameplay")]

from common.game import profiles, settings  # noqa: E402
from common.game.folder import GameFolder, PackedError, packer_of  # noqa: E402


def touch(path, data=b""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


class GameFolderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        for n in ("ATTRIBUTES.BIN", "Fe_Attrib.bin", "gameplay.BIN"):
            touch(os.path.join(self.root, "Global", n))
        touch(os.path.join(self.root, "TRACKS", "L5RA.BUN"), b"x")
        touch(os.path.join(self.root, "TRACKS", "STREAML5RA.BUN"), b"JDLZ\x02\x10\0\0" + bytes([10, 0, 0, 0, 30, 0, 0, 0]) + bytes([0, 0, 0, 0]) + b"x" * 5)
        touch(os.path.join(self.root, "TRACKS", "STREAML5RA_PERM.BUN"), b"x")

    def tearDown(self):
        self.tmp.cleanup()

    def test_root_and_global_folder_both_work(self):
        a = GameFolder(self.root, "CARBON")
        b = GameFolder(os.path.join(self.root, "Global"), "CARBON")
        self.assertEqual(a.root, b.root)
        self.assertFalse(a.global_given)
        self.assertTrue(b.global_given)
        self.assertEqual(len(a.attrib_paths()), 3)
        self.assertEqual(a.attrib_paths(), b.attrib_paths())

    def test_case_insensitive_path(self):
        gf = GameFolder(self.root, "CARBON")
        self.assertTrue(gf.has("tracks/l5ra.bun"))
        self.assertTrue(gf.path("TRACKS\\L5RA.BUN").endswith("L5RA.BUN"))
        self.assertIsNone(gf.path("TRACKS/NOPE.BUN"))

    def test_regions_pair_region_with_stream(self):
        gf = GameFolder(self.root, "CARBON")
        self.assertEqual([r[0] for r in gf.regions()], ["L5RA"])

    def test_missing_bin_raises_and_non_strict_lists(self):
        os.remove(GameFolder(self.root, "CARBON").path("Global/gameplay.bin"))
        with self.assertRaises(FileNotFoundError):
            GameFolder(os.path.join(self.root, "Global"), "CARBON").attrib_paths()
        self.assertEqual(len(GameFolder(self.root, "CARBON").attrib_paths(strict=False)), 2)

    def test_packed_files_are_named_not_skipped(self):
        gf = GameFolder(self.root, "CARBON")
        self.assertEqual(gf.read("TRACKS/L5RA.BUN"), b"x")
        raw = gf.read("TRACKS/STREAML5RA.BUN", unpack=False)
        self.assertEqual(len(raw), 25)
        self.assertEqual(packer_of(raw), "JDLZ")
        self.assertEqual(len(gf.read("TRACKS/STREAML5RA.BUN")), 10)     # unpacked: the header says 10 bytes
        touch(os.path.join(self.root, "TRACKS", "BAD.BUN"), b"RFPK\x01\x10\0\0" + bytes(8) + bytes([0, 0, 0, 0]))
        gf.refresh()
        with self.assertRaises(PackedError) as cm:
            gf.read("TRACKS/BAD.BUN")
        self.assertIn("RFPK", str(cm.exception))
        self.assertEqual(packer_of(b"JDLZ\x03"), "")

    def test_report_lists_gaps(self):
        txt = GameFolder(self.root, "PROSTREET").report()
        self.assertIn("MISSING", txt)
        self.assertIn("not tested", txt)

    def test_unknown_game(self):
        with self.assertRaises(KeyError):
            GameFolder(self.root, "NOPE")

    def test_profiles_match_the_old_vlt_table(self):
        import nfs_vlt
        self.assertEqual(nfs_vlt.PROFILES, profiles.vlt_profiles())
        self.assertEqual(nfs_vlt.PROFILES["MOSTWANTED"]["stringkey"], 64)

    def test_race_scan_has_game_files_takes_root_or_global(self):
        import race_scan
        self.assertTrue(race_scan.has_game_files(self.root))
        self.assertTrue(race_scan.has_game_files(os.path.join(self.root, "Global")))
        self.assertFalse(race_scan.has_game_files(os.path.join(self.root, "TRACKS")))

    def test_settings_roundtrip_defaults(self):
        old = settings._PATH
        try:
            settings._PATH = os.path.join(self.root, "s", "game.json")
            self.assertEqual(settings.load(), {"game": "CARBON", "folder": ""})
            settings.save("prostreet", "D:/x")
            self.assertEqual(settings.load(), {"game": "PROSTREET", "folder": "D:/x"})
        finally:
            settings._PATH = old


if __name__ == "__main__":
    unittest.main()
