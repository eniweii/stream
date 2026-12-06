"""One profile per game. Every tool takes the game from here; the user picks it, nothing is detected.

Keys are the names of the Game selector. 'region' is the key of the region parser (common/tracks/region.py in the
new layout, region/nfs_region_parser.GAME_PARSERS until then). Attribute file names are the PC ones
(Attribulator.Plugins.SpeedProfiles); layout/stringkey/types drive common/vlt.
"""
from collections import OrderedDict

GAMES = OrderedDict([
    ("CARBON", dict(label="Need for Speed Carbon", region="carbon",
                    attrib_files=["attributes.bin", "fe_attrib.bin", "gameplay.bin"],
                    layout="modern", stringkey=32, types="CARBON")),
    ("MOSTWANTED", dict(label="Need for Speed Most Wanted (2005)", region="mw",
                        attrib_files=["attributes.bin", "fe_attrib.bin", "gameplay.bin"],
                        layout="legacy", stringkey=64, types="MOSTWANTED")),
    ("PROSTREET", dict(label="Need for Speed ProStreet", region="prostreet",
                       attrib_files=["attributes.bin", "cars_vault.bin", "fe_attrib.bin", "gameplay.bin"],
                       layout="modern", stringkey=32, types="PROSTREET")),
    ("UNDERCOVER", dict(label="Need for Speed Undercover", region="undercover",
                        attrib_files=["attributes.bin", "cars_vault.bin", "fe_attrib.bin", "gameplay.bin"],
                        layout="modern", stringkey=32, types="UNDERCOVER")),
])

DEFAULT_GAME = "CARBON"
GLOBAL_DIR = "GLOBAL"      # attribute bins, GlobalB, fonts ...
TRACKS_DIR = "TRACKS"      # <region>.BUN with STREAM<region>.BUN

# Gaps of the profiles, listed in the report of GameFolder (never skipped silently)
UNVERIFIED = {
    "MOSTWANTED": "attribute profile planted, not tested on real files",
    "PROSTREET": "attribute profile planted, not tested on real files",
    "UNDERCOVER": "attribute profile planted, not tested on real files",
}


def keys():
    return list(GAMES)


def get(game):
    try:
        return GAMES[str(game).upper()]
    except KeyError:
        raise KeyError("unknown game %r (have %s)" % (game, ", ".join(GAMES)))


def label(game):
    return get(game)["label"]


def vlt_profiles():
    """The dict nfs_vlt.PROFILES has always had: files, layout, stringkey, types."""
    return dict((k, dict(files=list(v["attrib_files"]), layout=v["layout"], stringkey=v["stringkey"], types=v["types"]))
                for k, v in GAMES.items())
