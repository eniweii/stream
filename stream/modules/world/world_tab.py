"""World tab: the scenery sections of a stream file (TRACKS/STREAM*.BUN) placed in 3D.

Pick a file, switch sections on (the dot), choose which LOD of every scenery object is drawn (A, B or C; the nearest one that exists
when it is missing) and look around. Every instance is its object's solid at v * R + position. A triangle budget keeps the preview
fast: instances beyond it are left out and counted in the status line (show fewer sections, or raise the budget).
Scenery only for now: roads, collision, traffic, animations and the sky come as layers on top of this.
Read in a thread; a frozen tab drops the data and loads the file again when it comes back.
"""
import os
import pathlib as _pl
import queue
import struct
import sys as _sys
import threading
import tkinter as tk
from tkinter import filedialog, ttk

_root = str(_pl.Path(__file__).resolve().parents[3])
if _root not in _sys.path:
    _sys.path.insert(0, _root)

from common.chunk.find import find_chunks  # noqa: E402
from common.gfx import instancing, solids_mesh  # noqa: E402
from common.mpk import solids as solids_reader  # noqa: E402
from common.pack import unpack as pk  # noqa: E402
from common.tpk import reader as tpk  # noqa: E402
from common.tracks import scenery as scenery_reader  # noqa: E402
from common.ui.tabs import Tab  # noqa: E402
from common.ui.tk_ui import WrapLabel, paned  # noqa: E402
from common.ui.viewport import Viewport  # noqa: E402

import stream_view  # noqa: E402

DEFAULT_BUDGET = 200000
LOD_NAMES = ["A", "B", "C", "D"]


def load_world(path):
    """(scenery, solids, packs, notes) of a stream file; packed files are unpacked first."""
    with open(path, "rb") as f:
        data = f.read()
    notes = []
    name = pk.packer(data[:24])
    if name:
        data = pk.unpack(data)
        notes.append("unpacked (%s)" % name)
    scen = scenery_reader.parse_stream_scenery(data)
    solids = []
    for body, size in find_chunks(data, 0x80134000):
        try:
            solids += solids_reader.read_object_pack(data, body, size)
        except (ValueError, IndexError, struct.error) as exc:
            notes.append("a solid list could not be read: %s" % exc)
    return scen, solids, tpk.find(data), notes


def pick_solid(info, lod, by_hash):
    """The solid of a scenery info at a LOD: its key, else the nearest LOD that has a solid (None when it has none)."""
    keys = list(info.solid_keys)[:4]
    order = sorted(range(len(keys)), key=lambda i: (abs(i - lod), i))
    for i in order:
        s = by_hash.get(keys[i]) if keys[i] else None
        if s is not None:
            return s
    return None


def placements_for(sections, lod, by_hash):
    """[(solid, rotation, position)] of the instances of these scenery sections."""
    out = []
    for sec in sections:
        for inst in sec.instances:
            if not 0 <= inst.info_index < len(sec.infos):
                continue
            out.append((pick_solid(sec.infos[inst.info_index], lod, by_hash), inst.rotation, inst.position))
    return out


class WorldTab(Tab):
    title = "World"

    def __init__(self, host):
        super().__init__(host)
        self.path = ""
        self.scenery = None
        self.solids = []
        self.by_hash = {}
        self.sampler = None
        self.visible = set()
        self._token = None
        self._mesh_token = None
        self._q = queue.Queue()
        self._frame_next = False
        self._want = None

    def build(self, parent):
        f = ttk.Frame(parent)
        top = ttk.Frame(f)
        top.pack(fill=tk.X, pady=(0, 4))
        top.columnconfigure(1, weight=1)
        ttk.Label(top, text="File").grid(row=0, column=0, padx=(0, 4))
        self.file_var = tk.StringVar()
        self.combo = ttk.Combobox(top, textvariable=self.file_var, values=[])
        self.combo.grid(row=0, column=1, sticky="ew")
        self.combo.bind("<<ComboboxSelected>>", lambda e: self.load_file(self._abs(self.file_var.get())))
        self.combo.bind("<Return>", lambda e: self.load_file(self._abs(self.file_var.get())))
        ttk.Button(top, text="Browse...", command=self._browse).grid(row=0, column=2, padx=4)
        self.stream_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(top, text="Stream like the game", variable=self.stream_var, command=self._switch).grid(row=0, column=3, padx=4)
        self.sections_frame = ttk.Frame(f)
        self.sections_frame.pack(fill=tk.BOTH, expand=True)
        self.streamer = stream_view.StreamView(f, self.host)
        f, outer = self.sections_frame, f
        self.info = WrapLabel(f, text="Pick a stream file (TRACKS/STREAML5RA.BUN ...) to see its scenery.")
        self.info.pack(fill=tk.X)

        main = paned(f, "horizontal")
        main.pack(fill=tk.BOTH, expand=True, pady=4)
        left = ttk.Frame(main)
        opts = ttk.Frame(left)
        opts.pack(fill=tk.X, pady=2)
        ttk.Label(opts, text="LOD").pack(side=tk.LEFT)
        self.lod_var = tk.StringVar(value="A")
        lod = ttk.Combobox(opts, textvariable=self.lod_var, values=LOD_NAMES[:3], state="readonly", width=4)
        lod.pack(side=tk.LEFT, padx=4)
        lod.bind("<<ComboboxSelected>>", lambda e: self.rebuild())
        ttk.Label(opts, text="Triangles").pack(side=tk.LEFT, padx=(8, 2))
        self.budget_var = tk.IntVar(value=DEFAULT_BUDGET)
        sp = ttk.Spinbox(opts, from_=10000, to=2000000, increment=50000, textvariable=self.budget_var, width=9, command=self.rebuild, format="%.0f")
        sp.pack(side=tk.LEFT)
        sp.bind("<Return>", lambda e: self.rebuild())
        tf = ttk.Frame(left)
        tf.pack(fill=tk.BOTH, expand=True)
        self.tree = ttk.Treeview(tf, columns=("show", "inst", "objs"), show="tree headings", selectmode="extended")
        self.tree.heading("#0", text="Section")
        self.tree.heading("show", text="Show")
        self.tree.heading("inst", text="Instances")
        self.tree.heading("objs", text="Objects")
        self.tree.column("#0", width=110, stretch=True)
        self.tree.column("show", width=44, anchor="center", stretch=False)
        self.tree.column("inst", width=70, anchor="e", stretch=False)
        self.tree.column("objs", width=60, anchor="e", stretch=False)
        sb = ttk.Scrollbar(tf, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.tree.bind("<ButtonRelease-1>", self._click)
        self.tree.bind("<space>", lambda e: self._toggle(self.tree.selection()) or "break")
        self.tree.bind("<Double-1>", self._solo_at)
        vb = ttk.Frame(left)
        vb.pack(fill=tk.X, pady=2)
        ttk.Button(vb, text="Show all", command=self.show_all).pack(side=tk.LEFT, padx=1)
        ttk.Button(vb, text="Hide all", command=self.hide_all).pack(side=tk.LEFT, padx=1)
        ttk.Button(vb, text="Only selected", command=self.only_selected).pack(side=tk.LEFT, padx=1)

        self.view = Viewport(main, self.host.later, self.host.engine)
        main.add(left, weight=0)
        main.add(self.view, weight=1)
        self.host.later(100, self._poll)
        self._refresh_candidates()
        return outer

    # ----------------------------------------------------------------------------------------- files
    def _abs(self, rel):
        gf = self.host.ctx.game_folder()
        return rel if os.path.isabs(rel) or gf is None else os.path.join(gf.root, rel)

    def _refresh_candidates(self):
        gf = self.host.ctx.game_folder()
        out = []
        base = gf.path("TRACKS") if gf is not None else None
        if base:
            for n in os.listdir(base):
                if n.lower().startswith("stream") and n.lower().endswith(".bun"):
                    out.append("TRACKS/" + n)
        self.combo.configure(values=sorted(out, key=str.lower))

    def _browse(self):
        gf = self.host.ctx.game_folder()
        path = filedialog.askopenfilename(title="Stream file", initialdir=gf.root if gf else None)
        if path:
            self.file_var.set(path)
            self.load_file(path)

    # ----------------------------------------------------------------------------------------- streaming mode
    def _switch(self):
        path = self._abs(self.file_var.get()) if self.file_var.get() else ""
        if self.stream_var.get():
            self._token = self._mesh_token = None
            self._clear()
            self.sections_frame.pack_forget()
            self.streamer.pack(fill=tk.BOTH, expand=True)
            if path:
                self.streamer.load_file(path)
        else:
            self.streamer.close()
            self.streamer.pack_forget()
            self.sections_frame.pack(fill=tk.BOTH, expand=True)
            if path:
                self.load_file(path)

    def open_path(self, path, **options):
        self.file_var.set(path)
        self.load_file(path)

    def load_file(self, path, sync=False):
        self.path = path
        if self.stream_var.get():                           # streaming: the file is read section by section, not here
            self.streamer.load_file(path)
            return
        self._clear()
        self.info.configure(text="Reading %s ..." % os.path.basename(path))
        token = self._token = object()

        def read():
            try:
                return load_world(path)
            except (OSError, ValueError, IndexError, struct.error) as exc:
                return None, [], [], ["could not read: %s" % exc]
        if sync:
            self._finish(token, *read())
            return
        threading.Thread(target=lambda: self._q.put(("file", token) + read()), daemon=True).start()

    def _poll(self):
        try:
            while True:
                item = self._q.get_nowait()
                if item[0] == "file":
                    self._finish(*item[1:])
                else:
                    self._mesh_done(*item[1:])
        except queue.Empty:
            pass
        except tk.TclError:
            return
        self.host.later(100, self._poll)

    def _finish(self, token, scen, solids, packs, notes):
        if token is not self._token:
            return
        self.scenery, self.solids = scen, solids
        self.by_hash = dict((s.hash, s) for s in solids)
        self.sampler = solids_mesh.Sampler(packs, max_dim=256)      # the world has thousands of textures: shrunk for the preview
        n_inst = sum(len(s.instances) for s in scen.sections.values()) if scen else 0
        txt = "%s: %d sections, %d instances, %d solids, %d textures" % (os.path.basename(self.path), len(scen.sections) if scen else 0, n_inst, len(solids), len(self.sampler.textures))
        if notes:
            txt += " - " + "; ".join(notes)
        self.info.configure(text=txt)
        self._fill()
        keep = [i for i in (self._want or []) if i in self.tree.get_children()]
        self._want = None
        first = keep or ([self.tree.get_children()[0]] if self.tree.get_children() else [])
        self.visible = set(first)
        self._marks()
        self._frame_next = True
        self.rebuild()

    # ----------------------------------------------------------------------------------------- sections
    def _clear(self):
        self.scenery, self.solids, self.by_hash, self.visible = None, [], {}, set()
        if getattr(self, "tree", None) is not None:
            self.tree.delete(*self.tree.get_children())
            self.view.set_mesh(None)
            self.view.release()
            self.view.stats.configure(text="")

    def _fill(self):
        self.tree.delete(*self.tree.get_children())
        if self.scenery is None:
            return
        for num in sorted(self.scenery.sections):
            sec = self.scenery.sections[num]
            self.tree.insert("", tk.END, iid="sec%d" % num, text="Section %d" % num, values=("\u25cb", len(sec.instances), len(sec.infos)))

    def _marks(self):
        for iid in self.tree.get_children():
            self.tree.set(iid, "show", "\u25cf" if iid in self.visible else "\u25cb")

    def _click(self, e):
        if self.tree.identify_region(e.x, e.y) == "cell" and self.tree.identify_column(e.x) == "#1":
            iid = self.tree.identify_row(e.y)
            if iid:
                self._toggle([iid])

    def _toggle(self, iids):
        iids = [i for i in iids if i in self.tree.get_children()]
        if not iids:
            return True
        on = not all(i in self.visible for i in iids)
        for i in iids:
            (self.visible.add if on else self.visible.discard)(i)
        self._marks()
        self.rebuild()
        return True

    def only(self, iids):
        self.visible = set(i for i in iids if i in self.tree.get_children())
        self._marks()
        self._frame_next = True
        self.rebuild()

    def only_selected(self):
        self.only(self.tree.selection())

    def _solo_at(self, e):
        if self.tree.identify_column(e.x) != "#1":
            iid = self.tree.identify_row(e.y)
            if iid:
                self.only([iid])

    def show_all(self):
        self.visible = set(self.tree.get_children())
        self._marks()
        self._frame_next = True
        self.rebuild()

    def hide_all(self):
        self.visible = set()
        self._marks()
        self.rebuild()

    # ----------------------------------------------------------------------------------------- mesh
    def rebuild(self, sync=False):
        """Place the instances of the shown sections (in a thread: a section is thousands of instances)."""
        if self.scenery is None:
            return
        secs = [self.scenery.sections[int(i[3:])] for i in sorted(self.visible, key=lambda x: int(x[3:]))]
        lod = LOD_NAMES.index(self.lod_var.get())
        try:
            budget = int(self.budget_var.get())
        except (tk.TclError, ValueError):
            budget = DEFAULT_BUDGET
        token = self._mesh_token = object()
        sampler, by_hash = self.sampler, self.by_hash
        frame = self._frame_next
        self._frame_next = False

        def work():
            return instancing.build_instanced(placements_for(secs, lod, by_hash), sampler, budget)
        if sync:
            self._mesh_done(token, frame, *work())
            return
        self.view.stats.configure(text="building ...")
        threading.Thread(target=lambda: self._q.put(("mesh", token, frame) + work()), daemon=True).start()

    def _mesh_done(self, token, frame, mesh, stats):
        if token is not self._mesh_token:
            return
        txt = "%d instances, %d triangles" % (stats["instances"], stats["triangles"])
        if stats["left_out"]:
            txt += ", %d left out (budget)" % stats["left_out"]
        if stats["missing"]:
            txt += ", %d without a model in this file" % stats["missing"]
        self.view.stats.configure(text=txt)
        self.view.set_mesh(mesh, frame=frame)

    # ----------------------------------------------------------------------------------------- freezing
    def suspend(self):
        if self.stream_var.get():
            self.streamer.close()
            return True
        self._token = self._mesh_token = None
        self._want = list(self.visible)
        self._clear()
        return True

    def resume(self):
        if self.stream_var.get():
            self.streamer.open()
            return
        if self.path:
            self.load_file(self.path)

    def game_changed(self):
        self._refresh_candidates()

    def status_text(self):
        sel = self.tree.selection() if getattr(self, "tree", None) is not None else ()
        return self.tree.item(sel[0], "text") if sel else ""
