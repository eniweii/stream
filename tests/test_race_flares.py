"""Race preview flares (time bonus checkpoints only) and the record fields both race loaders attach (LocalizationTag)."""
import importlib.util
import pathlib
import sys
import unittest

import _paths  # noqa: F401

sys.path.insert(0, str(pathlib.Path(_paths.ROOT) / "stream/modules/world"))
import race_preview  # noqa: E402


def gate(parent, **more):
    o = dict(parent_class=parent, particle_effect="fxgame_flare_blue", x="100", y="200", z="30", flare_spacing="8", fwd_x="0", fwd_y="1")
    o.update(more)
    return o


class Flares(unittest.TestCase):
    def test_one_flare_each_side_of_the_centre_across_the_road(self):
        got = race_preview.flare_placements([gate("time_bonus_checkpoint")], lambda n: n)
        self.assertEqual([g[0] for g in got], ["fxgame_flare_blue"] * 2)
        self.assertEqual(sorted(g[1] for g in got), [(92.0, 200.0, 30.0), (108.0, 200.0, 30.0)])

    def test_finish_lines_with_the_effect_have_flares_and_gates_without_have_none(self):
        self.assertEqual(len(race_preview.flare_placements([gate("finishline", particle_effect="fxgame_flare_red")], str)), 2)
        self.assertEqual(race_preview.flare_placements([gate("checkpoint", particle_effect=""), gate("time_bonus_checkpoint", flare_spacing="")], str), [])


class SpeedTraps(unittest.TestCase):
    objects = [dict(role="start", x="0", y="0", z="0"), dict(role="checkpoint", x="1", y="2", z="3"), dict(role="finish", x="4", y="5", z="6")]

    def test_the_race_records_trap_list_wins(self):
        race = dict(type="speedtraprace", fields={"SpeedTraps": [{"CollectionKey": "speedtraps/a"}]})
        got, source = race_preview.speed_traps(race, self.objects, {"speedtraps/a": (7.0, 8.0, 9.0)})
        self.assertEqual(got, [(7.0, 8.0, 9.0)])
        self.assertIn("trap list", source)

    def test_else_a_speed_trap_race_has_them_at_its_checkpoints(self):
        got, source = race_preview.speed_traps(dict(type="speedtraprace", fields={}), self.objects, {})
        self.assertEqual(got, [(1.0, 2.0, 3.0), (4.0, 5.0, 6.0)])
        self.assertEqual(race_preview.speed_traps(dict(type="circuit", fields={}), self.objects, {})[0], [])


class Fields(unittest.TestCase):
    def test_record_fields_are_attached_and_give_the_track_label(self):
        class Scan:
            @staticmethod
            def race_fields(_vault):
                return {"race_bin_casino/5_4_1": {"LocalizationTag": 55}}
        races = [dict(race="race_bin_casino/5_4_1")]
        race_preview.attach_fields(Scan, None, races)
        self.assertEqual(race_preview.track_labels(races[0])[0], "TRACK_NAME_055")


if __name__ == "__main__":
    unittest.main()
