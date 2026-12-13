"""Apt UI player and tools (NFS Undercover). Placeholder: the mature code lives in apt_viewer and gets linked in later."""
import pathlib as _pl, sys as _sys
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[3]))

from common.game.component import PlaceholderComponent

COMPONENT = PlaceholderComponent(
    "apt", "Apt UI viewer", "the apt_viewer repo (eniweii/apt_viewer)",
    "Undercover apt UI viewer, runtime and exporter. Will use the game folder and the vault data (fe_attrib) of the Game box.")
