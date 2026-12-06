# stream

some ai generated stuff to get data out of the stream and region file. it is stream because that is the name of the folder on my computer

## Run

Run each script from the repo root, for example:

    python stream/modules/probes/chunk_registry.py STREAML5RA.BUN --kind stream
    python stream/modules/probes/chunk_probe.py STREAML5RA.BUN 0x0003410D
    python stream/modules/probes/chunk_probe_all.py STREAML5RA.BUN
    python stream/modules/flares/flare_scenery_scan.py --help

Most scanners accept `--help`. Each script has a docstring with the layout it reads.
`tools.md` has one line for every tool. `tool_gaps.md` lists what each tool does not read.

## Folder rule

Topic folders (`common/`, `scenery/`, `flares/`, `region/`, ...) read game files and write
middleman files (JSON, TSV, CSV) to `outputs/<tool-name>/`. `beamng/` holds tools that read
those middleman files and write BeamNG formats. Tools in `beamng/` never read game files.

`stream` carries plain stream data only (TSV or JSON, depending on the stage). No engine
schemas live here: anything that writes a BeamNG format belongs in `beamng_stream`, and the
`beamng/` folder here is only waiting to move there (see `tools.md`, last section).
New shared modules go in `common/`.

# Credits
These tools were generated referencing community projects:

https://github.com/NI240SX/UCGT/
https://github.com/MaxHwoy/hyperlinked/
https://github.com/dbalatoni13/nfsmw/
https://github.com/NFSTools/NFS-ModTools
https://github.com/Felipe379/NFSRaider/
https://github.com/SpeedReflect/Binary
https://github.com/NFSTools/Attribulator/

also some viewer things are inspired in how debug tools look in the nfstools Discord server.

All credits go to the referenced tools. They are quite nice and very useful.
