import _paths  # noqa: F401
import os
import pathlib
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

import numpy as np  # noqa: E402

import world_fixture as fx  # noqa: E402
from common.gfx import engine, software, world_data  # noqa: E402
from common.tracks import streaming  # noqa: E402

try:
    from common.gfx import gpu
    HAVE_GPU = bool(gpu.list_adapters())
except Exception:
    HAVE_GPU = False


class StreamingRules(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.region, self.stream = fx.build(self.tmp.name)
        self.plan = streaming.StreamPlan(self.region)

    def tearDown(self):
        self.tmp.cleanup()

    def test_table_zone_and_wanted(self):
        self.assertEqual(sorted(self.plan.table), [101, 102, 2400, 2500, 2600])
        self.assertEqual(self.plan.zone_at(0, 0), 101)
        self.assertEqual(self.plan.zone_at(40, 0), 102)
        self.assertEqual(self.plan.zone_at(500, 0, 0, 102), 102)            # outside everything: stay
        self.assertEqual(self.plan.wanted(101), [2500, 2400, 2600, 101, 102])
        self.assertEqual(self.plan.wanted(102), [2500, 2400, 2600, 102])

    def test_section_decode(self):
        with open(self.stream, "rb") as f:
            y = world_data.decode(2500, streaming.read_section(f, self.plan.table[2500]))
            s = world_data.decode(102, streaming.read_section(f, self.plan.table[102]))
        self.assertEqual(list(y.textures), [0x7E57])
        self.assertEqual(list(s.meshes), [0xA2])
        trans, groups, missing = world_data.batches(s, {0xA2})
        self.assertEqual(groups, [(0xA2, 0, 1)])                            # the instance hidden from the main view is left out
        self.assertEqual(world_data.batches(s, {0xA2}, show_hidden=True)[1], [(0xA2, 0, 2)])
        self.assertEqual(world_data.batches(s, set())[2], {0xA2})
        self.assertEqual(trans[0, [3, 7, 11]].tolist(), [10.0, 5.0, 0.0])


@unittest.skipUnless(HAVE_GPU, "needs wgpu and a graphics device (software Vulkan / GL will do)")
class StreamedInTheEngine(unittest.TestCase):
    def test_follow_load_draw(self):
        tmp = tempfile.TemporaryDirectory()
        region, stream = fx.build(tmp.name)
        eng = engine.Engine("gpu")
        try:
            eng.wait_ready()
            cam = software.Camera()
            cam.target, cam.dist, cam.pitch, cam.yaw = np.array([0.0, 0.0, 0.0]), 45.0, 0.7, -1.57
            eng.world_open(region, stream, owner=5)

            def follow(x, want):
                eng.world_focus(x, 0, 1, owner=5)
                end = time.time() + 30
                while time.time() < end:
                    eng.poll(5)
                    s = eng.world_states.get(5)
                    if s and s.get("zone") == want and not s["pending"]:
                        return s
                    time.sleep(0.01)
                self.fail("not loaded: %r %r" % (eng.world_states.get(5), eng.errors))
            s = follow(0, 101)
            self.assertEqual(s["loaded"], [101, 102, 2400, 2500, 2600])
            self.assertEqual((s["solids"], s["textures"], s["instances"], s["failed"]), (2, 1, 3, {}))
            eng.request(cam, 320, 200, owner=5)
            img = np.asarray(eng.wait_frame(owner=5))
            sky = (img == (110, 130, 160)).all(axis=2)
            self.assertFalse(eng.errors, eng.errors)
            self.assertLess(sky.mean(), 0.9)
            out = pathlib.Path(tempfile.gettempdir()) / "world_stream_test.png"
            from PIL import Image
            Image.fromarray(img).save(out)
            s = follow(40, 102)
            self.assertEqual(s["wanted"], [2500, 2400, 2600, 102])
            self.assertIn(101, s["loaded"])                                  # kept for the way back
        finally:
            eng.close()
            tmp.cleanup()

    @unittest.skipUnless(os.environ.get("DISPLAY"), "needs a display (xvfb-run)")
    def test_the_world_tab_streams(self):
        sys.path[:0] = [str(ROOT / "stream" / "modules" / "launcher")]
        import tkinter as tk
        import stream_app
        from common.game.context import GameContext
        tmp = tempfile.TemporaryDirectory()
        _region, stream = fx.build(tmp.name)
        root = tk.Tk()
        root.geometry("1200x700")
        app = stream_app.StreamApp(root, GameContext(remember=False), freeze_after=0, renderer="gpu")
        try:
            app.host.show("World")
            tab = app.world

            def until(cond, what):
                end = time.time() + 30
                while time.time() < end:
                    root.update()
                    if cond():
                        return
                    time.sleep(0.01)
                self.fail("%s: %r" % (what, tab.streamer.state))
            tab.stream_var.set(True)
            tab._switch()
            tab.open_path(stream)
            s = tab.streamer
            until(lambda: s.state.get("instances") and not s.state["pending"] and s.view.last_image is not None, "not streaming")
            self.assertEqual(s.state["zone"], 101)
            self.assertIn("no emitter / flare definitions", s.state.get("effect_note", ""))    # the fixture has no attribute bins
            s.jump(40.0, 0.0)
            until(lambda: s.state.get("zone") == 102 and not s.state["pending"], "did not follow the jump")
            self.assertTrue(tab.suspend())
            tab.resume()
            until(lambda: s.state.get("zone") == 102 and not s.state["pending"], "did not come back")
            out = os.environ.get("WINDOW_PNG")
            if out:
                for _ in range(100):
                    root.update()
                    time.sleep(0.01)
                __import__("subprocess").call(["import", "-window", "root", out])
            self.assertFalse(app.host.engine().errors, app.host.engine().errors)
        finally:
            app.shutdown()
            root.destroy()
            tmp.cleanup()

    @unittest.skipUnless(os.environ.get("DX9DEC") and os.environ.get("NFSC_EXE"), "set DX9DEC (folder) and NFSC_EXE to test the game's shaders")
    def test_the_games_shaders(self):
        from common.shaders import build
        tmp = tempfile.TemporaryDirectory()
        region, stream = fx.build(tmp.name)
        index = build.build(os.environ["DX9DEC"], os.environ["NFSC_EXE"], tmp.name + "/shaders")
        for effect in (0, 1, 3, 15, 25):
            self.assertIn(str(effect), index["effects"], index["failed"])
        tex, nrm = 0x7E57, 0x7E58
        data = world_data.Section(1)
        for h, (effect, x) in enumerate(((0, -24), (1, -8), (3, 8), (25, 24)), 1):
            corners = [(x - 7, -10, 0), (x + 7, -10, 0), (x + 7, 10, 0), (x - 7, 10, 0)]
            blob = fx.quad_solid(0, "Q%d" % effect, h, tex, corners, 0xFF808080, effect, nrm if effect in (1, 3) else 0)
            data.meshes.update(world_data.decode(1, blob).meshes)
            data.solid_hashes.add(h)
        y = world_data.decode(2, fx.texture_pack(tex))
        t = y.textures[tex]
        t["usage"], t["blend"] = 2, 1                               # a road's diffuse alpha is not opacity
        t["levels"] = [(bytes(8 * 16), 16, 16)] if False else t["levels"]
        data.textures, data.texture_hashes = y.textures, set(y.textures)
        data.info_keys = np.array([[h, 0, 0, 0] for h in range(1, 5)], np.uint32)
        data.info_index = np.arange(4, dtype=np.int32)
        data.transforms = np.tile(np.array((1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0), np.float32), (4, 1))
        data.flags = np.zeros(4, np.uint32)
        from common.gfx import world_gpu
        world = world_gpu.WorldGpu(gpu.GpuRenderer())
        world.add(data)
        cam = software.Camera()
        cam.target, cam.dist, cam.pitch, cam.yaw = np.array([0.0, 0.0, 0.0]), 55.0, 0.9, -1.57
        pictures = []
        for folder in (tmp.name + "/shaders", ""):
            world.set_options(dict(shaders=folder, fog=False))
            pictures.append(world.render(cam, 480, 240))
        self.assertEqual(world.shader_notes, [])
        out = os.environ.get("SHADER_PNG")
        if out:
            from PIL import Image
            Image.fromarray(np.concatenate(pictures, axis=0)).save(out)
        for k, x in enumerate((75, 180, 300, 412)):     # every surface is there (roads and glass too: not see-through)
            patch = pictures[0][100:140, x - 10:x + 10]
            self.assertFalse((patch == (110, 130, 160)).all(axis=2).any(), "surface %d" % k)
        tmp.cleanup()

    def test_blend_rule_and_first_person_look(self):
        from common.gfx import world_gpu
        k = world_gpu._kind
        self.assertEqual(k(0, dict(usage=2, blend=0)), "opaque")        # alpha used as a mask: a solid wall
        self.assertEqual(k(0, dict(usage=1, blend=0)), "cutout")
        self.assertEqual((k(0, dict(usage=2, blend=1)), k(0, dict(usage=2, blend=2))), ("blend", "add"))
        sys.path[:0] = [str(ROOT / "stream" / "modules" / "world")]
        try:
            import stream_view
        except ImportError:
            self.skipTest("no tkinter")
        cam = software.Camera()
        before = stream_view.eye_of(cam)
        stream_view.look(cam, 0.7, -0.3)
        np.testing.assert_allclose(stream_view.eye_of(cam), before, atol=1e-9)

    def test_flares_emitters_and_light_packs(self):
        from common.gfx import world_effects, world_gpu
        tmp = tempfile.TemporaryDirectory()
        tex = 0x7E57
        ground = [(-20, -20, 0), (20, -20, 0), (20, 20, 0), (-20, 20, 0)]
        blob = fx.quad_solid(0, "LAMP", 7, tex, ground, flares=[((-8.0, 0.0, 6.0), 6)])
        blob += fx.scenery(len(blob), 101, [7], [(0, (0.0, 0.0, 0.0), 0)])
        blob += fx.trigger_chunk(len(blob), 1, [(8.0, 0.0, 0.0)])
        blob += fx.light_pack(len(blob), [((0.0, 8.0, 3.0), (64, 64, 255), 1.0, 5.0)])
        data = world_data.decode(101, blob)
        data.info_keys[:, 2] = 7                                        # the fixture names only LOD a
        self.assertEqual((len(data.markers[7]), len(data.triggers), len(data.lights)), (1, 1, 1))
        self.assertEqual(data.markers[7][0][1], 13)                     # lamppost
        a = world_effects.simulate(world_effects._fields(fx.FakeVault().find("emitterdata", "smoke")), np.zeros((2, 3)),
                                   np.tile(np.eye(3), (2, 1, 1)), 5.0)
        self.assertEqual(len(a[0]), len(a[1]))
        self.assertTrue(60 <= len(a[0]) <= 80, len(a[0]))                # 20 a second, 2 s life, two placements
        self.assertGreater(a[0][:, 2].mean(), 1.0)                      # rising
        world = world_gpu.WorldGpu(gpu.GpuRenderer())
        world.add(world_data.decode(2500, fx.texture_pack(tex)))
        world.add(data)
        world.sprites.defs = world_effects.Definitions(fx.FakeVault())
        cam = software.Camera()
        cam.target, cam.dist, cam.pitch, cam.yaw = np.array([0.0, 0.0, 2.0]), 35.0, 0.35, -1.57
        world.set_options(dict(flares=False, emitters=False, lights=False, fog=False))
        plain = world.render(cam, 480, 270)
        world.set_options(dict(flares=True, emitters=True, lights=True))
        with_effects = world.render(cam, 480, 270)
        counts = world.sprites.counts
        self.assertEqual((counts["flares"], counts["lights"]), (1, 1))
        self.assertGreater(counts["particles"], 20)
        self.assertGreater((plain != with_effects).any(axis=2).sum(), 300)
        out = os.environ.get("EFFECT_PNG")
        if out:
            from PIL import Image
            Image.fromarray(np.concatenate([plain, with_effects], axis=0)).save(out)
        world.remove(101)
        self.assertEqual(world.markers, {})
        tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
