import _paths  # noqa: F401
import os
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT)]

try:
    import tkinter as tk
    from tkinter import ttk
    _root = tk.Tk()
    _root.withdraw()
    _root.destroy()
    HAVE_TK = True
except Exception:   # no tkinter or no display
    HAVE_TK = False


@unittest.skipUnless(HAVE_TK, "needs tkinter and a display (xvfb-run python tests/test_tk_ui.py)")
class UiTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.geometry("700x500")

    def tearDown(self):
        self.root.destroy()

    def test_scrollframe_body_follows_width_and_wraps(self):
        from common.ui.tk_ui import ScrollFrame, WrapLabel
        sf = ScrollFrame(self.root)
        sf.pack(fill="both", expand=True)
        lab = WrapLabel(sf.body, text="word " * 600)
        lab.pack(fill="x")
        self.root.update()
        w1 = sf.body.winfo_width()
        self.root.geometry("400x500")
        self.root.update()
        self.assertLess(sf.body.winfo_width(), w1)
        self.assertLessEqual(lab.winfo_reqwidth(), sf.body.winfo_width() + 10)
        self.assertTrue(sf._vbar_shown)            # 600 words at 400 px do not fit the height

    def test_collapsible_toggles(self):
        from common.ui.tk_ui import Collapsible
        c = Collapsible(self.root, "Group", open=False)
        c.pack()
        self.assertFalse(c.is_open)
        c.toggle()
        self.assertTrue(c.is_open)
        self.assertTrue(c.body.winfo_manager())

    def test_wrapbar_flows_into_rows(self):
        from common.ui.tk_ui import WrapBar
        bar = WrapBar(self.root)
        bar.pack(fill="x")
        for i in range(8):
            bar.add(ttk.Button(bar, text="Button number %d" % i))
        self.root.geometry("900x300")
        self.root.update()
        wide = max(w.grid_info()["row"] for w in bar._items)
        self.root.geometry("300x300")
        self.root.update()
        narrow = max(w.grid_info()["row"] for w in bar._items)
        self.assertGreater(narrow, wide)

    def test_gamebox_status_and_both_folder_kinds(self):
        from common.game import settings
        from common.ui.game_box import GameBox
        with tempfile.TemporaryDirectory() as d:
            for n in ("attributes.bin", "fe_attrib.bin", "gameplay.bin"):
                os.makedirs(os.path.join(d, "GLOBAL"), exist_ok=True)
                open(os.path.join(d, "GLOBAL", n), "wb").close()
            old = settings._PATH
            settings._PATH = os.path.join(d, "s", "game.json")
            try:
                hits = []
                box = GameBox(self.root, on_change=lambda: hits.append(1))
                box.pack(fill="x")
                box.folder_var.set(d)
                box._changed()
                self.assertIn("3 of 3", box._status.cget("text"))
                box.folder_var.set(os.path.join(d, "GLOBAL"))
                box._changed()
                self.assertIn("3 of 3", box._status.cget("text"))
                box._label_var.set("Need for Speed ProStreet")
                box._game_picked()
                self.assertEqual(box.game(), "PROSTREET")
                self.assertIn("3 of 4", box._status.cget("text"))
                self.assertEqual(settings.load()["game"], "PROSTREET")
                self.assertEqual(len(hits), 3)
            finally:
                settings._PATH = old


if __name__ == "__main__":
    unittest.main()
