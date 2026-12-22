"""The race list both race windows show: type, find, resolved names, language and the list. What it shows comes from race_list.py."""
import tkinter as tk
from tkinter import ttk

import race_list


class RaceList(ttk.Frame):
    def __init__(self, master, on_pick, on_language=None, names=None, language=None, width=44, height=22):
        """on_pick(race dict) when a race is clicked; on_language() after the language changed; names / language: Tk variables to share."""
        ttk.Frame.__init__(self, master)
        self.on_pick, self.on_language = on_pick, on_language
        self.names = names if names is not None else tk.BooleanVar(master=self, value=False)
        self.language = language if language is not None else tk.StringVar(master=self, value=race_list.DEFAULT_LANGUAGE)
        self.kind, self.find = tk.StringVar(master=self, value=race_list.ALL), tk.StringVar(master=self)
        self.races, self.strings, self.shown = [], {}, []
        first = ttk.Frame(self)
        first.pack(fill=tk.X)
        ttk.Label(first, text="Type").pack(side=tk.LEFT)
        self.kind_box = ttk.Combobox(first, textvariable=self.kind, values=[race_list.ALL], state="readonly", width=12)
        self.kind_box.pack(side=tk.LEFT, padx=4)
        ttk.Label(first, text="Find").pack(side=tk.LEFT, padx=(8, 0))
        ttk.Entry(first, textvariable=self.find, width=18).pack(side=tk.LEFT, padx=4)
        second = ttk.Frame(self)
        second.pack(fill=tk.X, pady=(2, 0))
        ttk.Checkbutton(second, text="Resolved names", variable=self.names, command=self.refill).pack(side=tk.LEFT)
        self.language_box = ttk.Combobox(second, textvariable=self.language, values=[race_list.DEFAULT_LANGUAGE], state="readonly", width=12)
        self.language_box.pack(side=tk.LEFT, padx=6)
        self.language_box.bind("<<ComboboxSelected>>", self._language_changed)
        body = ttk.Frame(self)
        body.pack(fill=tk.BOTH, expand=True, pady=4)
        self.box = tk.Listbox(body, width=width, height=height, exportselection=False)
        bar = ttk.Scrollbar(body, command=self.box.yview)
        self.box.configure(yscrollcommand=bar.set)
        self.box.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        bar.pack(side=tk.LEFT, fill=tk.Y)
        self.box.bind("<<ListboxSelect>>", self._picked)
        self.kind.trace_add("write", lambda *_: self.refill())
        self.find.trace_add("write", lambda *_: self.refill())

    def set_races(self, races, strings=None):
        """The races (dicts with race, type, region) and {language: {hash: text}}; the type and language boxes follow them."""
        self.races, self.strings = list(races), strings or {}
        self.kind_box.configure(values=race_list.race_types(self.races))
        available = race_list.languages(self.strings)
        self.language_box.configure(values=available)
        self.language.set(race_list.pick_language(self.language.get(), available))
        self.refill()

    def current(self):
        sel = self.box.curselection()
        return self.shown[sel[0]] if sel else None

    def select(self, name):
        for i, r in enumerate(self.shown):
            if r["race"] == name:
                self.box.selection_clear(0, tk.END)
                self.box.selection_set(i)
                self.box.see(i)
                return True
        return False

    def refill(self):
        keep = self.current()
        keep = keep["race"] if keep else None
        strings = self.strings.get(self.language.get(), {})
        self.shown = race_list.filter_races(self.races, self.kind.get(), self.find.get(), strings)
        resolved = bool(self.names.get())
        self.box.delete(0, tk.END)
        for r in self.shown:
            self.box.insert(tk.END, race_list.race_line(r, strings, resolved))
        if keep is not None:
            self.select(keep)

    def _picked(self, _event=None):
        race = self.current()
        if race is not None and self.on_pick is not None:
            self.on_pick(race)

    def _language_changed(self, _event=None):
        self.refill()
        if self.on_language is not None:
            self.on_language()
