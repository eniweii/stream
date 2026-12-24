import unittest

import numpy as np

import _paths  # noqa: F401

from common.gfx import world_sprites as ws


class ParticleFx(unittest.TestCase):
    def test_doubles_saturates_and_applies_ambient_to_rgb_only(self):
        out = ws.particle_fx(np.array([[1.0, 76.0 / 255.0, 0.0, 0.25], [0.2, 0.2, 0.2, 0.9]]))
        np.testing.assert_allclose(out[0], (0.8, 152.0 / 255.0 * 0.8, 0.0, 0.5))
        np.testing.assert_allclose(out[1], (0.32, 0.32, 0.32, 1.0))

    def test_a_marker_gain_is_not_clipped_before_the_texture(self):
        out = ws.particle_fx(np.array([[1.0, 76.0 / 255.0, 0.0, 1.0]]), 2.0)
        np.testing.assert_allclose(out[0], (1.6, 152.0 / 255.0 * 1.6, 0.0, 1.0))


if __name__ == "__main__":
    unittest.main()
