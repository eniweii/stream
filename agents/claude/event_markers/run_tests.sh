#!/bin/sh
# run from the repo root
cd tests && python3 -m unittest test_world_geometry test_race_flares test_race_list test_race_preview test_event_marker_layer test_event_markers test_exe_icon_table test_particle_fx "$@"
