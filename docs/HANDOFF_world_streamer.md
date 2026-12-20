# Handoff: the streamed world in `stream` (after patch 32)

Start here in a new conversation. Ask which patch is applied before basing anything on it. Rules that hold: patches, no file
deletions in them, concise answers, screenshots as PNG, C# only compiles on the owner's machine.

## What exists
| Part | Where |
|---|---|
| Section table (0x34110), zone and visible-list rules | common/tracks/streaming.py |
| Section decode (models, textures, placements, effect records) | common/gfx/world_data.py, common/tracks/effects.py |
| GPU world: instancing, per-section render bundles | common/gfx/world_gpu.py, world_session.py |
| Game shaders: D3D9 bytecode to WGSL, built with dx9dec | common/shaders/ |
| Flares, emitters, light packs | common/gfx/world_effects.py, world_sprites.py |
| World tab, "Stream like the game", first-person camera | stream/modules/world/stream_view.py |
| Checks on real data | stream/modules/world/dump_sections.py, dump_effects.py |
| Tests | tests/test_world_stream.py (env DX9DEC, NFSC_EXE for the shader test) |

## Confirmed on real data (owner's screenshots, patches 29 to 31)
Streaming, game shaders, roads. Patch 31 (blend rule, camera) and 32 (effects): no result seen yet.

## Approximations
- Road reflection: flat sky colour times "Road reflection". Glass: sky-to-ground stand-in instead of the environment map.
- World and normal-map shaders sample no environment texture at High detail; WINDOWREFLECTION is loaded by the glass effect.
- Brightness 2.0 and Vertex power 1.0 are guesses. No headlights, own distance fog.
- Not translated: effects 13 (prelit), 20 (no-fog normal map), water, bone, car.
- Particles: linear interpolation, no AxisConstraint / RenderLinked / on-off cycles; flares: no reflections.
- Light packs are markers only (they light nothing).

## Not started
Sky dome, texture scrolling / frame swap, world animation, roads, traffic, collision, zones, trough outlines, the beamng/ move.

## Idea raised: lights recovered from vertex colours
Per section: subtract a local ambient level from the baked colours, cluster what is tinted, fit point / spot lights (non-negative
least squares), seeded at flare positions. Weak on sparse meshes, clipped colours, baked shadows and self-lit neon. Untried.

## Older known failures
tests/test_flare_lights_beamng.py and tests/test_sequence_strips.py failed before the world streamer work.
