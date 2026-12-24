#!/usr/bin/env python3
"""
event_markers.py - where the game puts its event markers, and which particle effect each one gets, as a TSV middle file.

Three kinds of marker, all gameplay records with a Position:
  engage      engage_triggers/<bin>/engage/engage_<race>   (template engagetrigger)   Position, Radius, TargetActivity = the race
  carlot      menu_gate_carlot/<gate>                      (template zone_carlot)      Position, Radius, AreaName, BinIndex
  safehouse   menu_gate_safehouse/<gate>                   (template not seen yet)     Position, Radius, AreaName, BinIndex
The records' own ParticleEffect is empty, so the effect group comes from the template (the game picks it by icon type in code, see exe_icon_table.py): for an engage trigger the
template of the race it starts (circuit, p2p, ...), for a gate its own template. The tables below are the whole mapping, edit them here; a template with
no entry is listed in the report instead of guessed. Mods that add events or gates are picked up through the same templates.

Usage:
    python stream/modules/races/event_markers.py <GLOBAL folder with attributes.bin, fe_attrib.bin, gameplay.bin>
    python stream/modules/races/event_markers.py <vault folder>      (the folder that contains exported/)
    python stream/modules/races/event_markers.py <folder> --out E:/somewhere
Default output: outputs/event_markers/

Output:
  event_markers.tsv   one row per marker: kind, name, target (race or gate), template, x, y, z, radius, effect, free_roam, note
  event_markers_report.txt  counts per kind and effect, unmapped templates, mapped effects missing from emitterdata, positioned
                      templates that are not markers (candidates for other marker kinds)
"""
# stream bootstrap: make the shared library folders importable
import pathlib as _pl, sys as _sys
_sys.path[:0] = [str(_pl.Path(__file__).resolve().parents[3] / _d) for _d in ['common', 'region', 'scenery', 'solids_materials', 'gameplay', 'stream/modules/emitters', 'stream/modules/flares', 'stream/modules/lights', 'stream/modules/materials', 'stream/modules/probes', 'stream/modules/races', 'stream/modules/roads', 'stream/modules/sections', 'stream/modules/texture_anim', 'stream/modules/viewers', 'stream/modules/world_anim', 'stream/modules/zones']]

import argparse
from collections import Counter, defaultdict

from nfs_outputs import out_dir
from race_scan import Vault, find_gameplay_dir, has_game_files, vec, write_tsv

# marker kind -> (record name prefix, template names that make a record of that kind; None = any template under the prefix)
KINDS = {
    "engage": ("engage_triggers/", ("engagetrigger",)),
    "carlot": ("menu_gate_carlot/", None),
    "safehouse": ("menu_gate_safehouse/", None),
}

# race template -> (effect group, note). The groups are the particle groups of the game's own icon table (exe_icon_table.py; each holds the
# icon, the star background and two ring layers). Effect "" = no marker; the note says why. A note "guess" marks a pairing that is not confirmed.
RACE_EFFECT = {
    "circuit": ("fxgame_icongrp_circuit", ""),
    "p2p": ("fxgame_icongrp_sprint", ""),
    "tollboothrace": ("fxgame_icongrp_tollb", ""),
    "speedtraprace": ("fxgame_icongrp_speedt", ""),
    "driftrace": ("fxgame_icongrp_drift", ""),
    "drag": ("fxgame_icongrp_drag", ""),
    "pursuitknockout": ("fxgame_icongrp_lapk", "guess"),
    "pursuittag": ("fxgame_icongrp_lapk", "guess"),
    "challengerace_cops_destroyed": ("fxgame_icongrp_rivalr", "guess"),
    "challengerace_pursuit_length": ("fxgame_icongrp_rivalr", "guess"),
    "challengerace_pursuit_evasion_time": ("fxgame_icongrp_rivalr", "guess"),
    "canyon": ("", "canyon: no free roam marker"),
    "canyonsprint": ("", "canyon: no free roam marker"),
    "canyondrift": ("", "canyon: no free roam marker"),
}
BOSS_EFFECT = "fxgame_icongrp_rivalr"   # a race with BossRace set shows this marker (white star) whatever its type
# gate template -> (effect group, note)
GATE_EFFECT = {
    "zone_carlot": ("fxgame_icongrp_lot", ""),
    "zone_safehouse": ("fxgame_icongrp_safe", ""),
}
MAX_PARENT_DEPTH = 40


def chain(vault, rec):
    """Template names of a record: its own template first, then up the parent chain."""
    out = []
    while rec is not None and len(out) < MAX_PARENT_DEPTH:
        parent = rec.get("ParentName")
        if not parent:
            break
        out.append(parent)
        rec = vault.by_name.get(parent)
    return out


def first_match(names, table):
    for n in names:
        if n in table:
            return n
    return None


def scan(vault, out, log, effect_names=None):
    """Writes event_markers.tsv and the report into out (nothing when out is None); returns the row list."""
    rows, unmapped = [], Counter()
    other = defaultdict(int)
    kind_counter, effect_counter = Counter(), Counter()
    warn = []
    for folder, rec in vault.records:
        name = rec.get("Name") or ""
        pos = vec(vault.resolve(rec, "Position")[0])
        if pos[0] is None:
            continue
        templates = chain(vault, rec)
        kind = None
        for k, (prefix, wanted) in KINDS.items():
            if name.startswith(prefix) and (wanted is None or any(t in wanted for t in templates)) and not name.endswith("/respawn"):
                kind = k
        if kind is None:
            if not name.endswith("/respawn"):
                other[templates[0] if templates else "(no template)"] += 1
            continue
        radius = vault.resolve(rec, "Radius")[0]
        if kind == "engage":
            target = (vault.resolve(rec, "TargetActivity")[0] or {}).get("CollectionKey", "")
            race = vault.by_name.get(target)
            race_templates = chain(vault, race) if race else []
            template = race_templates[0] if race_templates else ""
            key = first_match(race_templates, RACE_EFFECT)
            effect, note = RACE_EFFECT[key] if key else ("", "")
            if effect and race and vault.resolve(race, "BossRace")[0]:
                effect, note = BOSS_EFFECT, "boss"
            if not race:
                warn.append("%s: target %r is not in the vault" % (name, target))
            if not key:
                unmapped["race template %s (%s)" % (template or "?", target or "no target")] += 1
                note = "no mapping"
        else:
            target = name.rsplit("/", 1)[-1]
            template = templates[0]
            key = first_match(templates, GATE_EFFECT)
            effect, note = GATE_EFFECT[key] if key else ("", "no mapping")
            if not key:
                unmapped["gate template %s" % template] += 1
        own = vault.resolve(rec, "ParticleEffect")[0]
        if own:
            warn.append("%s has its own ParticleEffect %r; the template mapping is not used for it" % (name, own))
            effect, note = own, "record"
        free_roam = 0 if (note.startswith("canyon") or not effect) else 1
        if effect and effect_names is not None and effect not in effect_names:
            warn.append("%s: effect group %s is not in the bins" % (name, effect))
        kind_counter[kind] += 1
        effect_counter[effect or "(none)"] += 1
        rows.append([kind, name, target, template, pos[0], pos[1], pos[2], radius, effect, free_roam, note])
    rows.sort(key=lambda r: (r[0], r[1]))

    lines = ["event_markers report", "====================",
             "markers: %d" % len(rows)]
    lines += ["  %s: %d" % (k, v) for k, v in sorted(kind_counter.items())]
    lines += ["", "effect: markers"] + ["  %s: %d" % (k, v) for k, v in sorted(effect_counter.items())]
    guesses = Counter((r[3], r[8]) for r in rows if r[10] == "guess")
    if guesses:
        lines += ["", "template -> effect pairs that are guesses (check in game):"] + ["  %s -> %s: %d" % (t, e, n) for (t, e), n in sorted(guesses.items())]
    if unmapped:
        lines += ["", "no mapping (edit RACE_EFFECT / GATE_EFFECT):"] + ["  %s: %d" % (k, v) for k, v in sorted(unmapped.items())]
    if other:
        lines += ["", "records with a Position that are not event markers (template: count):"] + ["  %s: %d" % (k, v) for k, v in sorted(other.items(), key=lambda kv: -kv[1])[:40]]
    if warn:
        lines += ["", "warnings:"] + ["  " + w for w in warn[:200]]
        if len(warn) > 200:
            lines.append("  ... %d more" % (len(warn) - 200))
    if out is not None:
        write_tsv(out / "event_markers.tsv", ["kind", "name", "target", "template", "x", "y", "z", "radius", "effect", "free_roam", "note"], rows)
        (out / "event_markers_report.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    log("\n".join(lines[:16]))
    return rows


def effect_group_names(folder):
    """Names of the emitter groups in the game's bins (None when they cannot be read)."""
    try:
        import nfs_vlt
        db = nfs_vlt.load_game(folder, "CARBON")
        return set(c.name for c in db.collections("emittergroup"))
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser(description="Carbon event markers (race engage triggers, car lot and safehouse gates) with their particle effect, to TSV.")
    ap.add_argument("vault", help="the game's GLOBAL folder (attributes.bin, fe_attrib.bin, gameplay.bin), or the vault folder that contains exported/")
    ap.add_argument("--out", help="output folder (default outputs/event_markers/)")
    args = ap.parse_args()
    names = None
    if has_game_files(args.vault):
        vault, names = Vault.from_game_files(args.vault), effect_group_names(args.vault)
    else:
        vault = Vault(find_gameplay_dir(args.vault))
    out = _pl.Path(args.out) if args.out else out_dir("event_markers")
    scan(vault, out, print, names)
    print("written to %s" % out)


if __name__ == "__main__":
    main()
