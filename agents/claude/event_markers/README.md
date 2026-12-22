# Scratch scripts for the event marker / race preview work (for the next agent session)

Read `docs/HANDOFF_event_markers.md` first. These are helpers, not product code; run them from the repo root.

- `run_tests.sh` the test files of this work (no game data, no GPU, no Tk needed)
- `make_item_patch.sh ## name` patch `stream_##_name.patch` of the uncommitted work (each item on top of the previous one)
- `hash_probe.py <number> [names...]` which name a 32 bit key is (vlt_hash / bin_hash, with the prefixes seen so far)
- `find_icon_table.py <NFSC.exe>` the icon table of the exe without the attribute bins
- `tsv_summary.py <file.tsv> col [col...]` counts of the value combinations of a middle file (race_objects, event_markers, ...)

Sandbox notes: no tkinter, no wgpu (UI and GPU code cannot be run). No game files: ask for a TSV, a status line or a screenshot.
Most Wanted decomp: `git clone --depth 1 --filter=blob:none --sparse https://github.com/dbalatoni13/nfsmw.git mw && cd mw && git sparse-checkout set src`
(`src/Speed/Indep/Src/Gameplay/GIcon.h`, `GTrigger.h`).
