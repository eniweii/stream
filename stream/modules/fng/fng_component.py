"""Carbon FrontEnd .fng player. Placeholder: the mature code lives in apt_viewer/FNG and gets linked in later."""
import pathlib as _pl, sys as _sys
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[3]))

from common.game.component import PlaceholderComponent

COMPONENT = PlaceholderComponent(
    "fng", "FNG player", "the FNG folder of the apt_viewer repo",
    "Carbon FrontEnd .fng player (textures, fonts, text, input). Will use the game folder and the vault data of the Game box.")
