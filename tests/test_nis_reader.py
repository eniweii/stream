import _paths  # noqa: F401
import os
import pathlib
import struct
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT)]

from common.hash.hashing import bin_hash  # noqa: E402
from common.nis import reader  # noqa: E402


def chunk(cid, body):
    return struct.pack("<II", cid, len(body)) + body


def synthetic_bundle():
    head = struct.pack("<I", 0x1234) + b"TESTSCENE".ljust(24, b"\0") + struct.pack("<IIII", 2, 1, 3, 500) + b"\0" * 16 + b"a note".ljust(120, b"\0")
    ent = struct.pack("<IIII", 1, 0xAA, 0, 0) + struct.pack("<16f", *([0.0] * 12 + [1.5, 2.5, 3.5, 1.0])) + b"\0" * 16
    ent = ent.ljust(0x6C, b"\0") + struct.pack("<II", bin_hash("Walk_s"), 0x777) + struct.pack("<ff", 1.0, 0.0)
    ent = ent.ljust(144, b"\0")
    scene = chunk(0x37030, head) + chunk(0x37040, ent)
    return chunk(0xB3300000, b"\0" * 8) + chunk(0x80037020, scene)


class NisTests(unittest.TestCase):
    def test_synthetic_head_and_entity(self):
        sc = reader.read(synthetic_bundle())
        self.assertEqual(sc.head["name"], "TESTSCENE")
        self.assertEqual((sc.head["kind"], sc.head["cars"], sc.head["total"]), (2, 3, 500))
        self.assertEqual(sc.head["text"], "a note")
        e = sc.entities[0]
        self.assertEqual(e["anim"], bin_hash("Walk_s"))
        self.assertEqual(e["skeleton"], 0x777)
        self.assertEqual(e["matrix"][12:15], [1.5, 2.5, 3.5])
        self.assertIn("TESTSCENE", reader.summary(sc))

    def test_truncated_chunk_stops_the_walk(self):
        data = synthetic_bundle()
        self.assertEqual(len(list(reader.chunks(data[:-5]))), 1)

    def test_no_head_is_reported(self):
        self.assertIn("no scene head", reader.summary(reader.read(chunk(0xB3300000, b"\0" * 8))))

    @unittest.skipUnless(os.environ.get("NIS_SAMPLES"), "set NIS_SAMPLES to a folder with Scene_*_BundleB.bun files")
    def test_real_scenes(self):
        found = 0
        for f in pathlib.Path(os.environ["NIS_SAMPLES"]).glob("Scene_*_BundleB.bun"):
            sc = reader.read(f.read_bytes())
            self.assertFalse(sc.errors, f.name)
            self.assertIsNotNone(sc.head, f.name)
            names = sc.names()
            for e in sc.entities:             # the hash of every entity's animation is a name of the bank
                self.assertIn(e["anim"], names, f.name)
            found += 1
        self.assertGreater(found, 0)


if __name__ == "__main__":
    unittest.main()
