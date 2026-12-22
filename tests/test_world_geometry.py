"""Emitted geometry: which solid a layer emits and how its particles become triangles."""
import unittest

import numpy as np

import _paths  # noqa: F401
from common.gfx import world_geometry as wg


class Names(unittest.TestCase):
    def test_key_is_the_bin_hash_of_the_solid_name(self):
        self.assertEqual(wg.geometry_key({"geometryemission": {"mEnum": 713373265, "mIndex": 15}}), 713373265)
        self.assertEqual(wg.bin_hash("FX_MARKER_RING_TFK"), 713373265)

    def test_a_name_is_hashed(self):
        self.assertEqual(wg.geometry_key({"geometryemission": {"mEnum": "EmittedGeo_FX_MARKER_RING_TFK", "mIndex": 17}}), 713373265)

    def test_sprite_layers_have_none(self):
        self.assertIsNone(wg.geometry_key({"geometryemission": {"mEnum": "EmittedGeo_NONE", "mIndex": 0}}))
        self.assertIsNone(wg.geometry_key({}))
        self.assertIsNone(wg.geometry_key({"geometryemission": {"mEnum": 0, "mIndex": 0}}))


class Odd(unittest.TestCase):
    def test_a_value_that_names_something_unreadable_is_reported(self):
        self.assertEqual(wg.odd_value({"geometryemission": {"mEnum": 1.5, "mIndex": 17}}), "{'mEnum': 1.5, 'mIndex': 17}")

    def test_none_and_readable_values_are_not(self):
        self.assertIsNone(wg.odd_value({}))
        self.assertIsNone(wg.odd_value({"geometryemission": {"mEnum": "EmittedGeo_NONE", "mIndex": 0}}))
        self.assertIsNone(wg.odd_value({"geometryemission": {"mEnum": 0, "mIndex": 0}}))
        self.assertIsNone(wg.odd_value({"geometryemission": {"mEnum": 713373265, "mIndex": 15}}))


class Instances(unittest.TestCase):
    def setUp(self):
        quad = np.array([[1.0, 0, 0], [-1.0, 0, 0], [0, 1.0, 0], [0, -1.0, 0.5]])
        self.template = (quad, np.array([[0, 2, 1], [1, 2, 3]]))

    def test_triangles_scaled_moved_and_tinted(self):
        pos = np.array([[10.0, 20.0, 30.0], [0.0, 0.0, 0.0]])
        size = np.array([4.0, 2.0])
        colour = np.array([[1.0, 1.0, 1.0, 0.5], [0.5, 0.5, 0.5, 1.0]])
        v, c = wg.instances(self.template, pos, size, colour, np.zeros(2), "FX_MARKER_RING_GREEN")
        self.assertEqual(v.shape, (2 * 2 * 3, 3))
        self.assertEqual(c.shape, (2 * 2 * 3, 4))
        self.assertAlmostEqual(float(v[0][0]), 10.0 + wg.RING_SCALE * 4.0)     # own size x particle size, marker rings a little smaller
        self.assertAlmostEqual(float(c[0][3]), 0.5)
        self.assertAlmostEqual(float(c[0][1]), 0.9)                    # green tint
        self.assertAlmostEqual(float(c[6][3]), 1.0)

    def test_angle_spins_about_z(self):
        v, _c = wg.instances(self.template, np.zeros((1, 3)), np.ones(1), np.ones((1, 4)), np.array([np.pi / 2]), "FX_MARKER_RING_X")
        self.assertAlmostEqual(float(v[0][0]), 0.0, places=6)
        self.assertAlmostEqual(float(v[0][1]), wg.RING_SCALE, places=6)

    def test_only_marker_rings_spin_and_shrink(self):
        args = (np.zeros((1, 3)), np.ones(1), np.ones((1, 4)), np.zeros(1))
        ring, _c = wg.instances(self.template, *args, name="FX_MARKER_RING_GREEN", t=0.5)
        cog, _c = wg.instances(self.template, *args, name="DEBRIS_GEOMETRY_FLARERING_00", t=0.5)
        self.assertAlmostEqual(float(cog[0][0]), 1.0, places=6)          # still and at its own size, flat
        self.assertAlmostEqual(float(cog[0][2]), 0.0, places=6)
        self.assertAlmostEqual(float(np.hypot(ring[0][0], ring[0][1])), wg.RING_SCALE, places=6)
        self.assertNotAlmostEqual(float(ring[0][0]), wg.RING_SCALE, places=2)

    def test_texture_light_and_alpha_colour_the_corners(self):
        texel = np.array([[0.5, 0.5, 0.5, 0.2]] * 4)
        _v, c = wg.instances(self.template + ("FX_MARKER_RING_GREEN", texel), np.zeros((1, 3)), np.ones(1), np.array([[1.0, 1.0, 1.0, 0.25]]), np.zeros(1))
        self.assertAlmostEqual(float(c[0][1]), 0.45)                   # green tint 0.9 x texture light 0.5
        self.assertAlmostEqual(float(c[0][3]), 0.25 * 0.2 * wg.ALPHA_GAIN)


class Ribbons(unittest.TestCase):
    def setUp(self):
        # one placement, three particles given out of age order, along the x axis
        self.pos = np.array([[2.0, 0, 0], [0.0, 0, 0], [1.0, 0, 0]])
        self.age = np.array([0.2, 0.0, 0.1])

    def test_particles_are_joined_in_age_order_with_soft_edges(self):
        v, c = wg.ribbons(self.pos, np.full(3, 0.5), np.ones((3, 4)), self.age, 1, (1.0, 0.0, 10.0))
        self.assertEqual(len(v), 2 * 4 * 6)                        # two segments, four columns, two triangles each
        self.assertAlmostEqual(float(v[:, 0].min()), 0.0)
        self.assertAlmostEqual(float(v[:, 0].max()), 2.0)
        self.assertAlmostEqual(float(np.abs(v[:, 1]).max()), 0.5)    # as wide as the particle, turned to the camera above
        self.assertEqual(float(c[:, 3].min()), 0.0)
        self.assertEqual(float(c[:, 3].max()), 1.0)

    def test_one_particle_or_a_cut_layer_makes_no_ribbon(self):
        self.assertEqual(len(wg.ribbons(self.pos[:1], np.ones(1), np.ones((1, 4)), self.age[:1], 1, (0, 0, 1))[0]), 0)
        self.assertEqual(len(wg.ribbons(self.pos, np.ones(3), np.ones((3, 4)), self.age, 2, (0, 0, 1))[0]), 0)


if __name__ == "__main__":
    unittest.main()
