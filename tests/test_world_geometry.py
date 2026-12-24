"""Emitted geometry: which solid a layer emits and how its particles become triangles."""
import unittest

import numpy as np

import _paths  # noqa: F401
from common.gfx import world_data, world_geometry as wg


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


def quad_template(name="FX_MARKER_RING_GREEN"):
    """A solid with one material: the world's vertex format, four corners, two triangles."""
    quad = np.array([[1.0, 0, 0], [-1.0, 0, 0], [0, 1.0, 0], [0, -1.0, 0.5]])
    tris = np.array([[0, 2, 1], [1, 2, 3]])
    verts = np.zeros(4, world_data.VERTEX)
    verts["pos"], verts["color"], verts["normal"] = quad, 0xFF808080, (0.0, 0.0, 1.0)
    return quad, tris, name, (verts, tris.reshape(-1).astype(np.uint32), [(7, 0, 6, 3, None)])


class Instances(unittest.TestCase):
    def test_triangles_scaled_moved_and_tinted(self):
        colour = np.array([[1.0, 1.0, 1.0, 0.5], [0.5, 0.5, 0.5, 1.0]])
        v, c = wg.instances(quad_template(), np.array([[10.0, 20.0, 30.0], [0.0, 0.0, 0.0]]), np.array([4.0, 2.0]), colour, np.zeros(2))
        self.assertEqual((v.shape, c.shape), ((12, 3), (12, 4)))
        self.assertAlmostEqual(float(v[0][0]), 10.0 + wg.RING_SCALE * 4.0)
        self.assertAlmostEqual(float(c[0][1]), 0.9)                    # green tint

    def test_only_marker_rings_spin_and_shrink(self):
        args = (np.zeros((1, 3)), np.ones(1), np.ones((1, 4)), np.zeros(1))
        ring = wg.instances(quad_template(), *args, t=0.5)[0]
        cog = wg.instances(quad_template("DEBRIS_GEOMETRY_FLARERING_00"), *args, t=0.5)[0]
        np.testing.assert_allclose(cog[0], (1.0, 0.0, 0.0), atol=1e-6)
        self.assertAlmostEqual(float(np.hypot(ring[0][0], ring[0][1])), wg.RING_SCALE, places=6)
        self.assertNotAlmostEqual(float(ring[0][0]), wg.RING_SCALE, places=2)


class Shaded(unittest.TestCase):
    def test_vertex_format_colour_and_one_draw_per_material(self):
        colour = np.array([[1.0, 0.5, 0.0, 0.25], [1.0, 1.0, 1.0, 0.0]])
        verts, indices, parts = wg.shaded(quad_template(), np.zeros((2, 3)), np.ones(2), colour, np.zeros(2))
        self.assertEqual(verts.dtype, world_data.VERTEX)
        self.assertEqual((len(verts), len(indices)), (8, 12))
        self.assertEqual(parts, [(7, 0, 12, 3, None)])
        self.assertEqual(int(indices[6]), 4)                           # the second particle indexes its own vertices
        bgra = verts["color"].copy().view(np.uint8).reshape(-1, 4)
        self.assertEqual(list(bgra[0]), [0, 64, 128, int(255 * 0.25 * wg.ALPHA_GAIN)])
        self.assertEqual(int(bgra[4][3]), 0)


class Orbit(unittest.TestCase):
    def setUp(self):
        a = np.linspace(0.0, 2.0 * np.pi, 13)[:-1]
        ring = np.stack([np.cos(a), np.sin(a), np.zeros(12)], axis=1)
        self.template = (ring, np.array([[i, (i + 1) % 12, (i + 2) % 12] for i in range(12)]), "FX_MARKER_RING_TFK")

    def draw(self, angle, orbit, t=0.0, name=None):
        n = len(angle)
        template = self.template[:2] + (name or self.template[2],)
        return wg.instances(template, np.zeros((n, 3)), np.ones(n), np.ones((n, 4)), np.array(angle), t=t, orbit=orbit)[0]

    def test_tilted_by_the_particle_angle_and_keeps_its_radius(self):
        v = self.draw([np.pi / 2.0], True)
        self.assertGreater(np.ptp(v[:, 2]), 1.8 * wg.RING_SCALE)
        np.testing.assert_allclose(np.linalg.norm(v, axis=1), wg.RING_SCALE)

    def test_swings_with_time(self):
        self.assertFalse(np.allclose(self.draw([1.0], True, t=0.0), self.draw([1.0], True, t=0.5)))

    def test_flat_without_orbit_and_for_other_solids(self):
        self.assertTrue(np.allclose(self.draw([1.0], False)[:, 2], 0.0))
        self.assertTrue(np.allclose(self.draw([1.0], True, name="DEBRIS_GEOMETRY_FLARERING_00")[:, 2], 0.0))


class Ribbons(unittest.TestCase):
    def setUp(self):
        # one placement, three particles given out of age order, along the x axis
        self.pos = np.array([[2.0, 0, 0], [0.0, 0, 0], [1.0, 0, 0]])
        self.age = np.array([0.2, 0.0, 0.1])

    def test_particles_are_joined_in_age_order(self):
        v, i = wg.ribbons(self.pos, np.full(3, 0.5), np.ones((3, 4)), self.age, 1, (1.0, 0.0, 10.0))
        self.assertEqual((len(v), len(i)), (6, 12))                    # two corners per particle, two segments
        np.testing.assert_allclose(v["pos"][::2, 0], (0.0, 1.0, 2.0))
        self.assertAlmostEqual(float(np.abs(v["pos"][:, 1]).max()), 0.5)
        np.testing.assert_allclose(v["uv"][::2, 1], (0.0, 0.5, 1.0))

    def test_one_particle_or_a_cut_layer_makes_no_ribbon(self):
        self.assertEqual(len(wg.ribbons(self.pos[:1], np.ones(1), np.ones((1, 4)), self.age[:1], 1, (0, 0, 1))[0]), 0)
        self.assertEqual(len(wg.ribbons(self.pos, np.ones(3), np.ones((3, 4)), self.age, 2, (0, 0, 1))[0]), 0)


if __name__ == "__main__":
    unittest.main()
