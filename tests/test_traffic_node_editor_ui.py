"""Exporter tab behaviour of the traffic node editor: settings changes mark the preview out of date instead of rebuilding.
Needs a display (skipped without one)."""
import _paths  # noqa: F401
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
for folder in ("common", "region", "scenery", "solids_materials", "beamng", "viewers"):
    sys.path.insert(0, str(REPO / folder))

try:
    import tkinter as tk
    import traffic_node_editor as editor
    ROOT = tk.Tk()
    ROOT.withdraw()
    ROOT.destroy()
except Exception as exc:  # no tkinter or no display
    editor = None
    SKIP_REASON = str(exc)


@unittest.skipIf(editor is None, "needs tkinter and a display")
class ExporterTabTests(unittest.TestCase):
    def setUp(self):
        self.app = editor.TrafficNodeEditor(None)
        self.app.update()
        self.rebuilds = 0
        self.app.rebuild_preview = self._count_rebuild
        # pretend a preview was built with the current settings
        self.app.preview = {"vertical_offset": float(self.app.vertical_offset_var.get())}
        self.app._built_settings = self.app._settings_signature()

    def tearDown(self):
        self.app.destroy()

    def _count_rebuild(self, fit=False):
        self.rebuilds += 1
        self.app._built_settings = self.app._settings_signature()
        self.app.stale_var.set("")

    def test_a_setting_change_marks_the_preview_stale_without_rebuilding(self):
        self.app.combine_carriageways_var.set(not self.app.combine_carriageways_var.get())
        self.app._on_combine_carriageways_change()
        self.assertEqual(self.rebuilds, 0)
        self.assertTrue(self.app.stale_var.get())
        self.assertTrue(self.app._preview_is_stale())

    def test_changing_a_setting_back_clears_the_mark(self):
        self.app.proof_var.set(True)
        self.app._on_proof_change()
        self.assertTrue(self.app.stale_var.get())
        self.app.proof_var.set(False)
        self.app._on_proof_change()
        self.assertEqual(self.app.stale_var.get(), "")

    def test_an_edited_entry_counts_after_focus_leaves_it(self):
        self.app.node_tolerance_var.set("0.9")
        self.app._export_settings_changed()
        self.assertTrue(self.app._preview_is_stale())

    def test_rebuild_after_every_change_rebuilds_once_when_something_changed(self):
        self.app.auto_rebuild_var.set(True)
        self.app._on_auto_rebuild_change()
        self.assertEqual(self.rebuilds, 0)                       # nothing changed yet
        self.app.junction_roads_var.set(not self.app.junction_roads_var.get())
        self.app._on_junction_roads_change()
        self.assertEqual(self.rebuilds, 1)

    def test_the_settings_scroll_and_the_buttons_stay_in_view(self):
        self.app.geometry("1200x700+0+0")
        self.app.tabs.select(self.app.export_tab)
        self.app.update()
        scroller = self.app.export_scroller
        self.assertGreater(scroller.body.winfo_height(), scroller.canvas.winfo_height())          # more settings than room
        first, last = scroller.scrollbar.get()
        self.assertEqual(first, 0.0)
        scroller._wheel(type("Wheel", (), {"num": 5, "delta": 0})())
        self.app.update()
        self.assertGreater(scroller.scrollbar.get()[0], first)


if __name__ == "__main__":
    unittest.main()
