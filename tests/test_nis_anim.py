import _paths  # noqa: F401
import os
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT)]

import numpy as np  # noqa: E402

from common.nis import anim, reader, skin  # noqa: E402


class PoseTests(unittest.TestCase):
    def test_identity_pose_matrix(self):
        p = [1, 1, 1, 1, 0, 0, 0, 1, 2, 3, 4, 1]
        m = anim.from_pose(p, 0)
        self.assertTrue(np.allclose(m, [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [2, 3, 4, 1]]))

    def test_rotation_about_z(self):
        s = np.sqrt(0.5)
        m = anim.from_pose([1, 1, 1, 1, 0, 0, s, s, 0, 0, 0, 1], 0)       # 90 degrees about z
        self.assertTrue(np.allclose(np.array([1, 0, 0, 1]) @ m, [0, 1, 0, 1], atol=1e-6))

    def test_bones_stand_on_their_parents(self):
        sk = dict(count=2, parent=[-1, 0], rest_pose=[1, 1, 1, 1, 0, 0, 0, 1, 1, 0, 0, 1] * 2, inverse=[np.eye(4)] * 2)
        world = anim.bone_matrices(sk, anim.rest_pose(sk), np.eye(4))
        self.assertTrue(np.allclose(world[1][3], [2, 0, 0, 1]))

    def test_frame_of_waits_plays_loops(self):
        f = anim.frame_of
        self.assertEqual(f(0.5, 0, 0, 0, 0, 100, 40), 20)
        self.assertEqual(f(0.5, 1.0, 0, 0, 0, 100, 10), 0)               # waits 1 s = 30 frames / 0.5 rate: 60 scene frames
        self.assertEqual(f(1.0, 0, 0, 0, 0, 100, 500), 100)               # no loop: holds the last frame
        self.assertAlmostEqual(f(1.0, 0, anim.LOOP, 0, 0, 100, 130), 30)  # loop: back by the length
        self.assertAlmostEqual(f(1.0, 0, anim.LOOP | anim.RANGE, 10, 50, 100, 70), 30)

    def test_key_of(self):
        self.assertEqual(anim.key_of(None, 10, 99), 9)
        self.assertEqual(anim.key_of([5, 9], 4, 3), 0)
        self.assertEqual(anim.key_of([5, 9], 4, 6), 1)

    def test_skin_two_bones_blend(self):
        skin_m = np.array([np.eye(4), np.eye(4)])
        skin_m[1][3, :3] = [2, 0, 0]                                   # bone 1 moves everything +2 in x
        pos, nrm = anim.skin_vertices(skin_m, np.array([[0, 0, 0.0]]), np.array([[0, 0, 1.0]]), np.array([[0.5, 0.5, 0.0]]), np.array([[0, 1, 0]]))
        self.assertTrue(np.allclose(pos, [[1, 0, 0]]))
        self.assertTrue(np.allclose(nrm, [[0, 0, 1]]))


@unittest.skipUnless(os.environ.get("NIS_SAMPLES"), "set NIS_SAMPLES to a folder with Scene_*_BundleB.bun files")
class RealScene(unittest.TestCase):
    def setUp(self):
        from common.mpk import solids
        self.data = (pathlib.Path(os.environ["NIS_SAMPLES"]) / "Scene_ArrestM34NG_BundleB.bun").read_bytes()
        self.sc = reader.read(self.data)
        self.solids = []
        for cid, off, body, size, end in reader.chunks(self.data):
            if cid == 0x80134000:
                self.solids += solids.read_object_pack(self.data, body, size)

    def test_all_channels_decode(self):
        self.assertEqual(len(self.sc.channels), 12)
        self.assertEqual(self.sc.unread, [])
        self.assertFalse(self.sc.errors)

    def test_bind_pose_skins_to_itself(self):
        """With the skeleton's rest pose and no root matrix, every vertex stays where it is: proves the bone palette mapping."""
        byhash = dict((s.hash, s) for s in self.solids)
        checked = 0
        for e in self.sc.entities:
            sk = next(k for k in self.sc.skeletons if k["hash"] == e["skeleton"])
            smat = anim.skin_matrices(sk, anim.bone_matrices(sk, anim.rest_pose(sk), np.eye(4)))
            for h in set(e["models"]):
                s = byhash.get(h)
                if s is None:
                    continue
                from common.gfx import solids_mesh
                prep = solids_mesh.prepare(s)
                for si, (p, n) in skin.posed(s, smat).items():
                    self.assertLess(float(np.abs(p - prep[si][0]).max()), 0.02, s.name)
                    checked += 1
        self.assertGreater(checked, 0)

    def test_animation_moves_the_people(self):
        e = self.sc.entities[0]
        ch = self.sc.channels[e["anim"]]
        sk = next(k for k in self.sc.skeletons if k["hash"] == e["skeleton"])
        a, b = anim.rest_pose(sk), anim.rest_pose(sk)
        ch.apply(0, a)
        ch.apply(100, b)
        self.assertGreater(float(np.abs(a - b).max()), 0.05)


if __name__ == "__main__":
    unittest.main()
