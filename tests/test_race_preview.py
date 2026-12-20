"""Race preview: the route runs over the game's road graph (one-way, shortcut roads, walls that close a road), race data is read from the
race scan files, called barrier groups are named the way the race data calls them."""
import importlib.util
import math
import os
import pathlib
import tempfile
import unittest
from types import SimpleNamespace as NS

import _paths  # noqa: F401

spec = importlib.util.spec_from_file_location("race_preview", pathlib.Path(_paths.ROOT) / "stream/modules/world/race_preview.py")
rp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rp)
road_lanes = rp.road_lanes


def nfs(wx, wy, wz=0.0):
    """NFS (x, y up, z) of a world point (world = (z, -x, y))."""
    return (-wy, wz, wx)


def make_net(nodes_world, segments):
    """segments: (a, b, road id, flags) tuples; nodes are world points. Barriers none."""
    nodes = [NS(position=nfs(*p)) for p in nodes_world]
    segs = [NS(nodeStart=a, nodeEnd=b, length=int(math.dist(nodes_world[a], nodes_world[b])), roadID=r, flags=f) for a, b, r, f in segments]
    return NS(nodes=nodes, segments=segs, roads=[])


def prep_of(net, barriers=()):
    return rp.prepare_roads(net, NS(barriers=list(barriers)) if barriers else None)


def barrier(x0, y0, x1, y1, group, player=0):
    return NS(p0=(x0, y0), p1=(x1, y1), group_hash=group, player_barrier=player)


class Router(unittest.TestCase):
    def setUp(self):
        self.saved = road_lanes.segment_curve
        road_lanes.segment_curve = lambda net, seg, steps: [net.nodes[seg.nodeStart].position, net.nodes[seg.nodeEnd].position]

    def tearDown(self):
        road_lanes.segment_curve = self.saved

    def line(self, y=0.0, one_way=False, off=40):
        # nodes 0..3 along world +x: 0-1, 1-2, 2-3 on road 0 (normal), plus a direct 0-3 shortcut road 1 that is shorter than going round via y offsets
        pts = [(0, y, 0), (100, y + off, 0), (200, y + off, 0), (300, y, 0)]
        flags = road_lanes.FLAG_ONE_WAY if one_way else 0
        return make_net(pts, [(0, 1, 0, flags), (1, 2, 0, flags), (2, 3, 0, flags), (0, 3, 1, flags)])

    def wps(self, x0=5.0, x1=295.0, y=0.0):
        return [("start", "s", (x0, y, 0.0), (1.0, 0.0)), ("finish", "f", (x1, y, 0.0), (1.0, 0.0))]

    def test_shortcut_roads_come_from_the_shortcut_markers_and_are_left_out(self):
        prep = prep_of(self.line(off=120))
        roads = rp.resolve_shortcuts(prep, [((150.0, 0.0, 0.0), (1.0, 0.0))])       # the marker sits on the direct road 0-3 (y = 0)
        self.assertEqual(roads, {1: 0})
        plain = rp.build_route(rp.RoadGraph(prep, (), roads, False), self.wps())
        allowed = rp.build_route(rp.RoadGraph(prep, (), roads, True), self.wps())
        self.assertTrue(plain["legs"][0]["ok"] and allowed["legs"][0]["ok"])
        self.assertGreater(plain["length"], allowed["length"] + 60)
        self.assertAlmostEqual(allowed["length"], 300.0, delta=15.0)

    def test_no_markers_means_no_shortcuts_whatever_the_road_bytes_say(self):
        prep = prep_of(self.line())
        graph = rp.RoadGraph(prep, (), rp.resolve_shortcuts(prep, []), False)
        self.assertEqual(graph.shortcut, set())
        self.assertAlmostEqual(rp.build_route(graph, self.wps())["length"], 300.0, delta=15.0)

    def test_shortcut_trace_skips_vias_and_keeps_the_normal_route_elsewhere(self):
        prep = prep_of(self.line(off=120))
        roads = rp.resolve_shortcuts(prep, [((150.0, 0.0, 0.0), (1.0, 0.0))])
        normal_graph = rp.RoadGraph(prep, (), roads, False)
        wps = [("start", "s", (5.0, 0.0, 0.0), (1.0, 0.0)), ("corner", "c", (150.0, 120.0, 0.0), (1.0, 0.0)), ("finish", "f", (295.0, 0.0, 0.0), (1.0, 0.0))]
        normal = rp.build_route(normal_graph, wps)                                      # forced through the corner on the long way round
        sc = rp.shortcut_route(rp.RoadGraph(prep, (), roads, True), wps, normal)
        self.assertGreater(normal["length"], 380.0)
        self.assertAlmostEqual(sc["length"], 300.0, delta=15.0)                       # the corner via no longer drags it off the shortcut
        self.assertEqual((sc["used"], sc["spans"]), (1, 1))
        self.assertGreater(sc["saved"], 60.0)
        # with no shortcut on the way the shortcut trace is the normal route
        prep2 = prep_of(self.line(off=120))
        plain = rp.build_route(rp.RoadGraph(prep2, (), {}, False), wps)
        none = rp.shortcut_route(rp.RoadGraph(prep2, (), {}, True), wps, plain)
        self.assertEqual(none["used"], 0)
        self.assertAlmostEqual(none["length"], plain["length"], places=3)

    def test_one_way_is_driven_forward_only(self):
        prep = prep_of(self.line(one_way=True))
        back = [("start", "s", (260.0, 16.0, 0.0), None), ("finish", "f", (40.0, 16.0, 0.0), None)]      # on 2-3 and on 0-1, driving against the one-way
        forth = [("start", "s", (40.0, 16.0, 0.0), None), ("finish", "f", (260.0, 16.0, 0.0), None)]
        self.assertFalse(rp.build_route(rp.RoadGraph(prep), back)["legs"][0]["ok"])
        self.assertTrue(rp.build_route(rp.RoadGraph(prep), forth)["legs"][0]["ok"])

    def test_an_enabled_barrier_closes_the_segments_it_crosses(self):
        prep = prep_of(self.line(), [barrier(50.0, -50.0, 50.0, 50.0, 0xAA), barrier(250.0, -50.0, 250.0, 50.0, 0xBB)])
        lines = rp.enabled_barriers(prep, {0xAA})
        self.assertEqual(len(lines), 1)
        self.assertEqual(rp.closed_segments(prep, lines), {0, 3})                       # x = 50 cuts 0-1 and the direct road 0-3
        self.assertEqual(rp.closed_segments(prep, rp.enabled_barriers(prep, set())), set())
        graph = rp.RoadGraph(prep, rp.closed_segments(prep, lines))
        self.assertFalse(rp.build_route(graph, self.wps())["legs"][0]["ok"])

    def test_decision_segments_are_not_chained(self):
        pts = [(0, 0, 0), (50, 0, 0), (100, 0, 0), (150, 0, 0)]
        net = make_net(pts, [(0, 1, 0, 0), (1, 2, 0, road_lanes.FLAG_DECISION), (2, 3, 0, road_lanes.FLAG_DECISION)])
        route = rp.build_route(rp.RoadGraph(prep_of(net)), [("start", "s", (5.0, 0.0, 0.0), (1.0, 0.0)), ("finish", "f", (145.0, 0.0, 0.0), (1.0, 0.0))])
        self.assertFalse(route["legs"][0]["ok"])                                       # 1-2 and 2-3 are both decision: the game does not go on

    def test_no_turning_round_on_the_segment(self):
        pts = [(0, 0, 0), (100, 0, 0)]
        net = make_net(pts, [(0, 1, 0, 0)])
        route = rp.build_route(rp.RoadGraph(prep_of(net)), [("start", "s", (60.0, 0.0, 0.0), (1.0, 0.0)), ("finish", "f", (20.0, 0.0, 0.0), (1.0, 0.0))])
        self.assertTrue(route["legs"][0]["ok"])                                        # same segment: both are on it, nothing to drive

    def test_waypoints_join_the_carriageway_of_their_direction(self):
        # two one-way carriageways 10 m apart: y 0 runs +x, y 10 runs -x
        pts = [(0, 0, 0), (1000, 0, 0), (1000, 10, 0), (0, 10, 0)]
        ow = road_lanes.FLAG_ONE_WAY
        net = make_net(pts, [(0, 1, 0, ow), (2, 3, 1, ow), (1, 2, 2, 0), (3, 0, 3, 0)])
        prep = prep_of(net)
        self.assertEqual(rp.segments_near(prep, (500.0, 1.0, 0.0), (1.0, 0.0))[0], (0, 0))
        self.assertEqual(rp.segments_near(prep, (500.0, 9.0, 0.0), (-1.0, 0.0))[0], (1, 0))
        route = rp.build_route(rp.RoadGraph(prep), [("start", "s", (100.0, 1.0, 0.0), (1.0, 0.0)), ("finish", "f", (900.0, 1.0, 0.0), (1.0, 0.0))])
        self.assertTrue(route["legs"][0]["ok"])
        self.assertLess(route["length"], 900.0)                                        # 800 m along the +x carriageway, no loop round


class Data(unittest.TestCase):
    def folder(self):
        d = tempfile.mkdtemp()
        def w(name, rows):
            with open(os.path.join(d, name), "w", encoding="utf-8", newline="") as f:
                f.write("\n".join("\t".join(map(str, r)) for r in rows) + "\n")
        w("races.tsv", [["race", "type", "region"], ["r1", "circuit", "A"]])
        w("race_objects.tsv", [["race", "order", "role", "name", "x", "y", "z", "fwd_x", "fwd_y", "dim_x", "dim_z"],
                               ["r1", "2", "checkpoint", "c1", "50", "0", "1", "1", "0", "10", "5"],
                               ["r1", "1", "start", "s", "0", "0", "1", "1", "0", "", ""],
                               ["r1", "3", "finish", "f", "100", "0", "1", "1", "0", "10", "5"]])
        w("race_barriers.tsv", [["race", "index", "source", "raw", "group_name", "group_hash", "flip"],
                                ["r1", "0", "Barriers", "-5", "BARRIER_SPLINE_0005", "0x000000AA", "False"],
                                ["r1", "0", "BarriersExtra", "*0x000000BB", "0x000000BB", "0x000000BB", "True"]])
        return d

    def test_load_and_order(self):
        data = rp.load_races(scan_folder=self.folder())
        self.assertEqual([o["role"] for o in data["objects"]["r1"]], ["start", "checkpoint", "finish"])
        self.assertEqual(len(rp.route_points(data["objects"]["r1"])), 3)

    def test_called_groups_use_the_form_of_the_race_data(self):
        data = rp.load_races(scan_folder=self.folder())
        links = [dict(group_number=5, key="0x000000AA", status="called")]
        rows = rp.race_groups(data["barriers"]["r1"], links)
        self.assertEqual(rows[0]["call_as"], "BARRIER_SPLINE_0005")
        self.assertEqual(rows[0]["group_number"], 5)
        self.assertEqual(rows[1]["call_as"], "0x000000BB")             # the race gives hex: hex it is
        self.assertEqual(rows[1]["status"], "missing_group")           # and a group that was not found stays visible

    def test_layer(self):
        data = rp.load_races(scan_folder=self.folder())
        lines, tris = rp.race_layer(data["objects"]["r1"], fill=True)
        self.assertGreater(len(lines), 0)
        self.assertEqual(len(tris), 12)                              # two gates, two triangles each
        self.assertEqual(len(rp.race_layer(data["objects"]["r1"])[1]), 0)


class Names(unittest.TestCase):
    def strings(self):
        import language_strings
        return {language_strings.fe_hash_upper("TRACKNAME_5_2_1"): "Harbor Run^Night"}

    def test_track_label_from_the_track_number_of_the_race_record(self):
        race = dict(race="race_bin_muscle/2_5_3", event_id="2.5.3", fields=dict(TrackID=17, LocalizationTag=30, NumLaps=2, EventID="2.5.3"))
        self.assertEqual(rp.track_fields(race), [("LocalizationTag", 30), ("TrackID", 17)])             # LocalizationTag first (Attribulina: 30)
        self.assertEqual(rp.track_labels(race)[:3], ["TRACK_NAME_030", "TRACK_NAME_30", "TRACK_NAME_017"])
        self.assertIn("TRACKNAME_2_5_3", rp.track_labels(race))                         # the other spellings stay as a fallback
        self.assertEqual(rp.track_fields(dict(fields=dict(TrackRecord=True, TrackName="x"))), [])

    def test_display_name_found_and_not_found(self):
        import language_strings
        strings = {language_strings.fe_hash_upper("TRACK_NAME_030"): "DEVIL'S CREEK PASS"}
        race = dict(race="race_bin_muscle/2_5_3", event_id="2.5.3", fields=dict(LocalizationTag=30))
        name, label, key = rp.display_name(race, strings)
        self.assertEqual((name, label), ("DEVIL'S CREEK PASS", "TRACK_NAME_030"))
        self.assertEqual(key, 0x38DC27C6)                                              # the hash of his language table (Labrune)
        missing = rp.display_name(dict(race="x/9_9_9", event_id="", fields=dict(LocalizationTag=99)), strings)
        self.assertIsNone(missing[0])
        self.assertEqual(missing[1], "TRACK_NAME_099")

    def test_report_says_what_is_missing_and_compares_the_length(self):
        route = dict(length=6962.0, legs=[dict(a="a", b="b", ok=True, length=6962.0, straight=6000.0)])
        text = rp.report(dict(race="x/9_9_9", event_id="", type="circuit", region="r", race_length="7000"), [], route, [], {"English": {}})
        self.assertIn("not found", text)
        self.assertIn("no LocalizationTag", text)
        self.assertIn("race data says 7000 m", text)


if __name__ == "__main__":
    unittest.main()
