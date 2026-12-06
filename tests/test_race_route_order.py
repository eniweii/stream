"""Route order of the races with corners: checkpoints and corners merged so that the route over the roads is the shortest."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "gameplay"))

import race_route_order as rro
import beamng_graph as bg


def obj(role, name, order, x, y):
    return {"race": "r1", "order": str(order), "role": role, "name": name, "x": str(x), "y": str(y), "z": "0"}


# a road along the south (y = 0) and a loop road to the north: start and finish are the two ends of the south road
ROADS = [{"id": "south", "nodes": [[0, 0, 0, 4], [200, 0, 0, 4], [400, 0, 0, 4]], "drivability": 1.0},
         {"id": "loop", "nodes": [[0, 0, 0, 4], [0, 150, 0, 4], [0, 300, 0, 4], [200, 300, 0, 4], [400, 300, 0, 4], [400, 150, 0, 4], [400, 0, 0, 4]],
          "drivability": 1.0}]
# corner 1 sits on the north branch; checkpoint 1 is on the east side
OBJS = [obj("start", "startgrid", 1, 0, 0), obj("checkpoint", "checkpoint01", 1, 400, 150), obj("corner", "corner1", 1, 200, 300),
        obj("finish", "finishline", 1, 400, 0)]


class MergedOrderTests(unittest.TestCase):
    def test_the_corner_goes_where_the_route_over_the_roads_is_shortest(self):
        graph, _ = bg.build_graph(ROADS)
        order, total = rro.merged_order(OBJS, graph)
        self.assertEqual([o["name"] for _, o in order], ["startgrid", "corner1", "checkpoint01", "finishline"])
        self.assertEqual([role for role, _ in order], ["start", "corner", "checkpoint", "finish"])
        self.assertAlmostEqual(total, 1000.0, delta=5.0)

    def test_checkpoints_and_corners_each_keep_their_own_order(self):
        objs = OBJS + [obj("corner", "corner2", 2, 400, 150), obj("checkpoint", "checkpoint02", 2, 200, 0)]
        graph, _ = bg.build_graph(ROADS)
        order, _ = rro.merged_order(objs, graph)
        names = [o["name"] for _, o in order]
        self.assertLess(names.index("checkpoint01"), names.index("checkpoint02"))
        self.assertLess(names.index("corner1"), names.index("corner2"))

    def test_a_point_off_the_roads_gives_no_order(self):
        graph, _ = bg.build_graph(ROADS)
        order, total = rro.merged_order(OBJS[:2] + [obj("corner", "corner1", 1, 200, 900)] + OBJS[3:], graph)
        self.assertEqual(order, [])
        self.assertEqual(total, rro.INF)


class FilesTests(unittest.TestCase):
    def test_load_roads_takes_the_vertical_offset_off_an_items_level_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "items.level.json"
            road = {"name": "carbon_ai_r1", "class": "DecalRoad", "drivability": 0.75, "lanesLeft": 1, "lanesRight": 2,
                    "nodes": [[0, 0, 160.0, 4.0], [10, 0, 165.0, 4.0]]}
            f.write_text(json.dumps(road) + "\n" + json.dumps({"name": "x", "class": "TSStatic"}) + "\n", encoding="utf-8")
            roads = rro.load_roads(f)
            self.assertEqual(len(roads), 1)
            self.assertEqual(roads[0]["nodes"], [[0, 0, 10.0, 4.0], [10, 0, 15.0, 4.0]])
            self.assertEqual((roads[0]["drivability"], roads[0]["lanes_left"], roads[0]["lanes_right"]), (0.75, 1, 2))

    def test_load_roads_keeps_a_list_of_road_dicts(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "roads.json"
            f.write_text(json.dumps(ROADS), encoding="utf-8")
            self.assertEqual(rro.load_roads(f), ROADS)

    def test_the_route_file_is_written_for_races_with_corners_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            header = ["race", "order", "role", "name", "x", "y", "z"]
            rows = [[o[k] for k in header] for o in OBJS] + [["r2", "1", "start", "startgrid", "0", "0", "0"],
                                                           ["r2", "1", "finish", "finishline", "400", "0", "0"]]
            (tmp / "race_objects.tsv").write_text("\t".join(header) + "\n" + "\n".join("\t".join(r) for r in rows) + "\n", encoding="utf-8")
            (tmp / "races.tsv").write_text("race\trace_length\tnum_laps\nr1\t1000\t\nr2\t400\t\n", encoding="utf-8")
            (tmp / "roads.json").write_text(json.dumps(ROADS), encoding="utf-8")
            n = rro.write_route_file(tmp / "roads.json", tmp, tmp / rro.ROUTE_FILE, log=lambda *_: None)
            self.assertEqual(n, 1)
            lines = (tmp / rro.ROUTE_FILE).read_text(encoding="utf-8").splitlines()
            self.assertEqual(lines[0].split("\t"), ["race", "seq", "role", "name", "x", "y", "z"])
            self.assertEqual([l.split("\t")[3] for l in lines[1:]], ["startgrid", "corner1", "checkpoint01", "finishline"])
            self.assertTrue(all(l.startswith("r1\t") for l in lines[1:]))

    def test_roads_from_the_editor_give_the_same_route_file_as_a_road_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            header = ["race", "order", "role", "name", "x", "y", "z"]
            (tmp / "race_objects.tsv").write_text("\t".join(header) + "\n" + "\n".join("\t".join(o[k] for k in header) for o in OBJS) + "\n", encoding="utf-8")
            (tmp / "races.tsv").write_text("race\trace_length\tnum_laps\nr1\t1000\t\n", encoding="utf-8")
            (tmp / "roads.json").write_text(json.dumps(ROADS), encoding="utf-8")
            rro.write_route_file(tmp / "roads.json", tmp, tmp / "a.tsv", log=lambda *_: None)
            corridors = [{"id": r["id"], "nodes": [tuple(n) for n in r["nodes"]], "drivability": 1.0} for r in ROADS]
            rro.write_route_order(rro.roads_from_corridors(corridors), tmp, tmp / "b.tsv", log=lambda *_: None)
            self.assertEqual((tmp / "a.tsv").read_text(encoding="utf-8"), (tmp / "b.tsv").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
