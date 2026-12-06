"""The Game / Game folder box every tool shows. Game is picked by the user (no detection); the last choice is remembered.

    box = GameBox(parent, on_change=callback)       # pack/grid with fill x; the folder box takes the spare width
    box.game()                                      # "CARBON"
    box.game_folder()                               # GameFolder or None (not set / not found)

The folder can be the game root or its GLOBAL folder. The status line says what was found and what is missing.
"""
import tkinter as tk
from tkinter import filedialog, ttk

from common.game import profiles, settings
from common.game.folder import GameFolder
from common.ui.tk_ui import WrapLabel


class GameBox(ttk.LabelFrame):
    def __init__(self, parent, on_change=None, remember=True):
        super().__init__(parent, text="Game", padding=4)
        self._on_change = on_change
        self._remember = remember
        saved = settings.load() if remember else {"game": profiles.DEFAULT_GAME, "folder": ""}
        self.game_var = tk.StringVar(value=saved["game"])
        self.folder_var = tk.StringVar(value=saved["folder"])
        self._labels = dict((profiles.label(k), k) for k in profiles.keys())
        self._label_var = tk.StringVar(value=profiles.label(saved["game"]))
        self.columnconfigure(1, weight=1)
        ttk.Label(self, text="Game").grid(row=0, column=0, sticky="w")
        self._combo = ttk.Combobox(self, textvariable=self._label_var, values=list(self._labels), state="readonly", width=34)
        self._combo.grid(row=0, column=1, columnspan=2, sticky="w", padx=4)
        ttk.Label(self, text="Game folder").grid(row=1, column=0, sticky="w")
        self._entry = ttk.Entry(self, textvariable=self.folder_var)
        self._entry.grid(row=1, column=1, sticky="ew", padx=4, pady=2)
        ttk.Button(self, text="Browse...", command=self._browse).grid(row=1, column=2, sticky="e")
        self._status = WrapLabel(self, text="")
        self._status.grid(row=2, column=0, columnspan=3, sticky="ew")
        self._combo.bind("<<ComboboxSelected>>", self._game_picked)
        self._entry.bind("<Return>", lambda e: self._changed())
        self._entry.bind("<FocusOut>", lambda e: self._changed())
        self._refresh_status()

    def game(self):
        return self.game_var.get()

    def game_folder(self):
        path = self.folder_var.get().strip()
        if not path:
            return None
        try:
            gf = GameFolder(path, self.game())
        except OSError:
            return None
        return gf if gf.global_dir() or gf.tracks_dir() else None

    def _game_picked(self, _e=None):
        self.game_var.set(self._labels.get(self._label_var.get(), profiles.DEFAULT_GAME))
        self._changed()

    def _browse(self):
        path = filedialog.askdirectory(title="Game folder (the game root or its GLOBAL folder)",
                                       initialdir=self.folder_var.get().strip() or None)
        if path:
            self.folder_var.set(path)
            self._changed()

    def _changed(self):
        if self._remember:
            settings.save(self.game(), self.folder_var.get().strip())
        self._refresh_status()
        if self._on_change:
            self._on_change()

    def _refresh_status(self):
        gf = self.game_folder()
        if gf is None:
            self._status.configure(text="No game folder set." if not self.folder_var.get().strip() else "Folder not found or not a game folder.")
            return
        have = len(gf.attrib_paths(strict=False))
        want = len(profiles.get(self.game())["attrib_files"])
        regions = len(gf.regions())
        text = "%d of %d attribute bins, %d region file(s)" % (have, want, regions)
        if self.game() in profiles.UNVERIFIED:
            text += " - " + profiles.UNVERIFIED[self.game()]
        self._status.configure(text=text)
