"""The race list both race windows share: type and find filter, titles with resolved names, languages."""
import importlib.util
import pathlib
import sys
import unittest

import _paths  # noqa: F401

sys.path.insert(0, str(pathlib.Path(_paths.ROOT) / "stream/modules/world"))

spec = importlib.util.spec_from_file_location("race_list", pathlib.Path(_paths.ROOT) / "stream/modules/world/race_list.py")
race_list = importlib.util.module_from_spec(spec)
spec.loader.exec_module(race_list)

RACES = [
    dict(race="race_bin_casino/5_1_1", type="circuit", region="casino"),
    dict(race="race_bin_casino/5_2_2", type="tollboothrace", region="casino"),
    dict(race="race_bin_santafe/3_3_2", type="canyon", region="canyon"),
]


class RaceListTests(unittest.TestCase):
    def test_types_are_all_and_the_sorted_set(self):
        self.assertEqual(race_list.race_types(RACES), ["all", "canyon", "circuit", "tollboothrace"])

    def test_filter_by_type_and_find(self):
        self.assertEqual(len(race_list.filter_races(RACES)), 3)
        self.assertEqual([r["race"] for r in race_list.filter_races(RACES, "circuit")], ["race_bin_casino/5_1_1"])
        self.assertEqual([r["race"] for r in race_list.filter_races(RACES, "all", "SANTA")], ["race_bin_santafe/3_3_2"])
        self.assertEqual(race_list.filter_races(RACES, "circuit", "santafe"), [])

    def test_title_is_the_id_or_the_resolved_name_with_the_id(self):
        real = race_list.race_preview.display_name
        race_list.race_preview.display_name = lambda race, strings: ("SAVANNAH STREET", "label", 1) if strings else (None, "label", 1)
        try:
            self.assertEqual(race_list.race_title(RACES[0]), "race_bin_casino/5_1_1")
            self.assertEqual(race_list.race_title(RACES[0], {1: "x"}, True), "SAVANNAH STREET  [5_1_1]")
            self.assertEqual(race_list.race_title(RACES[0], {}, True), "race_bin_casino/5_1_1")      # no string: the id
            self.assertEqual(race_list.race_line(RACES[1]), "race_bin_casino/5_2_2   tollboothrace   casino")
        finally:
            race_list.race_preview.display_name = real

    def test_find_matches_the_track_name_before_a_race_is_built(self):
        real = race_list.race_preview.display_name
        race_list.race_preview.display_name = lambda race, strings: ("BLACKWELL ROAD" if "5_1_1" in race["race"] else None, "label", 1)
        try:
            got = race_list.filter_races(RACES, "all", "blackwell", {1: "x"})
            self.assertEqual([r["race"] for r in got], ["race_bin_casino/5_1_1"])
            self.assertEqual(race_list.filter_races(RACES, "all", "blackwell"), [])      # no strings: ids only
        finally:
            race_list.race_preview.display_name = real

    def test_languages(self):
        self.assertEqual(race_list.languages({}), ["English"])
        self.assertEqual(race_list.languages({"French": {}, "English": {}}), ["English", "French"])
        self.assertEqual(race_list.pick_language("German", ["English", "French"]), "English")
        self.assertEqual(race_list.pick_language("French", ["English", "French"]), "French")
        self.assertEqual(race_list.pick_language("German", ["French", "Spanish"]), "French")


if __name__ == "__main__":
    unittest.main()
