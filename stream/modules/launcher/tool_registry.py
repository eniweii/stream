"""What the launcher shows: components and their tools. A tool is a script under stream/modules/<component>/.

kind 'cli': run with an arguments line, output goes to the log pane. kind 'gui': a window, started and left alone.
Argument defaults may use {folder} {global} {tracks} {game} {region} {stream} (filled from the Game box).
"""

COMPONENTS = [
    ("flares", "Flares", "Carbon scenery light flares", [
        ("flare_export", "flares/flare_export.py", "cli", ""),
        ("flare_scenery_scan", "flares/flare_scenery_scan.py", "cli", ""),
        ("flare_report", "flares/flare_report.py", "cli", ""),
        ("flare_scan (diagnostic)", "flares/flare_scan.py", "cli", ""),
        ("find_flare_hashes (diagnostic)", "flares/find_flare_hashes.py", "cli", ""),
    ]),
    ("emitters", "Emitters", "World particle emitters", [
        ("fx_trigger_scan", "emitters/fx_trigger_scan.py", "cli", ""),
        ("extract_emitters", "emitters/extract_emitters.py", "cli", ""),
    ]),
    ("lights", "Lights", "Light packs", [
        ("light_pack_scan", "lights/light_pack_scan.py", "cli", ""),
    ]),
    ("races", "Races", "Race events from the attribute bins", [
        ("race_scan", "races/race_scan.py", "cli", "{folder}"),
        ("event_markers (race, car lot, safehouse markers)", "races/event_markers.py", "cli", "{folder}"),
        ("exe_icon_table (event icon effect groups of the exe)", "races/exe_icon_table.py", "cli", "{folder}"),
        ("race_preview (race list and report)", "world/race_preview.py", "cli", "{folder}"),
    ]),
    ("zones", "Zones", "Sound and gameplay zones", [
        ("export_zones", "zones/export_zones.py", "cli", ""),
    ]),
    ("sections", "Sections", "Visible sections and their data", [
        ("export_sections", "sections/export_sections.py", "cli", ""),
        ("dump_stacked", "sections/dump_stacked.py", "cli", ""),
        ("dump_sections (streaming table)", "world/dump_sections.py", "cli", ""),
        ("dump_effects (flares, emitters, lights)", "world/dump_effects.py", "cli", ""),
        ("dump_sky (sky textures and vault fields)", "world/dump_sky.py", "cli", "{folder}"),
    ]),
    ("roads", "Roads", "CARP road network", [
        ("export_road_network", "roads/export_road_network.py", "cli", ""),
        ("dump_lane_profiles (diagnostic)", "roads/dump_lane_profiles.py", "cli", ""),
    ]),
    ("materials", "Materials", "Material layers and dictionaries", [
        ("uc_material_dump", "materials/uc_material_dump.py", "cli", ""),
    ]),
    ("texture_anim", "Texture animation", "UV scrolling and frame swap", [
        ("texture_anim_scan", "texture_anim/texture_anim_scan.py", "cli", ""),
        ("uv_scroll_dump", "texture_anim/uv_scroll_dump.py", "cli", ""),
    ]),
    ("world_anim", "World animation (diagnostics)", "Scenery animation dumps, to be replaced by a counting tool", [
        ("world_anim_scan", "world_anim/world_anim_scan.py", "cli", ""),
        ("dump_worldanim_2400", "world_anim/dump_worldanim_2400.py", "cli", ""),
        ("dump_worldanim_allsections", "world_anim/dump_worldanim_allsections.py", "cli", ""),
        ("parse_2600_anims", "world_anim/parse_2600_anims.py", "cli", ""),
        ("nfs_anim_name_match", "world_anim/nfs_anim_name_match.py", "cli", ""),
        ("uc_world_anim_dump", "world_anim/uc_world_anim_dump.py", "cli", ""),
    ]),
    ("nis", "NIS scenes", "In-engine scenes (arrests, race starts, fly-bys)", [
        ("nis_dump", "nis/nis_dump.py", "cli", ""),
    ]),
    ("textures", "Textures", "Texture packs (TPK)", [
        ("tpk_dump", "textures/tpk_dump.py", "cli", ""),
    ]),
    ("probes", "Chunk probes", "Look into chunk files", [
        ("chunk_inventory", "probes/chunk_inventory.py", "cli", ""),
        ("chunk_probe", "probes/chunk_probe.py", "cli", ""),
        ("chunk_probe_all", "probes/chunk_probe_all.py", "cli", ""),
        ("chunk_registry", "probes/chunk_registry.py", "cli", ""),
        ("hash lookup", "probes/hash_lookup_gui.py", "gui", ""),
    ]),
    ("viewers", "Viewers", "Windows for looking at the data", [
        ("Region viewer", "viewers/nfs_region_viewer.py", "gui", ""),
        ("Race preview (2D)", "viewers/race_preview_viewer.py", "gui", ""),
        ("Plat entry viewer", "viewers/carbon_plat_viewer.py", "gui", ""),
        ("Material viewer", "viewers/carbon_material_viewer.py", "gui", ""),
    ]),
]

PLACEHOLDERS = [            # (key, module file under stream/modules)
    ("apt", "apt/apt_component.py"),
    ("fng", "fng/fng_component.py"),
]
