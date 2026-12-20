import _paths  # noqa: F401
import os
import pathlib
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "stream" / "modules" / "launcher")]

try:
    import tkinter as tk
    _r = tk.Tk()
    _r.destroy()
    HAVE_TK = True
except Exception:
    HAVE_TK = False

import tool_registry  # noqa: E402


class RegistryTests(unittest.TestCase):
    def test_every_tool_script_exists(self):
        for key, title, desc, tools in tool_registry.COMPONENTS:
            for label, rel, kind, default in tools:
                self.assertTrue((ROOT / "stream" / "modules" / rel).exists(), rel)
                self.assertIn(kind, ("cli", "gui"))

    def test_every_script_of_a_component_is_listed_or_a_library(self):
        listed = set(rel for _k, _t, _d, tools in tool_registry.COMPONENTS for _l, rel, _kd, _df in tools)
        libraries = {"viewers/road_lanes.py", "world/stream_view.py", "world/overlays.py"}
        for p in (ROOT / "stream" / "modules").glob("*/*.py"):
            rel = p.parent.name + "/" + p.name
            if p.parent.name in ("launcher", "apt", "fng", "files") or p.name == "__init__.py" or p.name.endswith("_tab.py"):
                continue
            self.assertTrue(rel in listed or rel in libraries, rel)


@unittest.skipUnless(HAVE_TK, "needs tkinter and a display (xvfb-run python tests/test_launcher.py)")
class AppTests(unittest.TestCase):
    def setUp(self):
        from common.game import settings
        from common.game.context import GameContext
        self._old = settings._PATH
        self._tmp = tempfile.TemporaryDirectory()
        settings._PATH = os.path.join(self._tmp.name, "game.json")
        import stream_app
        self.stream_app = stream_app
        self.ctx = GameContext(remember=False)
        self.root = tk.Tk()
        self.app = stream_app.StreamApp(self.root, self.ctx)
        self.app.host.show("Tools")
        self.tools = self.app.tools

    def tearDown(self):
        from common.game import settings
        self.app.shutdown()
        self.root.destroy()
        settings._PATH = self._old
        self._tmp.cleanup()

    def wait_finished(self, timeout=20):
        end = time.time() + timeout
        while time.time() < end:
            self.root.update()
            if "[finished" in self.tools.log_text():
                return
            time.sleep(0.02)
        self.fail("tool did not finish: " + self.tools.log_text())

    def test_split_args_keeps_windows_paths_and_quotes(self):
        import tools_tab
        sp = tools_tab.split_args
        self.assertEqual(sp(r'"C:\Games\NFS Carbon" --out D:\x'), [r"C:\Games\NFS Carbon", "--out", r"D:\x"])
        self.assertEqual(sp(""), [])

    def test_help_of_a_tool_goes_to_the_log(self):
        self.assertTrue(self.tools.select("race_scan"))
        self.tools.show_help()
        self.wait_finished()
        self.assertIn("usage", self.tools.log_text().lower())
        self.assertIn("exit code 0", self.tools.log_text())

    def test_placeholder_says_it_is_not_linked(self):
        self.assertTrue(self.tools.select("Apt UI viewer (placeholder)"))
        self.tools.run()
        self.assertIn("not linked yet", self.tools.log_text())
        self.assertTrue(self.tools.select("FNG player (placeholder)"))
        self.tools.run()
        self.assertIn("FNG player is not linked yet", self.tools.log_text())

    def test_arguments_get_the_game_folder(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "GLOBAL"))
            self.ctx.set(folder=d)
            filled = self.tools._fill("{folder} {game}")
            self.assertIn(d, filled)
            self.assertIn("CARBON", filled)

    def test_settings_lists_graphics_devices_and_explains_the_renderer(self):
        self.app.host.set_renderer("cpu")
        dlg = self.app.open_settings()
        end = time.time() + 60
        while time.time() < end and "In use" not in dlg.info_label.cget("text"):
            self.root.update()
            time.sleep(0.05)
        self.assertIn("In use: CPU", dlg.info_label.cget("text"))
        values = list(dlg.device_combo.cget("values"))
        self.assertEqual(values[0], "Automatic (the best device)")
        self.assertEqual(str(dlg.device_combo.cget("state")), "disabled")           # the CPU renderer has no device to choose
        self.app.host.set_renderer("auto")
        dlg.fill()
        end = time.time() + 60
        while time.time() < end and str(dlg.device_combo.cget("state")) == "disabled":
            self.root.update()
            time.sleep(0.05)
        self.assertNotEqual(str(dlg.device_combo.cget("state")), "disabled")
        dlg.destroy()

    def test_window_resize_keeps_everything_visible(self):
        self.root.geometry("700x450")
        self.root.update()
        self.assertGreater(self.tools.tree.winfo_width(), 50)
        self.assertGreater(self.tools.log.winfo_height(), 30)


if __name__ == "__main__":
    unittest.main()


class CloseTests(unittest.TestCase):
    def test_closing_survives_a_command_that_is_already_gone(self):
        from common.game import settings
        from common.game.context import GameContext
        old, tmp = settings._PATH, tempfile.TemporaryDirectory()
        settings._PATH = os.path.join(tmp.name, "game.json")
        try:
            import stream_app
            root = tk.Tk()
            app = stream_app.StreamApp(root, GameContext(remember=False))
            button = app.host.strip.winfo_children()[0]
            name = button.register(lambda: None)
            root.tk.deletecommand(name)             # as a newer Tk finds it: registered with the widget, gone from Tcl
            app._close()                            # must not raise
            try:
                root.update()                       # events that were still waiting must not raise either
            except tk.TclError:
                pass                                # the window is gone: that is what closing is
        finally:
            settings._PATH = old
            tmp.cleanup()
