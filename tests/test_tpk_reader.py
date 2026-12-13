import _paths  # noqa: F401
import os
import pathlib
import struct
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT)]

from common.tpk import reader  # noqa: E402


def pixel(rgba, w, x, y):
    o = (y * w + x) * 4
    return tuple(rgba[o:o + 4])


class DecodeTests(unittest.TestCase):
    def test_dxt1_two_colour_block(self):
        # c0 red (F800), c1 blue (001F), indices 0 / 1 / 2 / 3 per column: red, blue, 2/3 red + 1/3 blue, 1/3 red + 2/3 blue
        block = struct.pack("<HHI", 0xF800, 0x001F, 0b11100100_11100100_11100100_11100100)
        w, h, rgba = 4, 4, reader.dxt(block, 4, 4, 34)
        self.assertEqual(pixel(rgba, 4, 0, 0), (255, 0, 0, 255))
        self.assertEqual(pixel(rgba, 4, 1, 0), (0, 0, 255, 255))
        self.assertEqual(pixel(rgba, 4, 2, 0), (170, 0, 85, 255))
        self.assertEqual(pixel(rgba, 4, 3, 3), (85, 0, 170, 255))

    def test_dxt1_transparent_entry(self):
        block = struct.pack("<HHI", 0x001F, 0xF800, 0b11_11_11_11_11_11_11_11_11_11_11_11_11_11_11_11)   # c0 < c1: index 3 is clear
        rgba = reader.dxt(block, 4, 4, 34)
        self.assertEqual(pixel(rgba, 4, 0, 0), (0, 0, 0, 0))

    def test_dxt3_and_dxt5_alpha(self):
        colours = struct.pack("<HHI", 0xFFFF, 0xFFFF, 0)
        d3 = reader.dxt(bytes([0x0F] * 8) + colours, 4, 4, 36)       # low nibble 15, high nibble 0
        self.assertEqual(pixel(d3, 4, 0, 0)[3], 255)
        self.assertEqual(pixel(d3, 4, 1, 0)[3], 0)
        d5 = reader.dxt(bytes([255, 0]) + bytes(6) + colours, 4, 4, 38)   # alpha index 0 everywhere = 255
        self.assertEqual(pixel(d5, 4, 2, 2)[3], 255)

    def test_cropped_size(self):
        rgba = reader.dxt(bytes(8), 2, 2, 34)
        self.assertEqual(len(rgba), 2 * 2 * 4)


@unittest.skipUnless(os.environ.get("NIS_SAMPLES"), "set NIS_SAMPLES to a folder with Scene_*_BundleB.bun files")
class RealPacks(unittest.TestCase):
    def test_every_texture_of_the_nis_packs_decodes(self):
        n = 0
        for f in pathlib.Path(os.environ["NIS_SAMPLES"]).glob("Scene_*_BundleB.bun"):
            for p in reader.find(f.read_bytes()):
                self.assertEqual(p.version, 8)
                self.assertEqual(p.platform, "PC")
                for t in p.textures():
                    img = reader.decode(t)
                    self.assertIsNotNone(img, "%s %s" % (p.name, t.name))
                    self.assertEqual(len(img[2]), img[0] * img[1] * 4)
                    n += 1
        self.assertGreater(n, 0)


if __name__ == "__main__":
    unittest.main()
