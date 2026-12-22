"""Event markers in the World tab: emitter placements, the circle / pole / ring layer, and an effect that is an emitterdata row of its own."""
import importlib.util
import pathlib
import unittest

import numpy as np

import _paths  # noqa: F401

spec = importlib.util.spec_from_file_location("event_marker_layer", pathlib.Path(_paths.ROOT) / "stream/modules/world/event_marker_layer.py")
eml = importlib.util.module_from_spec(spec)
spec.loader.exec_module(eml)
from common.gfx import world_effects as fx
from common.hash.hashing import vlt_hash

RAW = [
    ["engage", "engage_triggers/race_bin_casino/engage/engage_5_1_1", "race_bin_casino/5_1_1", "circuit", 10.0, 20.0, 30.0, 25.0, "fxgame_icongrp_circuit", 1, ""],
    ["engage", "engage_triggers/race_bin_santafe/engage/engage_3_3_2", "race_bin_santafe/3_3_2", "canyonsprint", 1.0, 2.0, 3.0, 25.0, "", 0, "canyon: no free roam marker"],
    ["carlot", "menu_gate_carlot/carlot_exotic", "carlot_exotic", "zone_carlot", 100.0, 200.0, 5.0, 5.0, "fxgame_icongrp_lot", 1, ""],
    ["engage", "engage_triggers/race_bin_casino/engage/engage_5_war", "", "", 7.0, 8.0, 9.0, 25.0, "", 1, "no mapping"],
]
RING = (np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]], float), np.array([[0, 1, 2]]), np.array([[255, 0, 0]], np.uint8))


class Layer(unittest.TestCase):
    def setUp(self):
        self.rows = eml.rows_as_dicts(RAW)

    def test_placements_only_for_free_roam_markers_with_an_effect(self):
        got = eml.placements(self.rows)
        self.assertEqual([g[0] for g in got], [vlt_hash("fxgame_icongrp_circuit"), vlt_hash("fxgame_icongrp_lot")])
        self.assertEqual(got[0][1], (10.0, 20.0, 30.0))
        self.assertEqual(len(got[0][2]), 3)

    def test_circle_and_pole_per_free_roam_marker(self):
        lines, tris = eml.layer(self.rows)
        self.assertIsNone(tris)
        per_marker = eml.CIRCLE_SEGMENTS * 2 + 2
        self.assertEqual(len(lines), 3 * per_marker)               # the canyon is left out; the war trigger gets a grey ring
        self.assertAlmostEqual(float(np.hypot(lines["pos"][0][0] - 10.0, lines["pos"][0][1] - 20.0)), 25.0, places=4)

    def test_ring_model_stands_at_the_point(self):
        lines, tris = eml.layer(self.rows, ring=RING)
        self.assertEqual(len(tris), 3 * 3)                         # one triangle at each of the three markers
        first = tris["pos"][:3]
        self.assertEqual(tuple(first[0]), (10.0, 20.0, 30.0))
        self.assertAlmostEqual(float(tris["col"][0][0]), 1.0)

    def test_fill_adds_a_disc(self):
        _lines, tris = eml.layer(self.rows, fill=True)
        self.assertEqual(len(tris), 3 * eml.CIRCLE_SEGMENTS * 3)


class FakeMaterial(object):
    def __init__(self, indices, vset=0):
        self.indices, self.vertex_set_index, self.diffuse_hash = indices, vset, 0


class FakeSolid(object):
    name = "FX_MARKER_RING_GREEN"

    def __init__(self):
        a = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0]], float)
        self._prep = [(a, np.zeros((4, 2)), np.zeros((4, 3)))]
        self.materials = [FakeMaterial([0, 1, 2, 1, 3, 2]), FakeMaterial([0, 1, 9])]      # the second has an index out of range: dropped


class Rings(unittest.TestCase):
    def test_every_triangle_is_kept_whatever_the_texture_alpha(self):
        pos, tris = eml._ring_mesh(FakeSolid())
        self.assertEqual(len(pos), 4)
        self.assertEqual(tris.tolist(), [[0, 1, 2], [1, 3, 2]])

    def test_colour_comes_from_the_name(self):
        self.assertEqual(eml.NAME_COLOUR["GREEN"], (0, 230, 60))


class LazyTextures(unittest.TestCase):
    def test_a_hash_missing_from_globalb_is_looked_up_once(self):
        calls = []
        real = fx.find_texture
        fx.find_texture = lambda root, key: calls.append(key) or ("tex" if key == 7 else None)
        try:
            t = fx.LazyTextures({1: "a"}, "root")
            self.assertTrue(1 in t)
            self.assertTrue(7 in t)
            self.assertEqual(t[7], "tex")
            self.assertFalse(9 in t)
            self.assertFalse(9 in t)
            self.assertEqual(calls, [7, 9])
        finally:
            fx.find_texture = real


class FakeDb(object):
    def __init__(self, tables):
        self.tables = tables

    def find(self, cls, key):
        return self.tables.get(cls, {}).get(key)


class Definitions(unittest.TestCase):
    def test_effect_without_group_is_one_emitterdata_row(self):
        key = vlt_hash("fxgame_icon_speedt")
        defs = fx.Definitions(FakeDb({"emitterdata": {key: {"NumParticles": 1, "Life": 1}}}))
        layers = defs.layers(key)
        self.assertEqual(len(layers), 1)
        self.assertEqual(layers[0]["numparticles"], 1)
        self.assertFalse(defs.missing)

    def test_unknown_effect_is_missing(self):
        defs = fx.Definitions(FakeDb({}))
        self.assertEqual(defs.layers(5), [])
        self.assertIn(5, defs.missing)


if __name__ == "__main__":
    unittest.main()
