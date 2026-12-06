"""Race builder: the corner markers become invisible route nodes between the checkpoints, in the order of the route file."""
import _paths  # noqa: F401
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "beamng" / "races"))

import race_builder as rb


def row(role, name, order, x, y, rotation="0", dim_y=""):
    return {"race": "race_bin_test/1_1_1", "order": str(order), "role": role, "name": name,
            "collection": "race_bin_test/1_1_1/" + name, "parent_class": role, "x": str(x), "y": str(y), "z": "10",
            "rotation_deg": rotation, "dim_x": "1" if dim_y else "", "dim_y": dim_y, "dim_z": "40" if dim_y else "",
            "time_bonus": "", "particle_effect": "", "flare_spacing": ""}


OBJS = [row("start", "startgrid", 1, 0, 0), row("checkpoint", "checkpoint01", 2, 100, 0, dim_y="40"),
        row("checkpoint", "checkpoint02", 3, 10, 5, dim_y="40"), row("corner", "corner1", 4, 50, 20),
        row("corner", "corner2", 5, 120, 30), row("finish", "finishline", 6, 200, 0, dim_y="40")]
# the route goes start, corner 1, checkpoint 1, corner 2, checkpoint 2 (which sits beside the start), finish
ORDER = [("start", "startgrid"), ("corner", "corner1"), ("checkpoint", "checkpoint01"), ("corner", "corner2"),
         ("checkpoint", "checkpoint02"), ("finish", "finishline")]


class CornerRouteTests(unittest.TestCase):
    def names(self, path):
        return [n["name"] for n in path["pathnodes"]]

    def test_without_a_route_file_nothing_changes(self):
        path, source, skipped = rb.build_path("race_bin_test/1_1_1", "p2p", OBJS, 1, 0)
        self.assertEqual(self.names(path), ["Start", "Checkpoint 01", "Checkpoint 02", "Finish"])
        self.assertEqual(skipped["corner"], 2)

    def test_corners_become_invisible_nodes_in_route_order(self):
        path, source, skipped = rb.build_path("race_bin_test/1_1_1", "p2p", OBJS, 1, 0, ORDER)
        self.assertEqual(self.names(path), ["Start", "Corner 01", "Checkpoint 01", "Corner 02", "Checkpoint 02", "Finish"])
        corners = [n for n in path["pathnodes"] if n["name"].startswith("Corner")]
        self.assertTrue(all(not n["visible"] and n["radius"] == rb.CORNER_RADIUS for n in corners))
        self.assertTrue(all(n["visible"] for n in path["pathnodes"] if not n["name"].startswith("Corner")))
        self.assertEqual(skipped["corner"], 0)
        self.assertEqual(len(path["segments"]), 5)
        self.assertEqual(path["endNode"], path["pathnodes"][-1]["oldId"])

    def test_checkpoints_keep_their_numbers_and_the_finish_stays_last(self):
        path, source, _ = rb.build_path("race_bin_test/1_1_1", "p2p", OBJS, 1, 0, ORDER)
        self.assertEqual([n["name"] for n in path["pathnodes"] if n["name"].startswith("Checkpoint")], ["Checkpoint 01", "Checkpoint 02"])
        self.assertEqual(source["nodes"][-1]["name"], "Finish")
        self.assertIn("invisible route nodes", source["notes"])

    def test_a_circuit_starts_at_the_lap_line_and_has_no_finish_node(self):
        order = [("start", "startgrid")] + ORDER[1:-1] + [("finish", "finishline")]
        path, _, _ = rb.build_path("race_bin_test/1_1_1", "circuit", OBJS, 3, 0, order)
        self.assertEqual(self.names(path)[0], "Lap line")
        self.assertEqual(self.names(path)[1:], ["Corner 01", "Checkpoint 01", "Corner 02", "Checkpoint 02"])
        self.assertTrue(path["classification"]["closed"])
        self.assertEqual(len(path["segments"]), 5)           # closed: the last node joins the lap line again

    def test_a_route_file_that_misses_a_checkpoint_is_ignored(self):
        order = [o for o in ORDER if o[1] != "checkpoint02"]
        path, _, skipped = rb.build_path("race_bin_test/1_1_1", "p2p", OBJS, 1, 0, order)
        self.assertEqual(self.names(path), ["Start", "Checkpoint 01", "Checkpoint 02", "Finish"])
        self.assertEqual(skipped["corner"], 2)

    def test_the_route_file_is_read_in_sequence_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "route.tsv"
            f.write_text("race\tseq\trole\tname\tx\ty\tz\nr1\t10\tfinish\tfinishline\t0\t0\t0\nr1\t2\tcheckpoint\tcheckpoint01\t0\t0\t0\n"
                         "r1\t0\tstart\tstartgrid\t0\t0\t0\n", encoding="utf-8")
            self.assertEqual(rb.read_route_orders(f), {"r1": [("start", "startgrid"), ("checkpoint", "checkpoint01"), ("finish", "finishline")]})


if __name__ == "__main__":
    unittest.main()
