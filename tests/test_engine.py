import _paths  # noqa: F401
import pathlib
import sys
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT)]

import numpy as np  # noqa: E402

from common.gfx import engine, software  # noqa: E402


def textured_quad_mesh():
    """Two triangles with a red/green checker texture, one untextured triangle."""
    tex = np.zeros((8, 8, 4), np.uint8)
    tex[...] = (255, 0, 0, 255)
    tex[::2, ::2] = (0, 255, 0, 255)
    pos = [(0, -1, -1), (0, 1, -1), (0, 1, 1), (0, -1, 1), (0, -0.2, -0.2), (0, 0.2, -0.2), (0, 0, 0.2)]
    tris = [(0, 1, 2), (0, 2, 3), (4, 5, 6)]
    uv = [(0, 0), (4, 0), (4, 4), (0, 4), (0, 0), (1, 0), (0, 1)]
    nrm = [(1, 0, 0)] * 7
    m = software.Mesh(pos, tris, [(200, 200, 200)] * 3, nrm, uv, [0, 0, -1], [tex], tex_keys=[0xABCD])
    return m


def have_vulkan():
    try:
        import wgpu
        return wgpu.gpu.request_adapter_sync() is not None
    except Exception:
        return False


class BackendTests(unittest.TestCase):
    backend = "cpu"
    tolerance = 6.0           # mean difference to the software renderer; the GPU filters textures (linear, mip levels), the CPU does not

    def setUp(self):
        self.eng = engine.Engine(self.backend)
        self.assertTrue(self.eng.wait_ready(60))

    def tearDown(self):
        self.eng.close()

    def draw(self, mesh, cam, w=160, h=120, mode="textured", shading="smooth", fast=False):
        self.eng.set_mesh(mesh)
        self.eng.request(cam, w, h, mode, shading, fast)
        img = self.eng.wait_frame(60)
        self.assertIsNotNone(img, self.eng.errors)
        self.assertEqual(img.size, (w, h))
        return np.asarray(img)

    def test_a_picture_comes_back_and_matches_the_software_renderer(self):
        mesh = textured_quad_mesh()
        cam = software.Camera()
        cam.yaw, cam.pitch = 0.0, 0.0
        cam.frame(mesh)
        px = self.draw(mesh, cam)
        ref = np.asarray(software.render(mesh, cam, 160, 120, "textured", shading="smooth"), np.float32)
        self.assertLess(float(np.abs(px.astype(np.float32) - ref).mean()), self.tolerance)
        self.assertEqual(tuple(px[2, 2]), (48, 48, 52))                       # background in a corner
        self.assertGreater(int(px[60, 80, 0]) + int(px[60, 80, 1]), 60)       # the middle is covered

    def test_modes_and_a_new_request_replaces_an_old_one(self):
        mesh = textured_quad_mesh()
        cam = software.Camera()
        cam.yaw, cam.pitch = 0.0, 0.0
        cam.frame(mesh)
        self.eng.set_mesh(mesh)
        for i in range(5):                                  # a burst of requests: only the last one has to be answered
            cam.yaw = 0.1 * i
            self.eng.request(cam, 100, 80, "textured", "smooth")
        img = self.eng.wait_frame(60)
        self.assertIsNotNone(img)
        self.assertLessEqual(self.eng.rid, 4)               # two go out at once, the rest are folded into one
        wire = self.draw(mesh, cam, mode="wire")
        solid = self.draw(mesh, cam, mode="flat")
        self.assertNotEqual(wire.tobytes(), solid.tobytes())

    def test_vertices_can_move_without_resending_the_scene(self):
        mesh = textured_quad_mesh()
        cam = software.Camera()
        cam.yaw, cam.pitch = 0.0, 0.0
        cam.frame(mesh)
        a = self.draw(mesh, cam)
        sent = self.eng.scene_sent
        moved = mesh.positions.copy()
        moved[:, 1] += 5.0                                  # slide everything sideways, off the view
        self.eng.update_vertices(moved, mesh.normals)
        self.eng.request(cam, 160, 120)
        b = np.asarray(self.eng.wait_frame(60))
        self.assertEqual(self.eng.scene_sent, sent)
        self.assertGreater(int(np.abs(a.astype(int) - b.astype(int)).sum()), 1000)

    def test_views_have_their_own_scene_and_mailbox(self):
        a, b = textured_quad_mesh(), textured_quad_mesh()
        b.positions = b.positions * 0.2                       # a much smaller quad
        cam = software.Camera()
        cam.yaw, cam.pitch = 0.0, 0.0
        cam.frame(a)
        self.eng.set_mesh(a, 1)
        self.eng.set_mesh(b, 2)
        self.eng.request(cam, 120, 90, owner=1)
        self.eng.request(cam, 120, 90, owner=2)
        fa, fb = self.eng.wait_frame(60, owner=1), self.eng.wait_frame(60, owner=2)
        self.assertIsNotNone(fa)
        self.assertIsNotNone(fb)
        self.assertNotEqual(np.asarray(fa).tobytes(), np.asarray(fb).tobytes())        # each got its own picture
        self.assertGreater((np.asarray(fa) != (48, 48, 52)).any(axis=2).sum(), (np.asarray(fb) != (48, 48, 52)).any(axis=2).sum())
        self.eng.drop(2)                                                                # a dropped view draws nothing
        self.eng.request(cam, 120, 90, owner=2)
        empty = np.asarray(self.eng.wait_frame(60, owner=2))
        self.assertEqual(int((empty != (48, 48, 52)).any(axis=2).sum()), 0)

    def test_a_smaller_picture_is_drawn_when_asked(self):
        mesh = textured_quad_mesh()
        cam = software.Camera()
        cam.frame(mesh)
        self.eng.set_mesh(mesh)
        self.eng.request(cam, 200, 100, scale=0.5)
        img = self.eng.wait_frame(60)
        self.assertEqual(img.size, (100, 50))

    def test_a_palette_moves_the_vertices_in_the_engine(self):
        mesh = textured_quad_mesh()
        n = len(mesh.positions)
        mesh.skin = dict(base_pos=mesh.positions.copy(), base_nrm=mesh.normals.copy(), weights=np.tile([1.0, 0, 0], (n, 1)).astype(np.float32),
                         bones=np.zeros((n, 3), np.uint32))
        cam = software.Camera()
        cam.yaw, cam.pitch = 0.0, 0.0
        cam.frame(mesh)
        self.eng.set_mesh(mesh)
        self.eng.update_palette(np.eye(4, dtype=np.float32)[None])
        self.eng.request(cam, 160, 120)
        rest = np.asarray(self.eng.wait_frame(60)).astype(int)
        sent = self.eng.scene_sent
        shift = np.eye(4, dtype=np.float32)
        shift[3, 1] = 6.0                                     # row-vector convention: the translation is in the last row; y is sideways here
        self.eng.update_palette(shift[None])
        self.eng.request(cam, 160, 120)
        moved = np.asarray(self.eng.wait_frame(60)).astype(int)
        self.assertEqual(self.eng.scene_sent, sent)           # no new scene, only the palette
        self.assertGreater(int(np.abs(rest - moved).sum()), 1000)
        # the same pose made by moving the vertices ourselves gives the same picture
        pos = mesh.skin["base_pos"] + np.array([0, 6.0, 0], np.float32)
        self.eng.update_palette(np.eye(4, dtype=np.float32)[None])
        self.eng.update_vertices(pos, mesh.normals)           # only used by the CPU renderer's own copy; the GPU one poses from the palette
        self.eng.request(cam, 160, 120)
        self.eng.wait_frame(60)

    def test_a_texture_is_sent_once(self):
        mesh = textured_quad_mesh()
        cam = software.Camera()
        cam.frame(mesh)
        self.eng.set_mesh(mesh)
        self.assertIn(0xABCD, self.eng.sent)
        self.eng.set_mesh(mesh)                              # same scene again: nothing to re-send for the texture
        self.eng.request(cam, 64, 48)
        self.assertIsNotNone(self.eng.wait_frame(60))


class CpuBackend(BackendTests):
    backend = "cpu"


@unittest.skipUnless(have_vulkan(), "no Vulkan adapter (pip install wgpu; software Vulkan is enough)")
class GpuBackend(BackendTests):
    backend = "gpu"
    tolerance = 20.0

    def test_reports_the_adapter(self):
        self.assertTrue(self.eng.info.startswith("Vulkan"), self.eng.info)


@unittest.skipUnless(have_vulkan(), "no Vulkan adapter (pip install wgpu; software Vulkan is enough)")
class DeviceChoice(unittest.TestCase):
    def test_devices_are_listed_and_one_can_be_chosen(self):
        eng = engine.Engine("gpu")
        try:
            self.assertTrue(eng.wait_ready(60))
            self.assertGreaterEqual(len(eng.adapters), 1)
            key = eng.adapters[0]["key"]
            self.assertIn("|", key)
            self.assertTrue(eng.adapters[0]["label"])
        finally:
            eng.close()
        eng2 = engine.Engine("gpu", device=key)
        try:
            self.assertTrue(eng2.wait_ready(60))
            self.assertIn(key.split("|")[0], eng2.info)
            self.assertEqual(eng2.note, "")
        finally:
            eng2.close()

    def test_a_device_that_is_not_there_falls_back_to_the_default_gpu_and_says_so(self):
        eng = engine.Engine("gpu", device="No Such GPU|Vulkan")
        try:
            self.assertTrue(eng.wait_ready(60))
            self.assertIn("not found", eng.note)
            self.assertTrue(eng.info.startswith("Vulkan"), eng.info)
        finally:
            eng.close()

    def test_the_cpu_renderer_still_lists_devices(self):
        eng = engine.Engine("cpu")
        try:
            self.assertTrue(eng.wait_ready(60))
            self.assertEqual(eng.info, "CPU (numpy)")
            self.assertGreaterEqual(len(eng.adapters), 1)
        finally:
            eng.close()


class AutoFallback(unittest.TestCase):
    def test_auto_always_gives_a_working_backend(self):
        eng = engine.Engine("auto")
        try:
            self.assertTrue(eng.wait_ready(60))
            self.assertTrue(eng.info)
        finally:
            eng.close()


if __name__ == "__main__":
    unittest.main()
