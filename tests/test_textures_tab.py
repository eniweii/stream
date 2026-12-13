import _paths  # noqa: F401
import os
import pathlib
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests"), str(ROOT / "stream" / "modules" / "launcher"), str(ROOT / "stream" / "modules" / "textures")]

try:
    import tkinter as tk
    _r = tk.Tk()
    _r.destroy()
    HAVE_TK = True
except Exception:
    HAVE_TK = False

import test_pack_unpack as tp  # noqa: E402
import textures_tab  # noqa: E402


def make_game(d):
    for n in ("attributes.bin", "fe_attrib.bin", "gameplay.bin"):
        os.makedirs(os.path.join(d, "GLOBAL"), exist_ok=True)
        open(os.path.join(d, "GLOBAL", n), "wb").close()
    pack, _ = tp.compressed_pack([0xF800, 0x001F], [0x11111111, 0x22222222])
    os.makedirs(os.path.join(d, "CARS", "ABC"))
    with open(os.path.join(d, "CARS", "ABC", "TEXTURES.BIN"), "wb") as f:
        f.write(pack)
    with open(os.path.join(d, "GLOBAL", "other.bun"), "wb") as f:
        f.write(b"x" * 20)
    return pack


class CandidateTests(unittest.TestCase):
    def test_finds_textures_bin_and_main_folder_files(self):
        from common.game.folder import GameFolder
        with tempfile.TemporaryDirectory() as d:
            make_game(d)
            got = textures_tab.candidates(GameFolder(d, "CARBON"))
            self.assertIn("CARS/ABC/TEXTURES.BIN", got)
            self.assertIn("GLOBAL/other.bun", got)
            self.assertNotIn("GLOBAL/attributes.bin", [g for g in got if g.endswith("x")])

    def test_load_packs_unpacks_a_packed_file(self):
        pack, _ = tp.compressed_pack([0xF800], [0x33333333])
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "t.bin")
            blob = tp.comp_encode(pack, __import__("random").Random(1))
            with open(p, "wb") as fh:
                fh.write(blob)
            packs, notes = textures_tab.load_packs(p)
            self.assertEqual(len(packs), 1)
            self.assertIn("unpacked (COMP)", notes)


@unittest.skipUnless(HAVE_TK, "needs tkinter and a display (xvfb-run python tests/test_textures_tab.py)")
class UiTests(unittest.TestCase):
    def setUp(self):
        import stream_app
        from common.game.context import GameContext
        self.tmp = tempfile.TemporaryDirectory()
        make_game(self.tmp.name)
        self.ctx = GameContext(remember=False)
        self.ctx.set(folder=self.tmp.name)
        self.root = tk.Tk()
        self.app = stream_app.StreamApp(self.root, self.ctx, freeze_after=0)
        self.app.host.show("Textures")
        self.tab = self.app.textures
        self.root.update()

    def tearDown(self):
        self.app.shutdown()
        self.root.destroy()
        self.tmp.cleanup()

    def test_candidates_load_select_draw_save_freeze(self):
        self.assertIn("CARS/ABC/TEXTURES.BIN", self.tab.combo.cget("values"))
        self.tab.load_file(os.path.join(self.tmp.name, "CARS", "ABC", "TEXTURES.BIN"), sync=True)
        self.root.update()
        self.assertEqual(len(self.tab.rows), 2)
        iid = sorted(self.tab.rows)[0]
        self.tab.tree.selection_set(iid)
        self.root.update()
        self.assertIsNotNone(self.tab.photo)
        self.assertIn("DXT1", self.tab.detail.cget("text"))
        out = os.path.join(self.tmp.name, "out.png")
        self.assertTrue(self.tab.save_png(out))
        from PIL import Image
        with Image.open(out) as im:
            self.assertEqual(im.size, (4, 4))
        self.tab.filter_var.set("22222222")
        self.root.update()
        self.assertEqual(len(self.tab.rows), 1)
        self.tab.filter_var.set("")
        self.app.host.show("Tools")
        time.sleep(0.01)
        self.assertIn("Textures", self.app.host.freeze_check())
        self.assertEqual(self.tab.rows, {})
        self.app.host.show("Textures")
        end = time.time() + 10
        while time.time() < end and not self.tab.rows:
            self.root.update()
            time.sleep(0.02)
        self.assertEqual(len(self.tab.rows), 2)


if __name__ == "__main__":
    unittest.main()
