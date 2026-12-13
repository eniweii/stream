import _paths  # noqa: F401
import os
import pathlib
import struct
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "stream" / "modules" / "launcher"), str(ROOT / "stream" / "modules" / "world")]

try:
    import tkinter as tk
    _r = tk.Tk()
    _r.destroy()
    HAVE_TK = True
except Exception:
    HAVE_TK = False

import numpy as np  # noqa: E402

from common.gfx import instancing  # noqa: E402
from common.mpk import solids as sr  # noqa: E402
from common.tracks import scenery as scn  # noqa: E402


def chunk(cid, body):
    return struct.pack("<II", cid, len(body)) + body


def synthetic_section(number, infos, instances):
    """A 0x80034100 scenery section: header, infos (0x48 bytes), instances (0x60 bytes, 0x10 aligned)."""
    header = bytes(12) + struct.pack("<i", number)
    info_bytes = b"".join(n.encode().ljust(24, b"\0") + struct.pack("<IIII", *keys) + bytes(0x48 - 40) for n, keys in infos)
    head = chunk(0x34101, header)
    mid = chunk(0x34102, info_bytes)
    start = 8 + len(head) + len(mid) + 8                      # payload start of the instances chunk (the section chunk starts at 0)
    pad = (16 - start % 16) % 16
    recs = b""
    for idx, pos, rot in instances:
        r = bytearray(0x60)
        struct.pack_into("<fff", r, 0x20, *pos)
        struct.pack_into("<fffffffff", r, 0x2C, *rot)
        struct.pack_into("<h", r, 0x54, idx)
        recs += bytes(r)
    return chunk(0x80034100, head + mid + chunk(0x34103, bytes(pad) + recs))


def triangle_solid(name, h):
    s = sr.SolidObject()
    s.name, s.hash = name, h
    vs = []
    for p in ((0, 0, 0), (1, 0, 0), (0, 1, 0)):
        v = sr.Vertex()
        v.position, v.texcoords, v.normal = p, (0.0, 0.0), (0.0, 0.0, 1.0)
        vs.append(v)
    s.vertex_sets = [vs]
    m = sr.SolidMaterial()
    m.num_verts, m.num_indices, m.indices, m.vertex_set_index = 3, 3, [0, 1, 2], 0
    s.materials = [m]
    return s


IDENT = (1, 0, 0, 0, 1, 0, 0, 0, 1)
ROT_Z90 = (0, 1, 0, -1, 0, 0, 0, 0, 1)


class SceneryParseTests(unittest.TestCase):
    def test_sections_infos_and_instances(self):
        data = synthetic_section(7, [("TREE", (0xA1, 0xB1, 0xC1, 0)), ("ROCK", (0xA2, 0, 0, 0))],
                                 [(0, (1.0, 2.0, 3.0), IDENT), (1, (10.0, 0.0, 0.0), ROT_Z90)])
        sc = scn.parse_stream_scenery(data)
        sec = sc.sections[7]
        self.assertEqual([i.name for i in sec.infos], ["TREE", "ROCK"])
        self.assertEqual(sec.infos[0].solid_keys, (0xA1, 0xB1, 0xC1, 0))
        self.assertEqual(len(sec.instances), 2)
        self.assertEqual(sec.instances[0].position, (1.0, 2.0, 3.0))
        self.assertEqual(sec.instances[1].rotation[0], (0.0, 1.0, 0.0))
        self.assertEqual(sec.name_for(sec.instances[1]), "ROCK")


class PlacementTests(unittest.TestCase):
    def test_lod_pick_with_fallback(self):
        import world_tab
        a, b = triangle_solid("T_A", 0xA1), triangle_solid("T_B", 0xB1)
        info = scn.SceneryInfo("TREE", 0xA1, 0, (0xA1, 0xB1, 0xC1, 0), 1.0, 0)
        by_hash = {0xA1: a, 0xB1: b}
        self.assertIs(world_tab.pick_solid(info, 0, by_hash), a)
        self.assertIs(world_tab.pick_solid(info, 1, by_hash), b)
        self.assertIs(world_tab.pick_solid(info, 2, by_hash), b)           # C missing: the nearest, which is B
        self.assertIsNone(world_tab.pick_solid(info, 0, {}))

    def test_vertex_lands_at_v_times_r_plus_position(self):
        s = triangle_solid("T", 1)
        mesh, st = instancing.build_instanced([(s, IDENT, (0, 0, 0)), (s, ROT_Z90, (10, 0, 0))])
        self.assertEqual((st["instances"], st["triangles"]), (2, 2))
        p = mesh.positions
        self.assertTrue(np.allclose(p[1], [1, 0, 0]))
        self.assertTrue(np.allclose(p[4], [10, 1, 0]))          # (1,0,0) * Rz90 = (0,1,0), plus (10,0,0)
        self.assertEqual(mesh.triangles[1].tolist(), [3, 4, 5])

    def test_budget_leaves_instances_out(self):
        s = triangle_solid("T", 1)
        mesh, st = instancing.build_instanced([(s, IDENT, (i, 0, 0)) for i in range(10)], budget=4)
        self.assertEqual((st["instances"], st["left_out"]), (4, 6))
        mesh, st = instancing.build_instanced([(None, IDENT, (0, 0, 0)), (s, IDENT, (0, 0, 0))])
        self.assertEqual((st["missing"], st["instances"]), (1, 1))


@unittest.skipUnless(HAVE_TK, "needs tkinter and a display (xvfb-run python tests/test_world.py)")
class WorldTabTests(unittest.TestCase):
    def setUp(self):
        import stream_app
        from common.game.context import GameContext
        self.root = tk.Tk()
        self.app = stream_app.StreamApp(self.root, GameContext(remember=False), freeze_after=0)
        self.app.host.show("World")
        self.tab = self.app.world
        self.root.update()

    def tearDown(self):
        self.app.shutdown()
        self.root.destroy()

    def test_sections_toggle_and_stats(self):
        from common.gfx import solids_mesh
        data = (synthetic_section(1, [("A", (0xA1, 0, 0, 0))], [(0, (0, 0, 0), IDENT), (0, (5, 0, 0), IDENT)]) +
                synthetic_section(2, [("A", (0xA1, 0, 0, 0))], [(0, (20, 0, 0), ROT_Z90)]))
        tab = self.tab
        token = tab._token = object()
        tab.path = "synthetic"
        tab._finish(token, scn.parse_stream_scenery(data), [triangle_solid("A_A", 0xA1)], [], ["test data"])
        self.root.update()
        self.assertEqual(sorted(tab.tree.get_children()), ["sec1", "sec2"])
        self.assertEqual(tab.visible, {"sec1"})                                   # the first section starts shown
        tab.rebuild(sync=True)
        self.assertEqual(len(tab.view.mesh.triangles), 2)
        tab._toggle(["sec2"])
        tab.rebuild(sync=True)
        self.assertEqual(len(tab.view.mesh.triangles), 3)
        self.assertEqual(tab.tree.set("sec2", "show"), "\u25cf")
        tab.only(["sec2"])
        tab.rebuild(sync=True)
        self.assertEqual(len(tab.view.mesh.triangles), 1)
        tab.hide_all()
        tab.rebuild(sync=True)
        self.assertEqual(len(tab.view.mesh.triangles), 0)
        tab.show_all()
        tab.budget_var.set(2)
        tab.rebuild(sync=True)
        self.assertIn("left out", tab.view.stats.cget("text"))
        self.assertTrue(tab.suspend())
        self.assertEqual(tab.tree.get_children(), ())



@unittest.skipUnless(HAVE_TK and __import__("os").environ.get("NIS_SAMPLES"), "needs tkinter, a display and NIS_SAMPLES")
class TwoViewsShareOneEngine(unittest.TestCase):
    """A NIS left playing in Models must not draw into the World tab (they share one render process)."""
    def test_playing_nis_then_world(self):
        import os
        import stream_app
        from common.game.context import GameContext
        root = tk.Tk()
        app = stream_app.StreamApp(root, GameContext(remember=False), freeze_after=0, renderer="cpu")
        try:
            path = os.path.join(os.environ["NIS_SAMPLES"], "Scene_ArrestM34NG_BundleB.bun")
            models = app.host.open_in("Models", path)
            models.load_file(path, sync=True)
            root.update()
            self.assertTrue(models.view.wait_idle(120))
            models.toggle_play()
            self.assertTrue(models.playing)
            for _ in range(5):
                root.update()
            app.host.show("World")                                   # leaving Models pauses it
            self.assertFalse(models.playing)
            world = app.world
            data = synthetic_section(1, [("A", (0xA1, 0, 0, 0))], [(0, (0, 0, 0), IDENT), (0, (5, 0, 0), IDENT)])
            tok = world._token = object()
            world.path = "synthetic"
            world._finish(tok, scn.parse_stream_scenery(data), [triangle_solid("A_A", 0xA1)], [], [])
            world.rebuild(sync=True)
            self.assertTrue(world.view.wait_idle(120))
            self.assertNotEqual(world.view.owner, models.view.owner)
            wi, mi = np.asarray(world.view.last_image), np.asarray(models.view.last_image)
            self.assertFalse(wi.shape == mi.shape and (wi == mi).all())        # each view got its own picture
            # the world view's picture is its two triangles, not people
            lit = (wi != (48, 48, 52)).any(axis=2).sum()
            self.assertGreater(lit, 50)
            self.assertLess(lit, 0.4 * wi.shape[0] * wi.shape[1])
        finally:
            app.shutdown()
            root.destroy()

if __name__ == "__main__":
    unittest.main()
