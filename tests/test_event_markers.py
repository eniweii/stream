"""Event markers: engage triggers take the effect of their race's template, gates of their own template; canyons have no free roam marker."""
import importlib.util
import pathlib
import tempfile
import unittest

import _paths  # noqa: F401

spec = importlib.util.spec_from_file_location("event_markers", pathlib.Path(_paths.ROOT) / "stream/modules/races/event_markers.py")
em = importlib.util.module_from_spec(spec)
spec.loader.exec_module(em)
from race_scan import Vault


def rec(name, parent, **data):
    return ("x", {"Name": name, "ParentName": parent, "Data": data})


def pos(x, y, z):
    return {"X": x, "Y": y, "Z": z}


RECORDS = [
    rec("race_bin_casino/5_1_1", "circuit"),
    rec("race_bin_santafe/3_3_2", "canyonsprint"),
    rec("race_bin_x/9_9_9", "lapknockout"),
    rec("race_bin_c/1_1_1", "challengerace_cops_destroyed"),
    rec("engage_triggers/race_bin_c/engage/engage_1_1_1", "engagetrigger", Position=pos(2, 2, 2), Radius=25.0, TargetActivity={"CollectionKey": "race_bin_c/1_1_1"}),
    rec("engage_triggers/race_bin_casino/engage", "engage"),
    rec("engage_triggers/race_bin_casino/engage/engage_5_1_1", "engagetrigger", Position=pos(1, 2, 3), Radius=25.0, TargetActivity={"CollectionKey": "race_bin_casino/5_1_1"}),
    rec("engage_triggers/race_bin_santafe/engage/engage_3_3_2", "engagetrigger", Position=pos(4, 5, 6), Radius=25.0, TargetActivity={"CollectionKey": "race_bin_santafe/3_3_2"}),
    rec("engage_triggers/race_bin_x/engage/engage_9_9_9", "engagetrigger", Position=pos(7, 8, 9), TargetActivity={"CollectionKey": "race_bin_x/9_9_9"}),
    rec("menu_gate_carlot/carlot_exotic", "zone_carlot", Position=pos(1190, 254.5, 39.62), Radius=5.0, AreaName="exotic"),
    rec("menu_gate_carlot/carlot_exotic/respawn", "respawn_marker", Position=pos(1, 1, 1)),
    rec("menu_gate_safehouse", "menu_gate"),
    rec("menu_gate_safehouse/safehouse_muscle", "zone_safehouse", Position=pos(10, 20, 30), Radius=5.0),
    rec("area_casino/mazda_carlot", "area", Position=pos(0, 0, 0)),
]


class EventMarkerTests(unittest.TestCase):
    def setUp(self):
        self.out = pathlib.Path(tempfile.mkdtemp())
        self.rows = em.scan(Vault(records=RECORDS), self.out, lambda *_: None, effect_names={"fxgame_icongrp_circuit", "fxgame_icongrp_lot"})
        self.by = {r[1].rsplit("/", 1)[-1]: r for r in self.rows}

    def test_engage_trigger_takes_the_effect_of_the_race_template(self):
        r = self.by["engage_5_1_1"]
        self.assertEqual((r[0], r[2], r[3], r[8], r[9]), ("engage", "race_bin_casino/5_1_1", "circuit", "fxgame_icongrp_circuit", 1))
        self.assertEqual((r[4], r[5], r[6], r[7]), (1, 2, 3, 25.0))

    def test_a_boss_race_takes_the_boss_marker(self):
        records = [rec("race_bin_b/2_1_1", "circuit", BossRace=True),
                   rec("engage_triggers/race_bin_b/engage/engage_2_1_1", "engagetrigger", Position=pos(0, 0, 0),
                       TargetActivity={"CollectionKey": "race_bin_b/2_1_1"})]
        row = em.scan(Vault(records=records), None, lambda *_: None)[0]
        self.assertEqual((row[3], row[8], row[10]), ("circuit", em.BOSS_EFFECT, "boss"))

    def test_canyon_has_no_free_roam_marker(self):
        r = self.by["engage_3_3_2"]
        self.assertEqual((r[8], r[9]), ("", 0))

    def test_gate_effect_and_respawn_and_groups_skipped(self):
        self.assertEqual(self.by["carlot_exotic"][8], "fxgame_icongrp_lot")
        self.assertEqual(len(self.rows), 6)
        self.assertNotIn("respawn", self.by)

    def test_report_lists_unmapped_guesses_and_missing_effects(self):
        text = (self.out / "event_markers_report.txt").read_text(encoding="utf-8")
        self.assertIn("race template lapknockout", text)
        self.assertIn("effect group fxgame_icongrp_safe is not in the bins", text)
        self.assertIn("challengerace_cops_destroyed -> fxgame_icongrp_rivalr", text)
        self.assertIn("area: 1", text)
        self.assertTrue((self.out / "event_markers.tsv").is_file())


if __name__ == "__main__":
    unittest.main()
