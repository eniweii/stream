"""Last used Game and Game folder, shared by every tool (outputs/settings/game.json, local, not in git)."""
import json
import os

from . import profiles

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "outputs", "settings", "game.json")


def load():
    """{'game': key, 'folder': path}; defaults when nothing is saved."""
    out = {"game": profiles.DEFAULT_GAME, "folder": ""}
    try:
        with open(_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if str(data.get("game", "")).upper() in profiles.GAMES:
            out["game"] = str(data["game"]).upper()
        out["folder"] = str(data.get("folder", ""))
    except (OSError, ValueError):
        pass
    return out


def save(game, folder):
    try:
        os.makedirs(os.path.dirname(_PATH), exist_ok=True)
        with open(_PATH, "w", encoding="utf-8") as f:
            json.dump({"game": str(game).upper(), "folder": str(folder)}, f, indent=1)
    except OSError:
        pass   # a settings file that cannot be written must never stop a tool
