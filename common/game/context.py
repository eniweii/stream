"""The Game and the Game folder the user picked, one object for the whole window. Tk-free; tools listen for changes.

    ctx = GameContext()                 # starts from the last saved choice
    ctx.set(game="PROSTREET", folder="D:/Games/ProStreet")
    ctx.game_folder()                   # GameFolder or None
    ctx.listen(callback)                # callback() after every change
"""
import os

from . import profiles, settings
from .folder import GameFolder


class GameContext(object):
    def __init__(self, remember=True):
        self._remember = remember
        saved = settings.load() if remember else {"game": profiles.DEFAULT_GAME, "folder": ""}
        self.game = saved["game"]
        self.folder = saved["folder"]
        self._listeners = []
        self._gf = None
        self._gf_key = None

    def listen(self, fn):
        self._listeners.append(fn)

    def set(self, game=None, folder=None):
        changed = False
        if game is not None and str(game).upper() != self.game:
            self.game = str(game).upper()
            changed = True
        if folder is not None and str(folder).strip() != self.folder:
            self.folder = str(folder).strip()
            changed = True
        if changed:
            if self._remember:
                settings.save(self.game, self.folder)
            for fn in list(self._listeners):
                fn()
        return changed

    def label(self):
        return profiles.label(self.game)

    def game_folder(self):
        """GameFolder for the current choice, None when no folder is set or it is not a folder."""
        key = (self.game, self.folder)
        if key != self._gf_key:
            self._gf_key = key
            self._gf = None
            if self.folder and os.path.isdir(self.folder):
                gf = GameFolder(self.folder, self.game)
                self._gf = gf if (gf.global_dir() or gf.tracks_dir() or os.path.isdir(gf.root)) else None
        return self._gf
