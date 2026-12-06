# NFS attribute bins: direct reader roadmap

Goal: the tools read the game's own attribute bins (`attributes.bin`, `fe_attrib.bin`, `gameplay.bin`, ...) instead of the
exported Carbon_vault yml, the same way `L5RA.BUN` is already read from the file. Read-only: no packing, no writing
(Attribulator keeps editing). Reference: NFSTools/VaultLib branch `dev` (commit `ef995ba`, pinned in
`common/nfs_vlt_types_data.py`) and NFSTools/Attribulator branch `develop`.

## Where it stands (2026-12-05)

| Piece | File | State |
|---|---|---|
| Reader (pack, chunks, pointer fix-ups, database/class/collection exports, parents) | `common/nfs_vlt.py` | Carbon PC: 192 vaults, 80 classes, 10,180 collections, 0 read errors |
| Type tables generated from VaultLib | `common/gen_vlt_types.py` -> `common/nfs_vlt_types_data.py` | enums, structs, mapped primitives of Speed + 5 games; rerun when VaultLib dev changes |
| Game profiles | `PROFILES` in `nfs_vlt.py` | CARBON tested; MOSTWANTED (legacy layout, 64-bit StringKey), PROSTREET, UNDERCOVER planted, untested (no files yet) |
| First consumer | `gameplay/race_scan.py <GLOBAL folder>` | reads the bins directly; races.tsv, race_objects.tsv, race_barriers.tsv, barrier_groups.tsv are byte-identical to the ones made from the vault export |
| Traffic node editor | `viewers/traffic_node_editor.py` | "Race routes" group: "Game folder" + "Race scan folder" + "Write race route order"; with L5RA.BUN and the bins all five race files are identical to the vault-based ones |
| Tests | `tests/test_nfs_vlt.py` | unit tests always; real-bin checks when `NFS_VLT_TEST_DIR` points at the Carbon bins |

API: `nfs_vlt.load_game(folder, "CARBON")` -> `Database` with `find(class, name)`, `collections(class)`,
`Collection.get(field)` (follows the parent chain), `records("gameplay")` (vault-export shaped, for old consumers),
`report()` (counts, unknown types, read errors).

## Gaps (the report lists them, nothing is skipped silently)

Carbon bins, as of today:

1. **Types kept as `Raw` bytes** (C# classes with their own Read code, not ported yet): `TireEffectRecord` 335 values,
   `ControllerDataRecord` 313, `UpgradeSpecs` 291, `JunkmanMod` 54, `TrafficPatternRecord` 37, `AICollisionReactionRecord` 24,
   `CopCountRecord` 24, `GMapRegionInfo` 22, `CollisionStream` 7. The generator marks 27 classes of Carbon + Speed as
   manual; only `GCollectionKey` and `EffectLinkageRecord` are ported by hand (`HAND` in `nfs_vlt.py`).
2. **Enum values missing in the VaultLib tables** (kept as numbers): `STICH_COLLISION_TYPE` 605 (values 283.. and 551..),
   `GMapCurveRef.GMapCurveRefFlags` 89 (value 0), `SPCHType_1_EventID` 55, `eMenuSoundTriggers` 36, `eRewardCard*` and
   `GRace::Type` a few. -1 is read as the signed "none"; flag combinations are joined with `|`.
3. **40 types the bins declare but no field uses yet** have no reader (`EA::Reflection::Double/Char/KeyValueAttrib`,
   `Attrib::Types::Quaternion/Symbol/ShaderColour`, `Attrib::Key`, `Attrib::Definition`, several `*Strategy` enums...).
   They show up in the report the moment a bin uses them.
4. **Names**: 132 of 10,180 collections (`nis_trigger_pip_ucap` 25, `rewardcard` 22, `light_flares_cg` 17, `acceltrans` 14,
   `fecameras` 13, ...) and 10 field names (`speechtune`) are not in `hashes_main.txt` and stay `0xHASH`. Class names: all resolved.
5. **Static class data** (modern layout, `static_size`): not read. Carbon has none in these bins; ProStreet/Undercover may.
6. **Not compared against a vault export**: the vault was not at hand, so the check was the race tools' TSVs (4 of 4
   identical). A full field-by-field compare against `Carbon_vault` is still open (`compare` tool below).
7. **Not covered**: big-endian builds (Xbox 360 / PS3), 64-bit keys (World), writing.

## Steps

1. **Compare tool** (`common/nfs_vlt_compare.py`): every collection/parent/field of the bins against an exported vault in
   key space, so name coverage cannot hide a mismatch. Needs `Carbon_vault.zip` again.
2. **Port the manual classes** on demand, starting with the 9 above; each one is a few `Read` lines in VaultLib.
3. **Switch the other Carbon consumers** one at a time, each with its old output as the acceptance test:
   `extract_emitters.py` / `build_beamng_particles.py` (emitter yml), TrackPathZone and flare tools (`light_flares_cg`),
   `race_builder.py` inputs, material/texture dictionaries that read vault classes.
4. ~~Editor integration~~ done (patch 15): the Exporter tab of the traffic node editor has a "Game folder" box in "Race routes"; "Write race route order" reads the races from the bins, writes the race scan files and the route order.
5. **Most Wanted** (legacy layout, `StringKey` 64-bit): needs the three PC bins to test; the legacy class/collection
   parsing is already written from VaultLib's `LegacyBase`.
6. **ProStreet / Undercover**: needs `cars_vault.bin` too; run `report()`, port what it lists, check static data.
7. **Carbon on other platforms (optional)**: byte order switch in `_Reader`, pack header and chunk ids; the generated
   structs already carry the layout needed.
8. **Names**: grow `hashes_main.txt`; the report gives the unresolved list to work from.

## Shared UI layer (separate track, not started)

Tk tools overfill their panels and ignore resizing. `common/tk_ui.py` should hold the fix once:
a scroll panel that updates its scroll region and handles the wheel, groups that stretch with the window with wrapping
text, a toolbar that wraps, collapsible groups, resizable split panes and a sensible minimum window size. First target
is the Exporter tab of the traffic node editor, then the other viewers. Stay on Tk/ttk so existing tools keep working.

## Rules

- Same output first: a switched tool must reproduce its old files byte-for-byte before it changes anything.
- Gaps are listed, never skipped: unknown types stay `Raw`, unknown enum values stay numbers, read errors go to the report.
- Pin the VaultLib commit when regenerating the type tables.
