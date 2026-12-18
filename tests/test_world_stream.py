import _paths  # noqa: F401
import json
import os
import struct
import pathlib
import sys
import tempfile
import time
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

import numpy as np  # noqa: E402

import world_fixture as fx  # noqa: E402
from common.gfx import engine, software, world_data  # noqa: E402
from common.tracks import streaming, texture_anim, world_anim  # noqa: E402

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



class PickAndViewModes(unittest.TestCase):
    def test_click_wire_and_solid(self):
        tmp = tempfile.TemporaryDirectory()
        region, stream = fx.build(tmp.name, motion=True)
        eng = engine.Engine("gpu")
        try:
            eng.wait_ready()
            cam = software.Camera()
            cam.target, cam.dist, cam.pitch, cam.yaw = np.array([0.0, 0.0, 0.0]), 45.0, 0.7, -1.57
            eng.world_open(region, stream, owner=9)
            eng.world_focus(0, 0, 1, owner=9)

            def until(cond):
                end = time.time() + 30
                while time.time() < end:
                    eng.poll(9)
                    s = eng.world_states.get(9)
                    if s and cond(s):
                        return s
                    time.sleep(0.01)
                self.fail("not reached: %r %r" % (eng.world_states.get(9), eng.errors))
            until(lambda s: s.get("zone") == 101 and not s["pending"])

            def picture(mode):
                eng.request(cam, 300, 200, mode=mode, owner=9)
                return np.asarray(eng.wait_frame(owner=9)).copy()
            textured, solid, wire = picture("textured"), picture("flat"), picture("wire")
            sky = lambda img: int((img == (110, 130, 160)).all(axis=2).sum())
            self.assertGreater(int((textured != solid).any(axis=2).sum()), 500)
            self.assertGreater(sky(wire), sky(solid) + 500)
            eng.world_pick(cam, 300, 200, 150, 100, owner=9)          # the middle of the picture: the ground
            props = dict(until(lambda s: s.get("picked"))["picked"][1])
            self.assertEqual((props["Section"], props["Instance"], props["Hidden"]), ("101", "0", "no"))
            eng.world_pick(cam, 300, 200, 2, 2, owner=9)              # the sky: nothing
            until(lambda s: s.get("picked") and s["picked"][0] == 2 and s["picked"][1] is None)
            eng.world_pick(cam, 300, 200, 150, 100, owner=9)
            until(lambda s: s["picked"][0] == 3 and s["picked"][1])
            eng.world_pick(cam, 300, 200, 150, 100, owner=9)          # the same object again: unselected
            until(lambda s: s["picked"][0] == 4 and s["picked"][1] is None)
            self.assertFalse(eng.errors, eng.errors)
        finally:
            eng.close()
            tmp.cleanup()


class EnvironmentTextures(unittest.TestCase):
    def test_scan_finds_the_sky_and_the_window_reflection(self):
        from common.gfx import world_env
        with tempfile.TemporaryDirectory() as tmp:
            top = pathlib.Path(tmp) / "GLOBAL"
            top.mkdir()
            (top / "SOMETHING.BIN").write_bytes(fx.texture_pack(0x51, "SKY_TEST"))
            (top / "junk.bin").write_bytes(bytes(100))
            head = bytearray(128)
            head[:4] = b"DDS "
            struct.pack_into("<II", head, 12, 4, 4)
            head[84:88] = b"DXT1"
            struct.pack_into("<I", head, 112, 0x200)
            (top / "WindowReflection.dds").write_bytes(bytes(head) + bytes(8 * 6))
            found = world_env.scan(tmp)
            self.assertEqual(sorted(found), ["SKY_TEST", "WINDOWREFLECTION"])
            self.assertEqual(found["SKY_TEST"][0], 0x51)
            self.assertEqual(len(found["WINDOWREFLECTION"][1]["faces"]), 6)


class GroupGating(unittest.TestCase):
    def test_disable_rendering_hides_only_what_a_group_gates(self):
        from common.gfx import world_data
        s = world_data.Section.__new__(world_data.Section)
        s.flags = np.array([8, 8, 2, 0], np.uint32)
        s.ids = np.array([(7, 0), (7, 1), (7, 2), (7, 3)], np.int32)
        world_data.gate(s, {(7, 1): [], (7, 3): []})
        self.assertEqual(world_data.hidden_bits(s).tolist(), [0, 8, 2, 0])


class LightProperties(unittest.TestCase):
    def test_a_light_under_the_pointer_is_picked_and_described(self):
        from common.gfx import world_pick
        from common.tracks import effects
        light = effects.lights(fx.light_pack(0, [((0.0, 0.0, 0.0), (255, 0, 0), 2.0, 9.0)]))[0]
        gpu = types.SimpleNamespace(options=dict(lights=True),
                                    sections={5: types.SimpleNamespace(data=types.SimpleNamespace(lights=[light]))})
        origin, ahead = np.array([0.0, -10.0, 0.0]), np.array([0.0, 1.0, 0.0])
        self.assertEqual(world_pick._light_under(gpu, origin, ahead, np.inf), ("light", 5, 0))
        self.assertIsNone(world_pick._light_under(gpu, origin, ahead, 3.0))           # behind a wall
        self.assertEqual(dict(world_pick.describe_light(light))["Far end"], "9.00")


class RoadMirror(unittest.TestCase):
    def test_the_mirrored_matrix_keeps_what_is_above_the_road(self):
        from common.gfx import gpu, world_mirror
        cam = software.Camera()
        cam.target, cam.dist, cam.pitch, cam.yaw = np.array([0.0, 0.0, 3.0]), 20.0, 0.4, 0.3
        m = gpu.view_proj(cam, 400, 300, near=0.3, far=30000.0)
        mm = world_mirror.mirrored(m, 1.0)
        above, below = np.array([2.0, 1.0, 4.0, 1.0]), np.array([2.0, 1.0, 0.5, 1.0])
        self.assertGreater((mm @ above)[2], 0.0)
        self.assertLess((mm @ below)[2], 0.0)
        self.assertLess((mm @ above)[2], (mm @ above)[3])
        reflected = np.array([2.0, 1.0, -2.0, 1.0])                 # the mirror image of `above` in z = 1
        self.assertTrue(np.allclose((mm @ above)[[0, 1, 3]], (m @ reflected)[[0, 1, 3]]))

    def test_a_world_with_roads_draws_its_mirror(self):
        tmp = tempfile.TemporaryDirectory()
        region, stream = fx.build(tmp.name, effect=1)
        eng = engine.Engine("gpu")
        try:
            eng.wait_ready()
            cam = software.Camera()
            cam.target, cam.dist, cam.pitch, cam.yaw = np.array([0.0, 0.0, 0.0]), 45.0, 0.7, -1.57
            eng.world_open(region, stream, owner=9)
            eng.world_focus(0, 0, 1, owner=9)
            end = time.time() + 30
            while time.time() < end:
                eng.poll(9)
                s = eng.world_states.get(9)
                if s and s.get("zone") == 101 and not s["pending"]:
                    break
                time.sleep(0.01)
            for mirror in (True, False):
                eng.world_options(dict(mirror=mirror), owner=9)
                eng.request(cam, 300, 200, mode="textured", owner=9)
                self.assertEqual(np.asarray(eng.wait_frame(owner=9)).shape, (200, 300, 3))
            self.assertFalse(eng.errors, eng.errors)
        finally:
            eng.close()
            tmp.cleanup()


class EnvironmentPictures(unittest.TestCase):
    def test_bc1_decoding_and_the_cube_made_from_a_2_to_1_picture(self):
        from common.gfx import world_env
        block = struct.pack("<HHI", 0xFFFF, 0x0000, 0)                 # white and black, every texel the first colour
        d = dict(format="bc1-rgba-unorm", block=8, w=4, h=4, levels=[(block, 4, 4)])
        self.assertTrue((world_env.decode_rgba(d) == 255).all())
        two_one = dict(format="rgba8unorm", block=0, w=8, h=4, levels=[(bytes([200, 100, 50, 255]) * 32, 8, 4)])
        cube = world_env.cube_from_equirect(two_one, 8)
        self.assertEqual((len(cube["faces"]), cube["w"], cube["h"]), (6, 8, 8))
        self.assertEqual(cube["faces"][0][0][0][:4], bytes([200, 100, 50, 255]))


class MaterialKeys(unittest.TestCase):
    def test_every_cached_material_is_keyed_by_effect_diffuse_normal(self):
        import inspect
        from common.gfx import world_gpu
        src = inspect.getsource(world_gpu.WorldGpu._material)
        self.assertEqual(src.count("key ="), 1)         # a second assignment would store a bind group under another key


class WorldMotion(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.region, self.stream = fx.build(self.tmp.name, motion=True)
        self.plan = streaming.StreamPlan(self.region)

    def tearDown(self):
        self.tmp.cleanup()

    def _section(self, number):
        with open(self.stream, "rb") as f:
            return streaming.read_section(f, self.plan.table[number])

    def test_nodes_clips_and_lookup(self):
        data = self._section(2400)
        s = world_data.decode(2400, data)
        self.assertEqual([hex(n.scenery_guid) for n in s.anim_nodes], ["0xa11", "0xa12"])
        bank = world_anim.WorldAnimBank(s.anim_nodes)
        spin, clip = bank.by_guid[0xA11], bank.by_guid[0xA12]
        self.assertEqual(len(spin.rows()), 120)                                     # 90 degrees per second: 4 s of 30 frames
        self.assertEqual(spin.row_at(0.0)[[3, 7, 11]].tolist(), [10.0, 5.0, 0.0])   # spins in place: the position stays
        quarter = spin.row_at(1.0)                                                  # a quarter turn about Z: row 0 of the matrix is (0, 1, 0)
        self.assertEqual([round(float(v), 3) for v in (quarter[0], quarter[4], quarter[8])], [0.0, 1.0, 0.0])
        self.assertEqual(spin.row_at(4.0).tolist(), spin.row_at(0.0).tolist())      # the clip loops
        self.assertEqual(clip.row_at(1.5 / 30)[3], 15.0)                            # linear between authored frames
        self.assertEqual(clip.row_at(2.0 / 30)[3], 20.0)
        self.assertEqual(clip.row_at(2.5 / 30)[3], 20.0)                            # the last frame is held until the loop restarts

    def test_a_swing_stays_inside_its_angle_and_pauses(self):
        node = world_anim.WorldAnimNode()
        node.rotation_speed, node.initial_angle, node.time_scale = [0, 0, 60], 30, 16
        rows = node.rows()
        self.assertEqual(len(rows), 100)                                            # 4 quarters of pi / 4 s and two holds of 0.1 s
        sines = rows[:, 4]                                                          # sin of the angle about Z
        self.assertAlmostEqual(float(sines.max()), 0.5, delta=0.01)
        self.assertAlmostEqual(float(sines.min()), -0.5, delta=0.01)
        held = int(np.argmax(sines))
        self.assertEqual(sines[held], sines[held + 1])                              # the hold at the end of the swing

    def test_library_motion_is_borrowed(self):
        lib, user = world_anim.WorldAnimNode(), world_anim.WorldAnimNode()
        lib.key, lib.is_library_anim, lib.rotation_speed, lib.initial_angle = 0x77, True, [0, 45, 0], 10
        user.use_library_anim, user.solid_keys = True, (0x77, 0, 0)
        world_anim.WorldAnimBank([lib, user])
        self.assertEqual((user.rotation_speed, user.initial_angle), ([0, 45, 0], 10))

    def test_batches_tell_which_instance_a_row_is(self):
        s = world_data.decode(102, self._section(102), {0xA2})
        trans, groups, _missing, source = world_data.batches(s, {0xA2}, show_hidden=True, with_source=True)
        self.assertEqual(len(source), 2)
        self.assertEqual(s.guids[source].tolist().count(0xA11), 1)
        self.assertEqual(trans[s.guids[source].tolist().index(0xA11), 3], 10.0)


@unittest.skipUnless(HAVE_GPU, "needs wgpu and a graphics device (software Vulkan / GL will do)")
class MotionInTheEngine(unittest.TestCase):
    def test_a_moving_object_moves_without_the_camera(self):
        tmp = tempfile.TemporaryDirectory()
        region, stream = fx.build(tmp.name, motion=True)
        eng = engine.Engine("gpu")
        try:
            eng.wait_ready()
            cam = software.Camera()
            cam.target, cam.dist, cam.pitch, cam.yaw = np.array([10.0, 0.0, 3.0]), 30.0, 0.5, -1.57
            eng.world_open(region, stream, owner=6)
            eng.world_focus(0, 0, 1, owner=6)
            end = time.time() + 30
            while time.time() < end:
                eng.poll(6)
                s = eng.world_states.get(6)
                if s and s.get("zone") == 101 and not s["pending"] and s.get("moving"):
                    break
                time.sleep(0.01)
            else:
                self.fail("not loaded: %r %r" % (eng.world_states.get(6), eng.errors))
            self.assertEqual(s["moving"], 1)

            def picture():
                eng.request(cam, 240, 160, owner=6)
                return np.asarray(eng.wait_frame(owner=6)).copy()
            first = picture()
            time.sleep(0.5)
            second = picture()                                                     # the same camera, half a second later
            self.assertGreater(int((first != second).any(axis=2).sum()), 50)
            eng.world_options(dict(animations=False), owner=6)
            time.sleep(0.1)
            held = picture()
            time.sleep(0.5)
            self.assertTrue((held == picture()).all())                             # switched off: it stands still
            self.assertFalse(eng.errors, eng.errors)
        finally:
            eng.close()
            tmp.cleanup()


class TextureMotion(unittest.TestCase):
    def test_scroll_rules(self):
        t = texture_anim.scroll_of(type("T", (), dict(scroll_type=1, scroll_s=4096, scroll_t=-2048, scroll_step=0, offset_s=0, offset_t=0, scale_s=0, scale_t=0)))
        self.assertEqual(texture_anim.scroll_at(t, 0.5)[:2], (0.5, -0.25))
        self.assertEqual(texture_anim.scroll_at(t, 1.25)[:2], (0.25, -0.625))
        self.assertEqual(texture_anim.scroll_at(t, 3.0)[:2], (0.0, -0.5))          # only the fraction, the sign stays (C's)
        snap = texture_anim.scroll_of(type("T", (), dict(scroll_type=2, scroll_s=2048, scroll_t=0, scroll_step=64, offset_s=0, offset_t=0, scale_s=0, scale_t=0)))
        self.assertEqual(texture_anim.scroll_at(snap, 0.3)[0], 0.5)                # one whole step of 0.25 s: half a texture
        self.assertEqual(texture_anim.scroll_at(snap, 0.6)[0], 0.0)                # two steps: a whole texture
        fixed = texture_anim.scroll_of(type("T", (), dict(scroll_type=3, scroll_s=0, scroll_t=0, scroll_step=0, offset_s=512, offset_t=-256, scale_s=512, scale_t=128)))
        self.assertEqual(texture_anim.scroll_at(fixed, 99.0), (-0.5, 0.25, 2.0, 0.5))
        still = type("T", (), dict(scroll_type=1, scroll_s=0, scroll_t=0, scroll_step=0, offset_s=0, offset_t=0, scale_s=0, scale_t=0))
        self.assertIsNone(texture_anim.scroll_of(still))

    def test_headers_and_frame_packs_are_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            region, stream = fx.build(tmp, texture="swap")
            plan = streaming.StreamPlan(region)
            with open(stream, "rb") as f:
                y = world_data.decode(2500, streaming.read_section(f, plan.table[2500]))
            self.assertEqual(len(y.tex_anims), 1)
            a = y.tex_anims[0]
            self.assertEqual((a.name, a.key, a.fps, a.frames), ("ANIM", 0xA9, 4, [0x7E57, 0x7E58]))
            self.assertEqual((a.shown(0, 0.0), a.shown(0, 0.3), a.shown(1, 0.3), a.shown(0, 0.5)), (0x7E57, 0x7E58, 0x7E57, 0x7E57))
        with tempfile.TemporaryDirectory() as tmp:
            region, stream = fx.build(tmp, texture="scroll")
            plan = streaming.StreamPlan(region)
            with open(stream, "rb") as f:
                y = world_data.decode(2500, streaming.read_section(f, plan.table[2500]))
            self.assertEqual(y.textures[0x7E57]["scroll"]["kind"], 1)
            self.assertAlmostEqual(y.textures[0x7E57]["scroll"]["speed"][0], 1000 / 4096.0)


@unittest.skipUnless(HAVE_GPU, "needs wgpu and a graphics device (software Vulkan / GL will do)")
class TexturesMoveInTheEngine(unittest.TestCase):
    def _pictures(self, texture, effect=0, **options):
        tmp = tempfile.TemporaryDirectory()
        region, stream = fx.build(tmp.name, texture=texture, effect=effect)
        if effect:
            options["shaders"] = self._fake_effect(tmp.name, effect)
        eng = engine.Engine("gpu")
        try:
            eng.wait_ready()
            cam = software.Camera()
            cam.target, cam.dist, cam.pitch, cam.yaw = np.array([10.0, 0.0, 3.0]), 30.0, 0.5, -1.57
            eng.world_open(region, stream, owner=7)
            eng.world_focus(0, 0, 1, owner=7)
            end = time.time() + 30
            while time.time() < end:
                eng.poll(7)
                s = eng.world_states.get(7)
                if s and s.get("zone") == 101 and not s["pending"] and s.get("live"):
                    break
                time.sleep(0.01)
            else:
                self.fail("not loaded: %r %r" % (eng.world_states.get(7), eng.errors))
            if options:
                eng.world_options(options, owner=7)
                time.sleep(0.1)
            seen = []
            for _ in range(8):
                eng.request(cam, 240, 160, owner=7)
                seen.append(np.asarray(eng.wait_frame(owner=7)).tobytes())
                time.sleep(0.12)
            self.assertFalse(eng.errors, eng.errors)
            return len(set(seen))
        finally:
            eng.close()
            tmp.cleanup()

    @staticmethod
    def _fake_effect(folder, number):
        """A game-shaped effect (globals, textures, vertex and pixel constants) whose vertex shader adds cvTextureOffset to the uv."""
        os.makedirs(folder + "/shaders")
        with open(folder + "/shaders/fake.wgsl", "w") as f:
            f.write("""
struct Globals { view_proj : mat4x4<f32>, eye : vec4<f32>, fog_colour : vec4<f32>, params : vec4<f32> };
struct VsC { cvTextureOffset : vec4<f32> };
struct PsC { tint : vec4<f32> };
@group(0) @binding(0) var<uniform> g : Globals;
@group(1) @binding(0) var samp : sampler;
@group(1) @binding(1) var tex : texture_2d<f32>;
@group(2) @binding(0) var<uniform> vc : VsC;
@group(2) @binding(1) var<uniform> pc : PsC;
struct VOut { @builtin(position) pos : vec4<f32>, @location(0) uv : vec2<f32> };
@vertex
fn vs_main(@location(0) p : vec3<f32>, @location(2) uv : vec2<f32>, @location(5) c0 : vec4<f32>, @location(6) c1 : vec4<f32>,
           @location(7) c2 : vec4<f32>) -> VOut {
    let h = vec4<f32>(p, 1.0);
    var o : VOut;
    o.pos = g.view_proj * vec4<f32>(dot(h, c0), dot(h, c1), dot(h, c2), 1.0);
    o.uv = uv + vc.cvTextureOffset.xy;
    return o;
}
@fragment fn fs_opaque(i : VOut) -> @location(0) vec4<f32> { return textureSample(tex, samp, i.uv) * pc.tint; }
@fragment fn fs_cutout(i : VOut) -> @location(0) vec4<f32> { return textureSample(tex, samp, i.uv) * pc.tint; }
@fragment fn fs_blend(i : VOut) -> @location(0) vec4<f32> { return textureSample(tex, samp, i.uv) * pc.tint; }
""")
        index = {"effects": {str(number): dict(name="fake", file="fake.wgsl", samplers={"0": ["DIFFUSEMAP_TEXTURE", "2d"]}, vs_size=1, ps_size=1,
                                               vs={"cvTextureOffset": [0, 1]}, ps={"tint": [0, 1]}, defaults={"tint": [1, 1, 1, 1]})}}
        with open(folder + "/shaders/index.json", "w") as f:
            json.dump(index, f)
        return folder + "/shaders"

    def test_scrolling_through_a_game_effect(self):
        self.assertGreaterEqual(self._pictures("scroll", effect=1), 4)              # cvTextureOffset gets the offset
        self.assertEqual(self._pictures("scroll", effect=1, texture_anim=False), 1)
        self.assertGreaterEqual(self._pictures("swap", effect=1), 2)

    def test_scrolling(self):
        self.assertGreaterEqual(self._pictures("scroll"), 4)
        self.assertEqual(self._pictures("scroll", texture_anim=False), 1)

    def test_frame_swap(self):
        self.assertGreaterEqual(self._pictures("swap"), 2)
        self.assertEqual(self._pictures("swap", texture_anim=False), 1)


if __name__ == "__main__":
    unittest.main()
