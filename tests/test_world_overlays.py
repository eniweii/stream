"""World overlays: lane lines follow the right-hand rule in the streamer's frame, collision walls get their link colour, and the
barrier links name a group the way the race data calls it (hex when the race data gives hex)."""
import unittest
from types import SimpleNamespace as NS

import _paths  # noqa: F401
import importlib.util
import pathlib

spec = importlib.util.spec_from_file_location("overlays", pathlib.Path(_paths.ROOT) / "stream/modules/world/overlays.py")
overlays = importlib.util.module_from_spec(spec)
spec.loader.exec_module(overlays)
road_lanes = overlays.road_lanes


class Group(object):
    def __init__(self, key, number, name=None):
        self.key, self.group_number, self.name = key, number, name


def pack(section, instances):
    return NS(section_number=section, instances=[NS(group_number=g, instance_id=i) for i, g in enumerate(instances)], articles={})


class LaneLines(unittest.TestCase):
    def setUp(self):
        self.saved = road_lanes.segment_strips
        road_lanes.segment_strips = lambda network, seg: [dict(key="0", type=1, side="right", direction="forward", a_offset=2.0, b_offset=2.0,
                                                               a_width=4.0, b_width=4.0)]

    def tearDown(self):
        road_lanes.segment_strips = self.saved

    def network(self, flags=0):
        node = lambda p: NS(position=p)
        seg = NS(nodeStart=0, nodeEnd=1, flags=flags)
        # NFS (x, y up, z): travelling along +z is world +x (to_world = (z, -x, y))
        return NS(nodes=[node((0.0, 5.0, 0.0)), node((0.0, 5.0, 100.0))], segments=[seg])

    def test_lane_is_right_of_travel(self):
        lines = overlays.lane_lines(self.network())
        pos = lines["pos"]
        self.assertTrue(len(lines) > 0 and len(lines) % 2 == 0)
        # travelling along world +x, the right side is world -y: the lane centre is 2 m right, so edges at y = -0 and -4
        edge_ys = sorted(set(round(float(y), 3) for y in pos[:, 1][:4]))
        self.assertEqual(edge_ys[0], -4.0)
        self.assertAlmostEqual(float(pos[:, 2].min()), 5.0 + overlays.LANE_LIFT, places=4)

    def test_decision_and_no_traffic_segments_are_optional(self):
        self.assertEqual(len(overlays.lane_lines(self.network(road_lanes.FLAG_DECISION))), 0)
        self.assertGreater(len(overlays.lane_lines(self.network(road_lanes.FLAG_DECISION), decision=True)), 0)
        self.assertEqual(len(overlays.lane_lines(self.network(road_lanes.FLAG_NO_TRAFFIC))), 0)

    def test_lane_type_filter(self):
        self.assertEqual(len(overlays.lane_lines(self.network(), lane_types={2})), 0)


class BarrierLinks(unittest.TestCase):
    def test_statuses_and_call_form(self):
        groups = [Group(0xAA, 1, "BARRIER_SPLINE_0001"), Group(0xBB, 2, None), Group(0xCC, 3, "BARRIER_SPLINE_0003")]
        packs = [pack(10, [0, 1, 1, 2, 9])]
        calls = {0xAA: dict(form="name", text="BARRIER_SPLINE_0001", races={"r1", "r2"}),
                 0xBB: dict(form="hex", text="0x000000BB", races={"r3"}),
                 0xDD: dict(form="hex", text="0x000000DD", races={"r4"})}
        rows = dict((r["group_number"] if r["status"] != "missing_group" else r["key"], r) for r in overlays.barrier_links(groups, packs, calls))
        self.assertEqual(rows[1]["status"], "called")
        self.assertEqual(rows[1]["call_as"], "BARRIER_SPLINE_0001")
        self.assertEqual(rows[1]["instances"], 2)
        self.assertEqual(rows[2]["status"], "called")
        self.assertEqual(rows[2]["call_as"], "0x000000BB")            # the race data writes hex: hex it is, the name is unknown
        self.assertEqual(rows[9]["status"], "no_group")
        self.assertEqual(rows["0x000000DD"]["status"], "missing_group")
        self.assertNotIn(3, rows)                                      # no collision and no race: nothing to link


class CollisionLines(unittest.TestCase):
    def pack(self, group):
        ci = NS(group_number=group, instance_id=7, position=(0.0, 0.0, 0.0), flags=0, inv_row0=(1.0, 0.0, 0.0), inv_row2=(0.0, 0.0, 1.0))
        edge = NS(minimum=(0.0, 0.0, 0.0), maximum=(10.0, 3.0, 0.0))
        return NS(section_number=1, instances=[ci], articles={7: NS(edges=[edge])})

    def test_wall_is_four_lines_in_the_world_frame(self):
        lines = overlays.collision_lines([self.pack(0)])
        self.assertEqual(len(lines), 8)
        pos = lines["pos"]
        self.assertAlmostEqual(float(pos[:, 1].min()), -10.0)       # NFS x = 10 -> world y = -10
        self.assertAlmostEqual(float(pos[:, 2].max()), 3.0)         # NFS y (up) = 3 -> world z
        self.assertEqual(tuple(lines["col"][0]), tuple(float(c) for c in overlays.COLLISION_COLOURS["base"]))

    def test_group_colour_follows_link_status(self):
        for status, key in (("called", "called"), ("no_group", "no_group"), ("uncalled", "uncalled")):
            links = [dict(group_number=5, status=status)]
            lines = overlays.collision_layer([self.pack(5)], links, which="groups")[0]
            self.assertEqual(tuple(lines["col"][0]), tuple(float(c) for c in overlays.COLLISION_COLOURS[key]))
        # a group number the links do not know is a barrier that cannot be switched
        lines = overlays.collision_layer([self.pack(6)], [dict(group_number=5, status="called")], which="groups")[0]
        self.assertEqual(tuple(lines["col"][0]), tuple(float(c) for c in overlays.COLLISION_COLOURS["no_group"]))


    def test_base_and_groups_are_separate_layers(self):
        both = [self.pack(0), self.pack(5)]
        self.assertEqual(len(overlays.collision_layer(both, which="base")[0]), 8)
        self.assertEqual(len(overlays.collision_layer(both, which="groups")[0]), 8)
        self.assertEqual(len(overlays.collision_layer(both, which="groups", groups={7})[0]), 0)
        self.assertEqual(len(overlays.collision_layer(both, which="groups", groups={5})[0]), 8)

    def test_fill_is_two_translucent_triangles_per_wall(self):
        lines, tris = overlays.collision_layer([self.pack(0)], fill=True)
        self.assertEqual(len(tris), 6)
        self.assertAlmostEqual(float(tris["col"][0][3]), overlays.FILL_ALPHA, places=5)
        self.assertEqual(len(overlays.collision_layer([self.pack(0)])[1]), 0)


class LaneFill(unittest.TestCase):
    def test_fill_adds_triangles(self):
        t = LaneLines("test_lane_is_right_of_travel")
        t.setUp()
        try:
            lines, tris = overlays.lane_layer(t.network(), fill=True)
            self.assertTrue(len(tris) > 0 and len(tris) % 3 == 0)
            self.assertEqual(len(overlays.lane_layer(t.network())[1]), 0)
        finally:
            t.tearDown()


if __name__ == "__main__":
    unittest.main()
