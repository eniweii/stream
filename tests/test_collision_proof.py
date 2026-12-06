"""Synthetic tests of the road collision proof: wall crossings, angle, height, replacement and soft joins."""
import _paths  # noqa: F401
import math
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "region"))

import collision_proof as cp


def wall(ax, az, bx, bz, y_bottom=0.0, y_top=10.0):
    """A wall row in NFS world coordinates; the index maps it to the editor frame (az, -ax)."""
    return {"ax": ax, "az": az, "bx": bx, "bz": bz, "yBot": y_bottom, "yTop": y_top}


def road(road_id, nodes, **extra):
    """A road dict with [x, y, z, width] nodes (width 8 m)."""
    r = {"id": road_id, "nodes": [[float(p[0]), float(p[1]), float(p[2]), 8.0] for p in nodes]}
    r.update(extra)
    return r


# the wall runs along editor x = 50 from y = -20 to y = 20 (editor frame = (NFS z, -NFS x))
WALL = wall(20.0, 50.0, -20.0, 50.0)


class WallCrossingTests(unittest.TestCase):
    def setUp(self):
        self.walls = cp.WallIndex([WALL])

    def test_perpendicular_crossing_is_found_with_its_angle(self):
        hits = self.walls.crossings([[0, 0, 5, 8], [100, 0, 5, 8]])
        self.assertEqual(len(hits), 1)
        self.assertAlmostEqual(hits[0][0], 50.0, places=3)
        self.assertAlmostEqual(hits[0][3], 90.0, places=3)

    def test_grazing_crossing_is_ignored_below_the_minimum_angle(self):
        path = [[40, -19, 5, 8], [60, 19, 5, 8]]            # crosses at about 28 degrees from the wall: blocks
        self.assertTrue(self.walls.crossings(path, min_angle=25.0))
        shallow = [[49.9, -19, 5, 8], [50.1, 19, 5, 8]]     # runs along the wall: crosses at under 1 degree
        self.assertEqual(self.walls.crossings(shallow, min_angle=25.0), [])
        self.assertTrue(self.walls.crossings(shallow, min_angle=0.0))

    def test_height_decides_overpasses_and_curbs(self):
        above = [[0, 0, 40, 8], [100, 0, 40, 8]]            # a road far above the wall top
        self.assertEqual(self.walls.crossings(above, z_tol=3.0), [])
        inside = [[0, 0, 12, 8], [100, 0, 12, 8]]           # within the tolerance of the wall top
        self.assertTrue(self.walls.crossings(inside, z_tol=3.0))
        curb = cp.WallIndex([wall(20.0, 50.0, -20.0, 50.0, 0.0, 0.3)])
        self.assertTrue(curb.crossings([[0, 0, 0, 8], [100, 0, 0, 8]]))
        self.assertEqual(curb.crossings([[0, 0, 0, 8], [100, 0, 0, 8]], min_height=1.0), [])


class ReplacementTests(unittest.TestCase):
    def setUp(self):
        self.walls = cp.WallIndex([WALL])
        self.settings = cp.ProofSettings(overlap=2.0, min_angle=25.0, z_tol=3.0, min_height=1.0, blend=0.0, run_on=6.0)
        # a through road along editor y = 0 on the far side of the wall, an arm that ends at (30, 0) on the near side
        self.through = road("junction_1_through0", [(60, -40, 5), (60, 0, 5), (60, 40, 5)], combined_junction=True)
        self.arm = road("arm", [(0, 0, 5), (30, 0, 5)])
        self.stem = road("junction_1_stem0", [(30, 0, 5), (60, 0, 5), (62, 0, 5)], combined_junction=True,
                         source_key="junction:1:stem0")
        self.corridors = []

    def _connector(self, key, source_type, path):
        return {"source_key": key, "source_decision": True, "source_type": source_type,
                "nodes": [[p[0], p[1], p[2], 8.0] for p in path]}

    def test_blocked_stem_is_replaced_by_a_median_connector_around_the_wall(self):
        around = [(30, 0, 5), (30, 30, 5), (55, 45, 5), (60, 45, 5)]
        self.corridors = [self._connector("segment:9:zone:1", 1, around), self._connector("segment:9:zone:3", 4, around[:2] + [(45, 41, 5), (60, 41, 5)])]
        # the walls are long, so use a through road beyond the wall end: wall spans y -20..20, the connector passes y > 20
        through = road("junction_1_through0", [(60, 20, 5), (60, 41, 5), (60, 80, 5)], combined_junction=True)
        roads, report, markers, details = cp.proof_junction_roads([self.arm, through, self.stem], self.corridors, self.walls, self.settings)
        self.assertEqual(report["blocked"], 1)
        self.assertEqual(report["replaced_by_connector"], 1)
        fixed = next(r for r in roads if r["id"] == "junction_1_stem0")
        self.assertEqual(fixed["collision_proof"], "connector segment:9:zone:3")        # median connectors come first
        self.assertEqual(fixed["nodes"][0][:2], [30.0, 0.0])                            # still attached to the arm
        self.assertEqual(self.walls.crossings(fixed["nodes"]), [])
        self.assertTrue(markers)

    def test_blocked_stem_without_a_clear_connector_is_dropped(self):
        roads, report, _m, details = cp.proof_junction_roads([self.arm, self.through, self.stem], [], self.walls, self.settings)
        self.assertEqual(report["dropped"], 1)
        self.assertNotIn("junction_1_stem0", [r["id"] for r in roads])
        self.assertEqual(details[0]["action"], "dropped (no wall-free connection)")

    def test_a_stem_that_crosses_nothing_is_left_alone(self):
        stem = road("junction_1_stem0", [(0, 0, 5), (30, 0, 5), (32, 0, 5)], combined_junction=True, source_key="junction:1:stem0")
        through = road("junction_1_through0", [(30, -40, 5), (30, 0, 5), (30, 40, 5)], combined_junction=True)
        roads, report, _m, _d = cp.proof_junction_roads([self.arm, through, stem], [], self.walls, self.settings)
        self.assertEqual((report["blocked"], report["dropped"]), (0, 0))
        self.assertEqual(len(roads), 3)

    def test_through_roads_that_cross_a_wall_are_only_reported(self):
        through = road("junction_1_through0", [(0, 0, 5), (100, 0, 5)], combined_junction=True)
        roads, report, markers, _d = cp.proof_junction_roads([through], [], self.walls, self.settings)
        self.assertEqual(report["through_roads_crossing"], 1)
        self.assertEqual(len(roads), 1)
        self.assertEqual(markers[0]["kind"], "through")

    def test_blocked_extension_falls_back_to_a_clear_straight_one(self):
        base = road("base", [(0, 0, 5), (30, 0, 5)])
        target = road("target", [(30, 10, 5), (30, 60, 5)])
        guided = road("base_ext1", [(30, 0, 5), (60, 0, 5)])           # runs through the wall at x = 50
        straight = road("base_ext1", [(30, 0, 5), (30, 11, 5), (32, 11, 5)])
        roads, report, _m, _d = cp.proof_extensions([base, target, guided], [], self.walls, self.settings, [straight])
        self.assertEqual(report["replaced_by_straight"], 1)
        self.assertEqual(next(r for r in roads if r["id"] == "base_ext1")["collision_proof"], "straight")


class SoftJoinTests(unittest.TestCase):
    def test_shallow_join_eases_onto_the_road_and_runs_on(self):
        settings = cp.ProofSettings(overlap=2.0, blend=10.0, run_on=6.0)
        target = road("main", [(0, 0, 5), (200, 0, 5)])
        # approaches the road at about 30 degrees and ends on it at (100, 0), overlap 2 m past
        ext = road("main_ext0", [(70, -17.3, 5), (85, -8.7, 5), (100, 0, 5), (101.7, 1, 5)])
        roads, report, _m, _d = cp.proof_extensions([target, ext], [], cp.NO_WALLS, settings)
        soft = next(r for r in roads if r["id"] == "main_ext0")
        self.assertEqual(report["softened"], 1)
        self.assertEqual(soft["nodes"][0][:2], [70.0, -17.3])                       # the attached end is unchanged
        self.assertAlmostEqual(soft["nodes"][-1][1], 0.0, places=2)                 # ends on the road centre line
        self.assertGreater(soft["nodes"][-1][0], 100.0 + 5.0)                       # and runs on along it
        end_heading = math.degrees(math.atan2(soft["nodes"][-1][1] - soft["nodes"][-2][1], soft["nodes"][-1][0] - soft["nodes"][-2][0]))
        self.assertLess(abs(end_heading), 5.0)                                      # arrives along the road

    def test_a_t_junction_stays_straight(self):
        settings = cp.ProofSettings(overlap=2.0, blend=10.0, run_on=6.0)
        target = road("main", [(0, 0, 5), (200, 0, 5)])
        ext = road("main_ext0", [(100, -30, 5), (100, -10, 5), (100, 0, 5), (100, 2, 5)])
        roads, report, _m, _d = cp.proof_extensions([target, ext], [], cp.NO_WALLS, settings)
        self.assertEqual(report["softened"], 0)

    def test_a_softened_curve_that_would_touch_a_wall_stays_straight(self):
        settings = cp.ProofSettings(overlap=2.0, blend=10.0, run_on=6.0)
        # a wall parallel to the road, between the curve and the run-on (editor y = -3)
        walls = cp.WallIndex([wall(3.0, 95.0, 3.0, 130.0)])
        target = road("main", [(0, 0, 5), (200, 0, 5)])
        ext = road("main_ext0", [(70, -17.3, 5), (85, -8.7, 5), (100, 0, 5), (101.7, 1, 5)])
        roads, report, _m, _d = cp.proof_extensions([target, ext], [], walls, settings)
        self.assertEqual(report["softened"], 0)


class SafeZoneTests(unittest.TestCase):
    def setUp(self):
        self.walls = cp.WallIndex([WALL])
        self.settings = cp.ProofSettings(overlap=2.0, min_angle=25.0, z_tol=3.0, min_height=1.0, blend=0.0, run_on=6.0,
                                         safe_zone=1.5)

    def test_gap_is_the_distance_to_the_closest_wall_at_the_height(self):
        gap, point = self.walls.gap([53.0, 0.0, 5.0], 10.0)
        self.assertAlmostEqual(gap, 3.0, places=3)
        self.assertAlmostEqual(point[0], 50.0, places=3)
        self.assertEqual(self.walls.gap([53.0, 0.0, 60.0], 10.0)[1], None)       # far above the wall top

    def test_a_piece_that_hugs_a_wall_is_shifted_away_and_keeps_its_ends(self):
        base = road("base", [(50.6, -40, 5), (50.6, -15, 5)])
        target = road("target", [(0, 15, 5), (100, 15, 5)])
        ext = road("base_ext1", [(50.6, y, 5) for y in range(-15, 16, 2)] + [(50.6, 17, 5)])
        roads, report, _m, details = cp.proof_extensions([base, target, ext], [], self.walls, self.settings)
        fixed = next(r for r in roads if r["id"] == "base_ext1")
        self.assertEqual(report["too_close_offset"], 1)
        self.assertEqual(fixed["collision_proof"], "offset")
        self.assertEqual(fixed["nodes"][0][:2], [50.6, -15.0])                        # the attached end does not move
        self.assertLess(cp._deficit(fixed["nodes"], self.walls, self.settings), 0.8 * cp._deficit(ext["nodes"], self.walls, self.settings))
        middle = min(fixed["nodes"], key=lambda p: abs(p[1]))
        self.assertGreater(self.walls.gap(middle, 10.0)[0], 1.4)                      # the middle of the piece is clear
        self.assertEqual(fixed["nodes"][1][:2], [50.6, -13.0])                       # within 4 m of the arm nothing moves
        self.assertEqual(fixed["nodes"][-2][:2], [50.6, 15.0])                       # nor on the road to join
        self.assertEqual(fixed["nodes"][-1][:2], [50.6, 17.0])
        shifts = [p[0] - 50.6 for p in fixed["nodes"]]                                # the shift is on the far side and eases in
        self.assertTrue(all(b >= -1e-6 for b in shifts))
        self.assertTrue(all(abs(b - a) <= 0.15 * 2.01 + 1e-6 for a, b in zip(shifts[:-1], shifts[1:])))
        self.assertEqual(self.walls.crossings(fixed["nodes"], 0.0), [])
        self.assertIn("safe zone", details[0]["action"])

    def test_a_piece_that_keeps_its_distance_is_left_alone(self):
        base = road("base", [(55.0, -40, 5), (55.0, -15, 5)])
        target = road("target", [(0, 15, 5), (100, 15, 5)])
        ext = road("base_ext1", [(55.0, y, 5) for y in range(-15, 16, 2)] + [(55.0, 17, 5)])
        roads, report, _m, _d = cp.proof_extensions([base, target, ext], [], self.walls, self.settings)
        self.assertEqual((report["too_close_offset"], report["too_close_kept"], report["blocked"]), (0, 0, 0))

    def test_safe_zone_off_changes_nothing(self):
        off = cp.ProofSettings(overlap=2.0, blend=0.0, safe_zone=0.0)
        base = road("base", [(50.6, -40, 5), (50.6, -15, 5)])
        target = road("target", [(0, 15, 5), (100, 15, 5)])
        ext = road("base_ext1", [(50.6, y, 5) for y in range(-15, 16, 2)] + [(50.6, 17, 5)])
        roads, report, _m, _d = cp.proof_extensions([base, target, ext], [], self.walls, off)
        self.assertEqual(next(r for r in roads if r["id"] == "base_ext1"), ext)


class IndexTests(unittest.TestCase):
    def test_point_index_finds_the_exact_closest_point(self):
        import random
        rng = random.Random(7)
        points = [[rng.uniform(-300, 300), rng.uniform(-300, 300), 0.0] for _ in range(300)]
        index = cp._PointIndex(points, cell=40.0)
        for _ in range(100):
            q = [rng.uniform(-400, 400), rng.uniform(-400, 400), 0.0]
            expected = min(math.hypot(q[0] - p[0], q[1] - p[1]) for p in points)
            self.assertAlmostEqual(index.nearest(q), expected, places=9)
        self.assertEqual(cp._PointIndex([]).nearest([0, 0, 0]), math.inf)

    def test_connector_index_matches_a_plain_scan_in_the_same_order(self):
        import random
        rng = random.Random(3)
        corridors = []
        for i in range(120):
            x, y = rng.uniform(-100, 100), rng.uniform(-100, 100)
            nodes = [[x + k * 6, y + k * rng.uniform(-3, 3), rng.uniform(0, 3), 8.0] for k in range(4)]
            corridors.append({"source_key": f"segment:{i}", "source_decision": i % 3 != 0, "source_type": 4 if i % 5 == 0 else 1,
                              "nodes": nodes})

        def plain(end, reference):                       # the original scan over every corridor
            out = []
            for c in corridors:
                nodes = c["nodes"]
                if not c["source_decision"] or len(nodes) < 2:
                    continue
                for forward in (True, False):
                    path = [list(map(float, p)) for p in (nodes if forward else nodes[::-1])]
                    if (math.hypot(path[0][0] - end[0], path[0][1] - end[1]) <= cp.START_REACH
                            and abs(path[0][2] - end[2]) <= cp.JOIN_HEIGHT
                            and math.hypot(path[-1][0] - end[0], path[-1][1] - end[1]) > cp.START_REACH):
                        away = math.hypot(path[-1][0] - reference[0], path[-1][1] - reference[1])
                        out.append((0 if int(c["source_type"]) == cp.MEDIAN_TYPE else 1, round(away, 1), c["source_key"], path))
            return sorted(out, key=lambda item: item[:3])

        index = cp.connector_index(corridors)
        found = 0
        for c in corridors:
            for p in (c["nodes"][0], c["nodes"][-1]):
                end = [p[0] + 1.0, p[1] - 1.0, p[2]]
                self.assertEqual(index.paths(end, [0.0, 0.0, 0.0]), plain(end, [0.0, 0.0, 0.0]))
                found += len(plain(end, [0.0, 0.0, 0.0]))
        self.assertGreater(found, 20)


if __name__ == "__main__":
    unittest.main()
