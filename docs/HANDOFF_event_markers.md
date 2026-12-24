# Handoff: event markers and race flares (Carbon) in the stream World tab

Goal: VISUALIZE the game data in the stream app. Nothing goes to BeamNG until the visualization is right.
Stream patches are one per item, `stream_##_patchname.patch`, each on top of the previous one. He applies and tests locally; tkinter and wgpu are
not in the sandbox, so UI and GPU code is untested there. Items 64-73 are applied and run. **74 is delivered, not yet applied or run.** Next item: 75.
Scratch scripts for the next session: `agents/claude/event_markers/` (tests, patch maker, hash probe, exe table, TSV summary).

## What works (seen in his screenshots)
- Marker positions from the vault: races `engage_triggers/*/engage/engage_*` (TargetActivity = race, Radius 25), car lots `menu_gate_carlot/*`,
  safehouses `menu_gate_safehouse/*` (Radius 5). 78 markers. Canyons have no free roam marker; `engage_5_war` has no target.
- The effect is a whole emitter group picked by icon type in code (exe table `GIcon::kEffectInfo`, file offset 0x660fdc of NFSC.exe, 17 records
  {type, model hash 0, particle hash = vlt_hash of the group name}). 1 sprint, 2 circuit, 3-4 drift, 5 drag, 6 lapk, 7 tollb, 8 speedt, 9 rivalr,
  10 safe, 11 lot, 12 chop, 13 hidecar, 15 speedt, 16 `fxgame_speedcam` (names `fxgame_icongrp_*`). `event_markers.py` maps templates to them.
- Each group: icon sprite, `iconbg` star sprite, `geo1`/`geo2` emitted geometry. `GeometryEmission.mEnum` = bin_hash of the solid name in
  GLOBALB (`FX_MARKER_RING_TFK` = blue, ..._YELLOW, ..._ORANGE); Attribulina shows it as `EmittedGeo_<solid>`.
- Star, icon and small flat rings draw. 2D and 3D race windows share `race_list.py` / `race_list_widget.py`.

## Item 73
- Track names in the World tab: `load_races` did not attach `race["fields"]`; both loaders now use `race_preview.attach_fields`
  (LocalizationTag 55 -> TRACK_NAME_055 "BLACKWELL ROAD").
- Rings: drawn at the solid's own size x particle size (was normalised to diameter 1, far too small), textured (subdivided, sampled per corner),
  spinning (`TURNS_PER_SECOND` 0.5, `ALPHA_GAIN` 3: both estimates), upright for an XZ / YZ `AxisConstraint`.
- Race preview flares: TIME BONUS checkpoints only, two per gate at +/- `FlareSpacing` across the direction of travel (his rule: 4 m a lane).
  Extra emitter placements are named sets now (`engine.world_markers(list, owner, name)`: "markers", "race").
- `exe_icon_table` also writes `exe_icon_emitters.tsv` (every field of every emitter in the icon groups).

## Seen after 73
Rings and star look close (rings a bit large). Missing: vertically rotating arcs above the star. Flare base cog (`DEBRIS_GEOMETRY_FLARERING_00`,
constraint YZ) stood upright and spun: wrong. Flare particles (`emfire_flareflame2sm`: `RenderLinked` true, NumParticles 8, Life 0.75, Speed 0,
Size 0.5/0.75/0.5) are ribbons in the game. Search by track name found nothing.

## Item 74
- Emitted solids lie flat as modelled (no axis-constraint turn); only `FX_MARKER_RING_*` spin, at `RING_SCALE` 0.8. The cog is textured and still.
- `RenderLinked` layers draw as ribbons (`world_geometry.ribbons`: per placement, particles by age, camera facing strip with soft edges, overlay
  layer "emitted geometry": untextured, alpha blend, not additive). This applies to every RenderLinked emitter in the world, not only flares.
  Falls back to sprites with under 2 particles or when the sprite budget cut the layer.
- Race preview: flares on every object with effect + FlareSpacing (time bonus blue AND finish red). Speed cameras (`fxgame_speedcam`): positions
  from a race record field named *trap* if any, else (speedtraprace only) its checkpoints and finish. Which of the two it used is in the race report.
- Find box matches the in-game track name too.

## Open (start here)
1. Check 74 in game comparison: ribbons (shape, brightness; the real renderer may need a textured additive pipeline in the sprite shader), cog
   orientation (if a gate runs diagonally it may need the gate's yaw), speed camera positions, ring size.
2. Vertical orbiting arcs: the status line shows all marker ring layers as XY_AXIS, so the constraint does not explain them. Run
   `exe_icon_table` and send `outputs/exe_icon_table/exe_icon_emitters.tsv`: compare geo1 with geo2 (rotation fields, InitialAngleRange,
   velocity, RenderLinked). Do not guess.
3. Markers not done: chop shop, hidecar, pursuit breakers, quick race canyon markers (`race_bin_quickrace/*/markerNN`).
4. Guesses: pursuit race types -> lapk, challenge races -> rivalr. The "Event markers" ring box is redundant and can go.
5. BeamNG port only after the visualization is accepted.

## Code map
- `stream/modules/races/`: `event_markers.py`, `exe_icon_table.py`, `race_scan.py`
- `stream/modules/world/`: `event_marker_layer.py`, `race_preview.py` (`flare_placements`, `attach_fields`), `stream_view.py` (jobs "markers", "race")
- `common/gfx/`: `world_geometry.py` (emitted solids), `world_sprites.py` (particles, `extra_sets`), `world_effects.py` (groups, `LazyTextures`),
  `engine.py`, `world_session.py` (status `geometry_note`)
- Reference: github.com/dbalatoni13/nfsmw (Most Wanted decomp).
