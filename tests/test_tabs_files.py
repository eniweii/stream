import _paths  # noqa: F401
import os
import pathlib
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "stream" / "modules" / "files"), str(ROOT / "stream" / "modules" / "launcher")]

try:
    import tkinter as tk
    _r = tk.Tk()
    _r.destroy()
    HAVE_TK = True
except Exception:
    HAVE_TK = False

import files_tab  # noqa: E402


def make_game(d):
    def w(rel, n):
        p = os.path.join(d, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(b"x" * n)
    for n in ("attributes.bin", "fe_attrib.bin", "gameplay.bin"):
        w("GLOBAL/" + n, 100)
    w("TRACKS/L5RA.BUN", 5000)
    w("TRACKS/STREAML5RA.BUN", 20000)
    w("TRACKS/sub/deep.txt", 10)
    w("CARS/a.bin", 2048)
    w("SPEED2.EXE", 4096)
    w("filelist.txt", 13)
    return d


class ScanTests(unittest.TestCase):
    def test_counts_sizes_and_order(self):
        with tempfile.TemporaryDirectory() as d:
            make_game(d)
            root, index = files_tab.scan(d)
            self.assertEqual(root.files, 3 + 2 + 1 + 1 + 1 + 1)
            self.assertEqual(root.folders, 4)               # GLOBAL TRACKS sub CARS
            self.assertEqual([k.name for k in root.children][:3], ["CARS", "GLOBAL", "TRACKS"])   # folders first, no case
            self.assertEqual(index[os.path.join(d, "TRACKS")].bytes, 25010)
            self.assertEqual(index[os.path.join(d, "TRACKS")].files, 3)

    def test_formats(self):
        self.assertEqual(files_tab.fmt_size(13), "13 B")
        self.assertEqual(files_tab.fmt_size(532.9 * 1024), "532.9 KB")
        self.assertEqual(files_tab.kind_of("a.exe"), "Program")
        self.assertEqual(files_tab.kind_of("00000000.016"), "016 file")
        self.assertEqual(files_tab.kind_of("README"), "File")


@unittest.skipUnless(HAVE_TK, "needs tkinter and a display (xvfb-run python tests/test_tabs_files.py)")
class UiTests(unittest.TestCase):
    def setUp(self):
        import stream_app
        from common.game.context import GameContext
        self.tmp = tempfile.TemporaryDirectory()
        make_game(os.path.join(self.tmp.name, "Game"))
        self.ctx = GameContext(remember=False)
        self.ctx.set(folder=os.path.join(self.tmp.name, "Game"))
        self.root = tk.Tk()
        self.app = stream_app.StreamApp(self.root, self.ctx, freeze_after=0)
        self.files = self.app.files
        self.root.update()
        self.files.scan_now()
        self.root.update()

    def tearDown(self):
        self.app.shutdown()
        self.root.destroy()
        self.tmp.cleanup()

    def test_tree_table_and_header(self):
        self.assertIn("files in", self.files.foot.cget("text"))
        names = [self.files.table.set(i, "name") for i in self.files.table.get_children()]
        self.assertEqual(names[:3], ["CARS", "GLOBAL", "TRACKS"])
        self.assertEqual(self.files.chip_folders.cget("text"), "3 folders")
        self.assertEqual(self.files.chip_files.cget("text"), "2 files")

    def test_open_folder_find_and_escape(self):
        tracks = os.path.join(self.ctx.folder, "TRACKS")
        self.files._select_in_tree(self.files.index[tracks])
        self.root.update()
        self.assertEqual(self.files.h_name.cget("text"), "TRACKS")
        self.assertEqual(self.files.chip_files.cget("text"), "2 files")
        self.files.focus_search()
        self.files.find_var.set("deep")
        self.root.update()
        self.assertEqual(len(self.files.tree.get_children()), 1)
        self.assertTrue(self.files.on_escape())          # clears the search first
        self.assertEqual(self.files._query(), "")
        self.assertEqual(self.files.find_var.get(), files_tab.HINT)

    def test_sort_by_size(self):
        self.files._sort_by("size")
        self.files._sort_by("size")
        files = [i for i in self.files.table.get_children() if not os.path.isdir(i)]
        self.assertEqual(os.path.basename(files[0]), "SPEED2.EXE")

    def test_freeze_drops_the_index_and_resume_restores_the_folder(self):
        tracks = os.path.join(self.ctx.folder, "TRACKS")
        self.files._select_in_tree(self.files.index[tracks])
        self.root.update()
        self.app.host.show("Tools")
        time.sleep(0.01)
        self.assertEqual(self.app.host.freeze_check(), ["Files"])
        self.assertEqual(self.files.index, {})
        self.assertEqual(len(self.files.table.get_children()), 0)
        self.app.host.show("Files")
        end = time.time() + 10
        while time.time() < end and not self.files.index:
            self.root.update()
            time.sleep(0.02)
        self.assertEqual(self.files.h_name.cget("text"), "TRACKS")

    def test_running_tool_blocks_freezing(self):
        self.app.host.show("Tools")
        self.app.host.show("Files")

        class Busy:
            def poll(self):
                return None
        self.app.tools.proc = Busy()
        time.sleep(0.01)
        self.assertEqual(self.app.host.freeze_check(), [])
        self.app.tools.proc = None

    def test_tab_bar_scrolls_when_narrow(self):
        from common.ui.tabs import PlaceholderTab
        for i in range(6):
            self.app.host.add(PlaceholderTab(self.app.host, "Extra tab %d" % i, "x"))
        self.root.geometry("640x500")
        self.root.update()
        first, last = self.app.host.visible
        self.assertLess(last, len(self.app.host.tabs) - 1)
        self.app.host.next_btn.invoke()
        self.root.update()
        self.assertEqual(self.app.host.visible[0], first + 1)

    def test_keys_switch_tabs_but_not_while_typing(self):
        self.root.update()
        self.root.event_generate("<Right>")
        self.root.update()
        self.assertEqual(self.app.host.current, 1)
        self.files.focus_search()
        self.app.host.show("Files")
        self.files.find.focus_force()
        self.root.update()
        self.files.find.event_generate("<Right>")
        self.root.update()
        self.assertEqual(self.app.host.current, 0)

    def test_game_dialog_and_chip(self):
        self.assertIn("Game", self.app.chip.cget("text"))
        dlg = self.app.open_game_dialog()
        self.root.update()
        self.assertTrue(dlg.winfo_exists())
        dlg.destroy()


if __name__ == "__main__":
    unittest.main()
