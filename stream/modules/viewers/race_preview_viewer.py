#!/usr/bin/env python3
"""
race_preview_viewer.py

Window tool: the races of the game on a 2D map, like the region viewer. Pick the game and its folder (the box on top), pick a
race in the list, and the map shows the game's road network with the race on it: start, gates, corners, the route A* finds over the
roads and the barrier walls the race calls. Everything is read from the game files (attribute bins, region file, stream file).

Mouse: drag moves the map, the wheel zooms at the pointer. The layer boxes switch parts of the picture. The World tab shows the
same race in 3D (Race preview).

Usage: python race_preview_viewer.py
"""
# stream bootstrap: make the shared library folders importable
import pathlib as _pl, sys as _sys
_sys.path[:0] = [str(_pl.Path(__file__).resolve().parents[3])] + [str(_pl.Path(__file__).resolve().parents[3] / _d) for _d in ['common', 'region', 'stream/modules/races', 'stream/modules/viewers', 'stream/modules/world']]

import math
import threading
import tkinter as tk
from tkinter import ttk

import race_preview
import road_lanes
from common.ui.game_box import GameBox

BACKGROUND = "#15181d"
ROAD = dict(normal="#5d6b7c", decision="#363f4b", shortcut="#e08a2e", closed="#7a2a2a")
ROLE = dict(start="#33ff55", checkpoint="#ffe633", finish="#ffffff", shortcut="#b266ff", corner="#33e6ff", draft="#ff4de6")
BARRIER = "#ff2dd0"                    # the TrackPathBarrier lines the race enables: the ones that close roads
WALL = dict(called="#ff9a1a", uncalled="#ffe633", no_group="#ff3333", base="#33d9ff")
ROUTE = "#ff3333"
ROUTE_SHORTCUTS = "#33ff99"            # the route with shortcuts: the same as the red one except where a shortcut saves distance


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Race preview")
        self.geometry("1500x900")
        self.ctx = None                       # what load_context read
        self.roads = []                       # [(points, kind)] in the world frame
        self.done = None                      # compute_race result of the shown race
        self.view = [1.0, 0.0, 0.0]           # canvas x = view[1] + x * S, canvas y = view[2] - y * S
        self._job = None
        self.box = GameBox(self, on_change=self._game_changed)
        self.box.pack(fill=tk.X, padx=6, pady=4)
        bar = ttk.Frame(self)
        bar.pack(fill=tk.X, padx=6)
        self.region_var = tk.StringVar()
        ttk.Label(bar, text="Region").pack(side=tk.LEFT)
        self.region_box = ttk.Combobox(bar, textvariable=self.region_var, state="readonly", width=20)
        self.region_box.pack(side=tk.LEFT, padx=4)
        ttk.Button(bar, text="Load races", command=self.load).pack(side=tk.LEFT, padx=4)
        self.vars = dict((k, tk.BooleanVar(value=v)) for k, v in
                         (("roads", True), ("shortcut roads", True), ("gates", True), ("route", True), ("route with shortcuts", True), ("barrier walls", True)))
        for label, var in self.vars.items():
            ttk.Checkbutton(bar, text=label, variable=var, command=self.redraw).pack(side=tk.LEFT, padx=6)
        ttk.Button(bar, text="Fit", command=self.fit).pack(side=tk.LEFT, padx=4)
        self.names_on, self.language = tk.BooleanVar(value=False), tk.StringVar(value="English")
        ttk.Checkbutton(bar, text="resolved names", variable=self.names_on, command=self._names_changed).pack(side=tk.LEFT, padx=(14, 4))
        self.language_box = ttk.Combobox(bar, textvariable=self.language, values=["English"], state="readonly", width=12)
        self.language_box.pack(side=tk.LEFT)
        self.language_box.bind("<<ComboboxSelected>>", lambda e: self._names_changed())
        self.status = ttk.Label(self, text="Pick the game folder, then Load races.")
        self.status.pack(fill=tk.X, padx=6)
        body = ttk.PanedWindow(self, orient=tk.HORIZONTAL)
        body.pack(fill=tk.BOTH, expand=True, padx=6, pady=4)
        left = ttk.Frame(body)
        body.add(left, weight=0)
        top = ttk.Frame(left)
        top.pack(fill=tk.X)
        self.kind, self.find = tk.StringVar(value="all"), tk.StringVar()
        self.kind_box = ttk.Combobox(top, textvariable=self.kind, values=["all"], state="readonly", width=12)
        self.kind_box.pack(side=tk.LEFT)
        ttk.Entry(top, textvariable=self.find, width=18).pack(side=tk.LEFT, padx=4)
        self.kind.trace_add("write", lambda *_: self.refill())
        self.find.trace_add("write", lambda *_: self.refill())
        self.list = tk.Listbox(left, width=42, exportselection=False)
        self.list.pack(fill=tk.BOTH, expand=True, pady=4)
        self.list.bind("<<ListboxSelect>>", lambda e: self.show_race())
        self.text = tk.Text(left, width=42, height=14, wrap="word")
        self.text.pack(fill=tk.X)
        self.canvas = tk.Canvas(body, bg=BACKGROUND, highlightthickness=0)
        body.add(self.canvas, weight=1)
        self.canvas.bind("<ButtonPress-1>", lambda e: self.canvas.scan_mark(e.x, e.y))
        self.canvas.bind("<B1-Motion>", lambda e: self.canvas.scan_dragto(e.x, e.y, gain=1))
        self.canvas.bind("<MouseWheel>", lambda e: self.zoom(e.x, e.y, 1.25 if e.delta > 0 else 0.8))
        self.canvas.bind("<Button-4>", lambda e: self.zoom(e.x, e.y, 1.25))
        self.canvas.bind("<Button-5>", lambda e: self.zoom(e.x, e.y, 0.8))
        self.canvas.bind("<Motion>", self._hover)
        self.shown = []
        self._game_changed()

    # ------------------------------------------------------------------------------------------------ loading
    def _game_changed(self):
        folder = self.box.game_folder()
        regions = folder.regions() if folder is not None else []
        self.region_box.configure(values=[r[0] for r in regions])
        if regions and self.region_var.get() not in [r[0] for r in regions]:
            self.region_var.set(regions[0][0])
        self._regions = regions

    def load(self):
        folder = self.box.game_folder()
        pick = next((r for r in self._regions if r[0] == self.region_var.get()), None)
        if folder is None or pick is None or not pick[2]:
            self.status.configure(text="Set the game folder first (a region with its STREAM file is needed).")
            return
        if self._job is not None and self._job["thread"].is_alive():
            return
        job = self._job = dict(note="starting ...")

        def run():
            try:
                job["ctx"] = race_preview.load_context(folder.root, pick[1], pick[2], lambda msg: job.update(note=msg))
                job["roads"] = self._road_lines(job["ctx"]["roads"], job["ctx"]["network"])
            except Exception as exc:
                job["error"] = "%s: %s" % (type(exc).__name__, str(exc)[:160])
        job["thread"] = threading.Thread(target=run, daemon=True)
        job["thread"].start()
        self.after(200, self._poll)

    def _poll(self):
        job = self._job
        if job["thread"].is_alive():
            self.status.configure(text=job["note"])
            self.after(200, self._poll)
        elif "error" in job:
            self.status.configure(text=job["error"])
        else:
            self.ctx, self.roads = job["ctx"], job["roads"]
            races = self.ctx["data"]["races"]
            self.kind_box.configure(values=["all"] + sorted(set(str(r["type"]) for r in races)))
            languages = sorted(self.ctx.get("strings") or [])
            self.language_box.configure(values=languages or ["English"])
            if languages and self.language.get() not in languages:
                self.language.set("English" if "English" in languages else languages[0])
            self.status.configure(text="%d races, %d road segments, %s" % (len(races), len(self.roads), self.ctx.get("strings_note") or
                                                                           ("%d languages" % len(languages) if languages else "no language strings")))
            self.refill()
            self.done = None
            self.fit()

    @staticmethod
    def _road_lines(prep, network):
        """[(2D points, segment index, is a decision segment)] from the curves the router uses."""
        out = []
        for si, c in enumerate(prep["curves"]):
            if c is not None and len(c) > 1:
                out.append(([(float(p[0]), float(p[1])) for p in c], si, bool(network.segments[si].flags & road_lanes.FLAG_DECISION)))
        return out

    def refill(self):
        if self.ctx is None:
            return
        self.shown = [r for r in self.ctx["data"]["races"]
                      if (self.kind.get() == "all" or str(r["type"]) == self.kind.get()) and self.find.get().lower() in str(r["race"]).lower()]
        self.list.delete(0, tk.END)
        for r in self.shown:
            self.list.insert(tk.END, "%s   %s   %s" % (self._title(r), r["type"], r["region"]))

    def _title(self, race):
        """The race id, or with resolved names the in-game track name followed by the id (the id when the game has no string)."""
        if self.names_on.get() and self.ctx is not None:
            name = race_preview.display_name(race, (self.ctx.get("strings") or {}).get(self.language.get(), {}))[0]
            if name:
                return "%s  [%s]" % (name, str(race["race"]).split("/")[-1])
        return race["race"]

    def _names_changed(self):
        keep = self.shown[self.list.curselection()[0]]["race"] if self.list.curselection() else None
        self.refill()
        if keep in [r["race"] for r in self.shown]:
            self.list.selection_set([r["race"] for r in self.shown].index(keep))
            self.show_race()

    # ------------------------------------------------------------------------------------------------ drawing
    def _xy(self, x, y):
        s, ox, oy = self.view
        return ox + x * s, oy - y * s

    def fit(self):
        pts = [p for line, _k in self.roads for p in line[::max(1, len(line) // 2)]]
        if not pts:
            return
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        w, h = max(self.canvas.winfo_width(), 200), max(self.canvas.winfo_height(), 200)
        s = min((w - 40) / max(max(xs) - min(xs), 1.0), (h - 40) / max(max(ys) - min(ys), 1.0))
        self.view = [s, w / 2 - (min(xs) + max(xs)) / 2 * s, h / 2 + (min(ys) + max(ys)) / 2 * s]
        self.canvas.xview_moveto(0)
        self.canvas.yview_moveto(0)
        self.redraw()

    def zoom(self, px, py, f):
        px, py = self.canvas.canvasx(px), self.canvas.canvasy(py)
        s, ox, oy = self.view
        self.view = [s * f, px + (ox - px) * f, py + (oy - py) * f]
        self.canvas.scale("all", px, py, f, f)

    def redraw(self):
        c = self.canvas
        c.delete("all")
        v = self.vars
        d = self.done
        if v["roads"].get():
            shortcut = d["shortcut_segments"] if d is not None and v["shortcut roads"].get() else ()
            closed = d["closed"] if d is not None else ()
            for line, si, decision in self.roads:
                kind = "shortcut" if si in shortcut else "closed" if si in closed else "decision" if decision else "normal"
                flat = [q for p in line for q in self._xy(*p)]
                if len(flat) >= 4:
                    c.create_line(*flat, fill=ROAD[kind], width=2 if kind in ("shortcut", "closed") else 1)
        if d is None:
            return
        if v["barrier walls"].get():
            for x0, y0, x1, y1, *_rest in d["barrier_lines"]:
                c.create_line(*self._xy(x0, y0), *self._xy(x1, y1), fill=BARRIER, width=3)
            status = dict((g["group_number"], g["status"]) for g in d["groups"])
            for ax, ay, bx, by, group, *_z in d["walls"]:
                state = "called" if status.get(group) == "called" else "no_group" if status.get(group) == "no_group" else "uncalled"
                c.create_line(*self._xy(ax, ay), *self._xy(bx, by), fill=WALL[state], width=2)
        for trace, key, colour, width in ((d["route_shortcuts"], "route with shortcuts", ROUTE_SHORTCUTS, 6), (d["route"], "route", ROUTE, 3)):
            if v[key].get():
                for leg in trace["legs"]:
                    flat = [q for p in leg["points"] for q in self._xy(p[0], p[1])]
                    if len(flat) >= 4:
                        c.create_line(*flat, fill=colour, width=width, dash=() if leg["ok"] else (4, 4))
        if v["gates"].get():
            for o in d["objects"]:
                self._object(o)

    def _object(self, o):
        c = self.canvas
        x, y = race_preview._num(o["x"]), race_preview._num(o["y"])
        if x is None or y is None:
            return
        colour = ROLE.get(o["role"], "#aaaaaa")
        fx, fy = race_preview._num(o.get("fwd_x")), race_preview._num(o.get("fwd_y"))
        if o["role"] in ("checkpoint", "finish", "shortcut") and fx is not None and fy is not None:
            w = (race_preview._num(o.get("dim_x")) or race_preview.GATE_DEFAULT[0]) / 2.0
            c.create_line(*self._xy(x - fy * w, y + fx * w), *self._xy(x + fy * w, y - fx * w), fill=colour, width=3, tags="gate")
        else:
            px, py = self._xy(x, y)
            c.create_oval(px - 5, py - 5, px + 5, py + 5, outline=colour, width=2)
            if o["role"] == "start" and fx is not None and fy is not None:
                c.create_line(px, py, *self._xy(x + fx * 30, y + fy * 30), fill=colour, width=2, arrow="last")
        if o["role"] in ("start", "checkpoint", "finish"):
            px, py = self._xy(x, y)
            c.create_text(px + 8, py - 8, text=o["name"], fill=colour, anchor="sw", font=("TkDefaultFont", 8))

    def show_race(self):
        sel = self.list.curselection()
        if not sel or self.ctx is None:
            return
        name = self.shown[sel[0]]["race"]
        self.status.configure(text="routing %s ..." % name)
        self.update_idletasks()
        try:
            self.done = race_preview.compute_race(self.ctx, name, self.language.get())
        except Exception as exc:
            self.status.configure(text="%s: %s" % (type(exc).__name__, str(exc)[:160]))
            return
        self.text.delete("1.0", tk.END)
        self.text.insert("1.0", self.done["report"])
        self.status.configure(text=name)
        self.redraw()

    def _hover(self, e):
        s, ox, oy = self.view
        x, y = (self.canvas.canvasx(e.x) - ox) / s, (oy - self.canvas.canvasy(e.y)) / s
        self.title("Race preview   x %.0f  y %.0f" % (x, y))


def main():
    App().mainloop()


if __name__ == "__main__":
    main()
