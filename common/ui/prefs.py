"""Window preferences kept between runs (outputs/settings/ui.json, local, not in git): renderer, graphics device, freeze time."""
import json
import os

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "outputs", "settings", "ui.json")
DEFAULTS = {"renderer": "auto", "freeze_after": 30, "device": "", "dx9dec": "", "shader_detail": 3}


def load():
    out = dict(DEFAULTS)
    try:
        with open(_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if data.get("renderer") in ("auto", "gpu", "cpu"):
            out["renderer"] = data["renderer"]
        for key in ("device", "dx9dec"):
            if isinstance(data.get(key), str):
                out[key] = data[key]
        if data.get("shader_detail") in (2, 3):
            out["shader_detail"] = data["shader_detail"]
        if isinstance(data.get("freeze_after"), int) and data["freeze_after"] >= 0:
            out["freeze_after"] = data["freeze_after"]
    except (OSError, ValueError):
        pass
    return out


def save(**values):
    cur = load()
    cur.update(values)
    try:
        os.makedirs(os.path.dirname(_PATH), exist_ok=True)
        with open(_PATH, "w", encoding="utf-8") as f:
            json.dump(cur, f, indent=1)
    except OSError:
        pass
