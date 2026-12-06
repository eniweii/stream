"""Synthetic tests of the node links: one link per decision segment, spanner thinning, NoTraffic, walls, extension pieces."""
import _paths  # noqa: F401
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "region"))
sys.path.insert(0, str(REPO / "common"))

import collision_proof as cp
import node_links as nl
from traffic_corridors import FLAG_DECISION, FLAG_NO_TRAFFIC


def node(plane_x, plane_y, height=0.0):
    """A CARP node placed at the editor-frame point (plane_x, plane_y): the editor frame is (NFS z, -NFS x)."""
    return SimpleNamespace(position=(-plane_y, height, plane_x))


def segment(a, b, flags=0):
    return SimpleNamespace(nodeStart=a, nodeEnd=b, flags=flags)


def network(points, segments):
    return SimpleNamespace(nodes=[node(*p) for p in points], segments=[segment(*s) for s in segments])


# a T: the bar runs west-east through nodes 0 and 2, the stem comes down to node 1 (all nodes decision-linked)
T_POINTS = [(-30, 0), (0, 40), (30, 0)]
T_SEGMENTS = [(0, 1, FLAG_DECISION), (1, 2, FLAG_DECISION), (0, 2, FLAG_DECISION)]


class NodeLinkTests(unittest.TestCase):
    def setUp(self):
        self.settings = cp.ProofSettings()

    def test_a_t_keeps_both_sides_and_the_through_link(self):
        roads, report = nl.add_node_links(network(T_POINTS, T_SEGMENTS), [], cp.NO_WALLS, self.settings, ratio=1.5)
        self.assertEqual(report["links"], 3)
        self.assertEqual(sorted(r["id"] for r in roads), ["node_link_0", "node_link_1", "node_link_2"])

    def test_a_link_that_a_route_already_replaces_is_left_out(self):
        points = [(0, 0), (30, 0), (60, 0)]            # three nodes in a line: 0-2 is replaced by 0-1 and 1-2
        segments = [(0, 1, FLAG_DECISION), (1, 2, FLAG_DECISION), (0, 2, FLAG_DECISION)]
        roads, report = nl.add_node_links(network(points, segments), [], cp.NO_WALLS, self.settings, ratio=1.5)
        self.assertEqual(report["links"], 2)
        self.assertEqual(report["redundant"], 1)

    def test_no_traffic_segments_make_no_link(self):
        segments = [(0, 1, FLAG_DECISION | FLAG_NO_TRAFFIC), (1, 2, FLAG_DECISION), (0, 2, FLAG_DECISION)]
        roads, report = nl.add_node_links(network(T_POINTS, segments), [], cp.NO_WALLS, self.settings, ratio=1.5)
        self.assertEqual(report["no_traffic"], 1)
        self.assertEqual(report["links"], 2)

    def test_a_link_through_a_wall_is_not_made(self):
        # the wall runs along editor y = 20 from x = -50 to x = 50 (NFS x = -20): it cuts the stem links, not the bar link
        walls = cp.WallIndex([{"ax": -20.0, "az": -50.0, "bx": -20.0, "bz": 50.0, "yBot": 0.0, "yTop": 10.0}])
        roads, report = nl.add_node_links(network(T_POINTS, T_SEGMENTS), [], walls, self.settings, ratio=1.5)
        self.assertEqual(report["through_wall"], 2)
        self.assertEqual([r["source_segment_indices"] for r in roads], [[2]])

    def test_the_wall_a_node_sits_on_is_not_in_the_way(self):
        # a wall 2 m in front of the stem node (editor y = 38, NFS x = -38): the links start at that wall, they do not cross it
        walls = cp.WallIndex([{"ax": -38.0, "az": -50.0, "bx": -38.0, "bz": 50.0, "yBot": 0.0, "yTop": 10.0}])
        roads, report = nl.add_node_links(network(T_POINTS, T_SEGMENTS), [], walls, self.settings, ratio=1.5)
        self.assertEqual(report["through_wall"], 0)
        self.assertEqual(report["links"], 3)

    def test_links_are_ready_for_the_export(self):
        roads, _ = nl.add_node_links(network(T_POINTS, T_SEGMENTS), [], cp.NO_WALLS, self.settings)
        for road in roads:
            self.assertTrue(road["export"])
            self.assertTrue(road["auto_junction"])
            self.assertFalse(road["one_way"])
            self.assertTrue(all(len(p) == 4 for p in road["nodes"]))

    def test_existing_roads_are_kept_in_front(self):
        existing = [{"id": "road_1", "nodes": [[0, 0, 0, 4.0], [10, 0, 0, 4.0]]}]
        roads, _ = nl.add_node_links(network(T_POINTS, T_SEGMENTS), existing, cp.NO_WALLS, self.settings)
        self.assertEqual(roads[0]["id"], "road_1")


class SnapTests(unittest.TestCase):
    """The exported roads end a lane offset away from the node: the links end on those road ends."""

    def setUp(self):
        self.settings = cp.ProofSettings()
        self.network = network([(0, 0), (40, 0)], [(0, 1, FLAG_DECISION)])

    def test_a_link_end_moves_onto_a_road_end_beside_its_node(self):
        road = {"id": "road_1", "nodes": [[-20, 2.0, 0.0, 3.6], [0.0, 2.0, 0.0, 3.6]]}
        roads, report = nl.add_node_links(self.network, [road], cp.NO_WALLS, self.settings)
        link = roads[-1]
        self.assertEqual(report["ends_snapped"], 1)
        self.assertEqual(link["nodes"][0][:2], [0.0, 2.0])
        self.assertEqual(link["nodes"][-1][:2], [40.0, 0.0])

    def test_a_road_end_on_another_level_or_far_away_is_left_alone(self):
        far = {"id": "road_1", "nodes": [[-20, 9.0, 0.0, 3.6], [0.0, 9.0, 0.0, 3.6]]}
        other_level = {"id": "road_2", "nodes": [[-20, 2.0, 12.0, 3.6], [0.0, 2.0, 12.0, 3.6]]}
        roads, report = nl.add_node_links(self.network, [far, other_level], cp.NO_WALLS, self.settings)
        self.assertEqual(report["ends_snapped"], 0)
        self.assertEqual(roads[-1]["nodes"][0][:2], [0.0, 0.0])


class SharpTurnTests(unittest.TestCase):
    """Three roads run south side by side and merge into one: the merge is a Y, not a bar across the three."""

    def setUp(self):
        self.settings = cp.ProofSettings()
        # nodes 0-2 are the heads of the three roads (their roads come from the north: nodes 3-5), node 6 is the stem
        # (its road goes on south to node 7)
        points = [(-23, 40), (0, 40), (23, 40), (-23, 100), (0, 100), (23, 100), (0, -50), (0, -100)]
        roads = [(0, 3, 0), (1, 4, 0), (2, 5, 0), (6, 7, 0)]
        links = [(0, 1, FLAG_DECISION), (1, 2, FLAG_DECISION), (0, 6, FLAG_DECISION), (1, 6, FLAG_DECISION), (2, 6, FLAG_DECISION)]
        self.network = network(points, roads + links)

    def test_the_cross_links_make_way_for_the_merge(self):
        roads, report = nl.add_node_links(self.network, [], cp.NO_WALLS, self.settings)
        self.assertEqual(sorted(r["source_segment_indices"][0] for r in roads), [6, 7, 8])
        self.assertEqual(report["sharp_links_left_out"], 2)

    def test_a_sharp_link_still_joins_nodes_nothing_else_joins(self):
        network_ = network([(-23, 40), (0, 40), (-23, 100), (0, 100)],
                           [(0, 2, 0), (1, 3, 0), (0, 1, FLAG_DECISION)])
        roads, report = nl.add_node_links(network_, [], cp.NO_WALLS, self.settings)
        self.assertEqual(report["links"], 1)
        self.assertEqual(report["sharp_links_left_out"], 0)


class GeneralExtensionTests(unittest.TestCase):
    def setUp(self):
        self.settings = cp.ProofSettings()
        self.bowed = {"id": "road_5_ext0", "source_types": [10],
                      "nodes": [[0, 0, 0, 4.0], [10, 12, 0, 4.0], [20, 12, 0, 4.0], [30, 0, 0, 4.0]]}

    def test_a_bowed_extension_becomes_its_chord(self):
        roads, report = nl.straighten_general_extensions([self.bowed], cp.NO_WALLS, self.settings)
        self.assertEqual(report, {"straightened": 1, "dropped": 0})
        self.assertEqual(len(roads[0]["nodes"]), 2)

    def test_a_bowed_extension_whose_chord_meets_a_wall_is_dropped(self):
        walls = cp.WallIndex([{"ax": 10.0, "az": 15.0, "bx": -10.0, "bz": 15.0, "yBot": 0.0, "yTop": 10.0}])
        roads, report = nl.straighten_general_extensions([self.bowed], walls, self.settings)
        self.assertEqual(report["dropped"], 1)
        self.assertEqual(roads, [])

    def test_other_roads_are_untouched(self):
        plain = {"id": "road_6", "source_types": [1], "nodes": self.bowed["nodes"]}
        roads, report = nl.straighten_general_extensions([plain], cp.NO_WALLS, self.settings)
        self.assertEqual(roads, [plain])
        self.assertEqual(report, {"straightened": 0, "dropped": 0})


if __name__ == "__main__":
    unittest.main()
