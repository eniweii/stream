import _paths  # noqa: F401
import os
import pathlib
import struct
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests"), str(ROOT / "stream" / "modules" / "launcher"), str(ROOT / "stream" / "modules" / "files"),
                str(ROOT / "stream" / "modules" / "models"), str(ROOT / "stream" / "modules" / "textures")]

try:
    import tkinter as tk
    _r = tk.Tk()
    _r.destroy()
    HAVE_TK = True
except Exception:
    HAVE_TK = False

import numpy as np  # noqa: E402

import actions  # noqa: E402
import test_pack_unpack as tp  # noqa: E402
from common.gfx import software  # noqa: E402


def chunk(cid, body):
    return struct.pack("<II", cid, len(body)) + body


class RenderTests(unittest.TestCase):
    def test_a_triangle_lands_where_it_should(self):
        mesh = software.Mesh([(0, -1, -1), (0, 1, -1), (0, 0, 1)], [(0, 1, 2)], [(255, 0, 0)])
        cam = software.Camera()
        cam.yaw, cam.pitch = 0.0, 0.0                    # looking at the target from +X
        cam.frame(mesh)
        img = software.render(mesh, cam, 200, 200)
        self.assertEqual(img.size, (200, 200))
        r, g, b = img.getpixel((100, 120))               # inside the triangle: red, shaded
        self.assertGreater(r, 60)
        self.assertLess(g, 30)
        self.assertEqual(img.getpixel((5, 5)), (48, 48, 52))      # background

    def test_orbit_and_pitch_limits(self):
        cam = software.Camera()
        cam.orbit(0.5, 10)
        self.assertLess(cam.pitch, np.pi / 2)
        eye, f, right, up = cam.basis()
        self.assertAlmostEqual(float(np.dot(f, right)), 0.0, places=6)
        self.assertAlmostEqual(float(np.dot(up, up)), 1.0, places=6)

    def test_empty_mesh_does_not_fail(self):
        img = software.render(software.Mesh(np.zeros((0, 3)), np.zeros((0, 3), np.int64)), software.Camera(), 50, 50)
        self.assertEqual(img.size, (50, 50))


class ActionTests(unittest.TestCase):
    def test_chunk_walk_nests_containers(self):
        data = chunk(0x80037020, chunk(0x37030, b"x" * 8) + chunk(0x37040, b"y" * 8)) + chunk(0xB3300000, b"\0" * 8)
        rows = actions.chunk_walk(data, 0, len(data))
        self.assertEqual([(d, hex(c)) for d, c, o, s in rows][:4], [(0, "0x80037020"), (1, "0x37030"), (1, "0x37040"), (0, "0xb3300000")])

    def test_sniff_kinds_and_actions(self):
        with tempfile.TemporaryDirectory() as d:
            pack, _ = tp.compressed_pack([0xF800], [0x11111111])
            p = os.path.join(d, "a.bun")
            open(p, "wb").write(pack)
            info = actions.sniff(p)
            self.assertIn("tpk", info["kinds"])
            self.assertEqual(info["packed"], "")
            scene = os.path.join(d, "Scene_X_BundleB.bun")
            open(scene, "wb").write(chunk(0x80037020, chunk(0x37030, b"\0" * 8)))
            self.assertIn("nis", actions.sniff(scene)["kinds"])
            packed = os.path.join(d, "g.lzc")
            open(packed, "wb").write(tp.jdlz_encode(b"hello hello hello", __import__("random").Random(1)))
            self.assertEqual(actions.sniff(packed)["packed"], "JDLZ")
            self.assertTrue(actions.sniff(d)["dir"])


@unittest.skipUnless(HAVE_TK, "needs tkinter and a display (xvfb-run python tests/test_models_actions.py)")
class UiTests(unittest.TestCase):
    def setUp(self):
        import stream_app
        from common.game.context import GameContext
        self.tmp = tempfile.TemporaryDirectory()
        pack, _ = tp.compressed_pack([0xF800], [0x11111111])
        with open(os.path.join(self.tmp.name, "a.bun"), "wb") as f:
            f.write(pack)
        self.ctx = GameContext(remember=False)
        self.ctx.set(folder=self.tmp.name)
        self.root = tk.Tk()
        self.app = stream_app.StreamApp(self.root, self.ctx, freeze_after=0)
        self.app.host.set_renderer("cpu")                  # the render process: the CPU backend starts quickest
        self.root.update()

    def tearDown(self):
        self.app.shutdown()
        self.root.destroy()
        self.tmp.cleanup()

    def labels(self, path):
        widget = self.app.files.tree
        return [a[0] for a in actions.actions_for(self.app.host, path, widget) if a]

    def test_menu_for_a_texture_pack_and_a_folder(self):
        got = self.labels(os.path.join(self.tmp.name, "a.bun"))
        self.assertIn("Open texture packs", got)
        self.assertNotIn("Open models", got)
        self.assertIn("Show chunks...", got)
        self.assertEqual(self.labels(self.tmp.name), ["Copy path", "Show in folder"])

    def test_open_in_switches_tab_and_loads(self):
        path = os.path.join(self.tmp.name, "a.bun")
        tab = self.app.host.open_in("Textures", path)
        self.root.update()
        self.assertIs(self.app.host.tabs[self.app.host.current], tab)
        import time
        end = time.time() + 10
        while time.time() < end and not tab.rows:
            self.root.update()
            time.sleep(0.02)
        self.assertEqual(len(tab.rows), 1)

    def test_chunk_dialog(self):
        dlg = actions.ChunkDialog(self.root, os.path.join(self.tmp.name, "a.bun"))
        self.root.update()
        self.assertGreater(len(dlg.rows), 3)
        self.assertEqual(dlg.tree.item(dlg.tree.get_children()[0], "text"), "0xB3300000")
        dlg.destroy()

    @unittest.skipUnless(os.environ.get("NIS_SAMPLES"), "set NIS_SAMPLES to a folder with Scene_*_BundleB.bun files")
    def test_models_tab_on_a_nis_scene(self):
        path = os.path.join(os.environ["NIS_SAMPLES"], "Scene_ArrestM34NG_BundleB.bun")
        tab = self.app.host.open_in("Models", path, nis=True)
        tab.load_file(path, sync=True)
        self.root.update()
        self.assertEqual(len(tab.solids), 3)
        self.assertGreater(len(tab.mesh.triangles), 5000)
        self.assertTrue(tab.view.wait_idle(120))
        self.assertIsNotNone(tab.view.photo)
        self.assertGreater(tab.sampler.textures and len(tab.sampler.textures), 5)
        out = os.path.join(self.tmp.name, "m.png")
        self.assertTrue(tab.save_png(out))

    @unittest.skipUnless(os.environ.get("NIS_SAMPLES"), "set NIS_SAMPLES to a folder with Scene_*_BundleB.bun files")
    def test_show_hide_solo_and_shading(self):
        path = os.path.join(os.environ["NIS_SAMPLES"], "Scene_ArrestM34NG_BundleB.bun")
        tab = self.app.host.open_in("Models", path)
        tab.load_file(path, sync=True)
        self.root.update()
        self.assertEqual(len(tab.visible), 3)
        all_tris = len(tab.mesh.triangles)
        first = sorted(tab._names)[0]
        tab.only([first])
        self.assertEqual(tab.visible, {first})
        self.assertLess(len(tab.mesh.triangles), all_tris)
        self.assertEqual(tab.tree.set(first, "show"), "\u25cf")
        tab._toggle([first])                                   # hide it
        self.assertIsNone(tab.mesh)
        tab._toggle([first])                                   # and show it again
        self.assertEqual(tab.visible, {first})
        tab.invert()
        self.assertEqual(len(tab.visible), 2)
        tab.show_all()
        self.assertEqual(len(tab.mesh.triangles), all_tris)
        tab.hide_all()
        self.assertEqual(tab.visible, set())
        tab.show_all()
        tab.view.shading.set("flat")
        tab.view.redraw()
        self.assertTrue(tab.view.wait_idle(120))
        self.assertIsNotNone(tab.view.photo)
        view = tab.view.cam.target.copy()
        tab.view._press(type("E", (), {"x": 10, "y": 10})(), "orbit")
        tab.view._motion(type("E", (), {"x": 30, "y": 20})())
        self.assertTrue(tab.view._fast)                        # dragging asks for the quick picture
        self.assertFalse((tab.view.cam.target != view).any())  # orbit does not move the target

    def test_force_lod_with_and_without_fallback(self):
        import models_tab
        from common.mpk import solids as sr

        def solid(name, h):
            o = sr.SolidObject()
            o.name, o.hash = name, h
            return o
        tab = self.app.host.open_in("Models", "x")
        names = ["A4_BODY_A", "A4_BODY_B", "A4_BODY_C", "A4_MIRROR_A", "A4_MIRROR_B", "A4_SPOILER_A", "A4_SPOILER_SHADOW", "A4_ROOF"]
        tab.solids = [solid(n, i + 1) for i, n in enumerate(names)]
        models_tab.assign_lods(tab.solids, {})
        self.assertEqual([s.lod for s in tab.solids][:3], ["A", "B", "C"])
        self.assertEqual(tab.solids[0].base, "A4_BODY")
        tab._fill(select_all=True)
        shown = lambda: sorted(s.name for s in tab._names.values())
        self.assertEqual(shown(), ["A4_BODY_A", "A4_MIRROR_A", "A4_ROOF", "A4_SPOILER_A"])        # Auto: LOD A, no shadows
        tab.lod_var.set("B")
        tab._lod_changed()
        self.assertEqual(shown(), ["A4_BODY_B", "A4_MIRROR_B", "A4_ROOF", "A4_SPOILER_A"])        # nearest if missing: spoiler and roof stay
        tab.fallback.set(False)
        tab._lod_changed()
        self.assertEqual(shown(), ["A4_BODY_B", "A4_MIRROR_B"])
        tab.lod_var.set("All")
        tab._lod_changed()
        self.assertEqual(len(shown()), len(names))
        self.assertEqual(set(tab.tree.set(i, "lod") for i in tab._names), {"A", "B", "C"})

    def test_kits_one_at_a_time(self):
        import models_tab
        from common.mpk import solids as sr

        def solid(name, h):
            o = sr.SolidObject()
            o.name, o.hash = name, h
            return o
        tab = self.app.host.open_in("Models", "x")
        names = ["X_KIT00_BODY_A", "X_KIT00_DOOR_A", "X_KIT01_BODY_A", "X_KITW03_WHEEL_A", "X_STYLE07_HOOD_A", "X_MISC_A"]
        tab.solids = [solid(n, i + 1) for i, n in enumerate(names)]
        models_tab.assign_lods(tab.solids, {})
        self.assertEqual(tab._kits(), ["KIT00", "KIT01", "KITW03", "STYLE07"])
        tab.kit_var.set("KIT01")
        tab._fill(select_all=True)
        self.assertEqual(sorted(s.name for s in tab._names.values()), ["X_KIT01_BODY_A", "X_MISC_A"])      # parts without a kit stay
        tab.kit_var.set("STYLE07")
        tab._fill(select_all=True)
        self.assertEqual(sorted(s.name for s in tab._names.values()), ["X_MISC_A", "X_STYLE07_HOOD_A"])
        tab.kit_var.set("All")
        tab._fill(select_all=True)
        self.assertEqual(len(tab._names), 6)

    @unittest.skipUnless(os.environ.get("CAR_FILES"), "set CAR_FILES to a folder with a car's GEOMETRY.BIN and TEXTURES.BIN")
    def test_a_real_car(self):
        path = os.path.join(os.environ["CAR_FILES"], "GEOMETRY.BIN")
        tab = self.app.host.open_in("Models", path)
        tab.load_file(path, sync=True)
        self.root.update()
        self.assertGreater(len(tab.solids), 500)
        self.assertEqual(tab.kit_var.get(), "KIT00")
        self.assertGreater(len(tab.sampler.textures), 5)
        self.assertGreater(len(tab.mesh.triangles), 3000)
        names = [s.name for s in tab._names.values()]
        self.assertTrue(all(n.endswith("_A") for n in names if "_KIT00_" in n and "DAMAGE" not in n))
        self.assertTrue(tab.view.wait_idle(120))
        out = os.path.join(self.tmp.name, "car.png")
        self.assertTrue(tab.save_png(out))

    def test_scenery_levels_from_info_records(self):
        import models_tab

        def info(name, a, b, c):
            return name.encode().ljust(24, b"\0") + struct.pack("<IIII", a, b, c, 0) + bytes(0x48 - 24 - 16)
        body = info("TREE01", 0x11, 0x12, 0x13) + info("ROCK", 0x21, 0, 0x23)
        data = chunk(0x80034100, chunk(0x34101, bytes(16)) + chunk(0x34102, body))
        levels = models_tab.scenery_levels(data)
        self.assertEqual(levels[0x11], ("A", "TREE01"))
        self.assertEqual(levels[0x12], ("B", "TREE01"))
        self.assertEqual(levels[0x23], ("C", "ROCK"))
        self.assertNotIn(0, levels)

    @unittest.skipUnless(os.environ.get("NIS_SAMPLES"), "set NIS_SAMPLES to a folder with Scene_*_BundleB.bun files")
    def test_nis_people_move_with_the_frame(self):
        path = os.path.join(os.environ["NIS_SAMPLES"], "Scene_ArrestM34NG_BundleB.bun")
        tab = self.app.host.open_in("Models", path)
        tab.load_file(path, sync=True)
        self.root.update()
        self.assertEqual(len(tab.rigs), 3)
        self.assertTrue(tab.nis_bar.winfo_manager())
        self.assertIsNotNone(tab.mesh.skin)
        a = tab.last_palette.copy()
        tab.set_frame(150)
        self.assertEqual(tab.frame_lbl.cget("text"), "frame 150")
        self.assertGreater(float(abs(tab.last_palette - a).max()), 0.05)        # the pose is a palette now: the engine moves the vertices
        tab.toggle_play()
        self.assertTrue(tab.playing)
        self.assertFalse(tab.suspend())                      # a playing tab is not frozen
        self.app.host.show("World")                          # leaving the tab pauses the animation
        self.assertFalse(tab.playing)
        self.assertEqual(tab.play_btn.cget("text"), "Play")

    def test_smooth_and_flat_differ(self):
        from common.gfx import software as sw
        # two triangles sharing an edge, bent: smooth shading blends their normals, flat keeps them apart
        mesh = sw.Mesh([(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0.8)], [(0, 1, 2), (1, 3, 2)], [(200, 200, 200)] * 2,
                       uvs=[(0, 0), (1, 0), (0, 1), (1, 1)], tri_mat=[-1, -1], textures=[])
        cam = sw.Camera()
        cam.yaw, cam.pitch = -0.6, 0.5
        cam.frame(mesh)
        a = np.asarray(sw.render(mesh, cam, 120, 120, "flat", shading="flat"), np.int32)
        b = np.asarray(sw.render(mesh, cam, 120, 120, "flat", shading="smooth"), np.int32)
        self.assertGreater(int(np.abs(a - b).sum()), 1000)


if __name__ == "__main__":
    unittest.main()
