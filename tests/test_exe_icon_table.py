"""The event icon table of the exe: found by its layout, named with the bins."""
import importlib.util
import pathlib
import struct
import unittest

import _paths  # noqa: F401

spec = importlib.util.spec_from_file_location("exe_icon_table", pathlib.Path(_paths.ROOT) / "stream/modules/races/exe_icon_table.py")
eit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(eit)

HASHES = [0xe1eb3b0f, 0x3ccb52c5, 0x489f6d65, 0x489f6d65, 0xc0087531, 0xb8e326bf, 0x5a4699bf, 0x60bb33ec, 0x8a2709be, 0x6d018122,
          0xbe1ef064, 0x6699d23d, 0xf9f71422, 0, 0x60bb33ec, 0x2ad31b80, 0]


def exe_with_table():
    junk = bytes(range(256)) * 8
    table = b"".join(struct.pack("<III", i + 1, 0, h) for i, h in enumerate(HASHES))
    other = b"".join(struct.pack("<III", i + 1, 0x9e2d38 - i * 16, 0x10 * (i % 3)) for i in range(17))     # a run of counting words that is no icon table
    return junk + other + junk + table + junk


class Group(object):
    def __init__(self, name):
        self.name = name


class FakeDb(object):
    def find(self, cls, key):
        return Group("fxgame_icon_circuit") if (cls == "emittergroup" and key == 0x3ccb52c5) else None


class IconTable(unittest.TestCase):
    def test_finds_the_icon_table_not_the_look_alike(self):
        data = exe_with_table()
        self.assertEqual(len(eit.find_tables(data)), 2)
        rows = eit.scan(data, None, lambda *_: None)
        self.assertEqual(len(rows), 17)
        self.assertEqual(rows[0][:4], [1, 1, "0x00000000", "0xe1eb3b0f"])
        self.assertEqual(rows[2][3], rows[3][3])

    def test_a_group_the_bins_know_gets_its_name(self):
        real = eit.group_info
        eit.group_info = lambda db, key: ("fxgame_icon_circuit", ["a", "b"]) if key == 0x3ccb52c5 else ("", [])
        try:
            rows = eit.scan(exe_with_table(), FakeDb(), lambda *_: None)
        finally:
            eit.group_info = real
        self.assertEqual(rows[1][4:], ["fxgame_icon_circuit", "a b"])
        self.assertEqual(rows[0][4], "")

    def test_exe_without_a_table_raises(self):
        with self.assertRaises(RuntimeError):
            eit.scan(bytes(100000), None, lambda *_: None)


if __name__ == "__main__":
    unittest.main()
