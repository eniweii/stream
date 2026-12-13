"""Models tab: the solids of a game file (a car's GEOMETRY.BIN, a NIS scene, GLOBAL files) in a small 3D view.

Drag to turn, right-drag to move, wheel to zoom. Every solid has a show/hide switch in the list (click the dot, or Space), and the
right-click menu has "Show only this". Colours come from the diffuse textures of the file's own packs (and of the TEXTURES.BIN
next to a GEOMETRY.BIN), per pixel; shading is a plain two-sided light, flat (a face's own normal) or smooth (normals blended
across faces). While you drag the picture is the quick per-triangle one, the full picture follows when you stop. No real
shaders. Solids stay in their bind pose; NIS animation comes later. Read in a thread; a frozen tab drops the solids and the picture and loads the file again on return.
"""
import os
import pathlib as _pl
import queue
import re
import struct
import sys as _sys
import threading
import tkinter as tk
from tkinter import filedialog, ttk

_root = str(_pl.Path(__file__).resolve().parents[3])
if _root not in _sys.path:
    _sys.path.insert(0, _root)

from common.gfx import software, solids_mesh  # noqa: E402
from common.mpk import solids as solids_reader  # noqa: E402
from common.nis import anim, reader as nis_reader, skin  # noqa: E402
import numpy as np  # noqa: E402
from common.pack import unpack as pk  # noqa: E402
from common.tpk import reader as tpk  # noqa: E402
from common.ui.tabs import Tab  # noqa: E402
from common.ui.tk_ui import WrapLabel, paned  # noqa: E402
from common.ui.viewport import Viewport  # noqa: E402

LOD_SUFFIX = re.compile(r"_[BCDEF]$|_LOD[_]?[B-F]$|_(SHADOW|DAMAGE)", re.I)
LOD_NAME = re.compile(r"_([A-E])$")
SHADOW_PART = re.compile(r"_(SHADOW|DAMAGE)", re.I)
SCN_INFOS = 0x34102
LODS = ["A", "B", "C", "D", "E"]
KIT_NAME = re.compile(r"_((?:KIT[A-Z]*|STYLE)\d+)_", re.I)          # KIT00 (the body kits) and STYLE07 (hood, spoiler ... options)
SOLID_LIST = 0x80134000


from common.chunk.find import find_chunks  # noqa: E402,F401


def scenery_levels(data, stride=0x48):
    """{solid hash: (level letter, scenery name)} from the scenery packs' info records (Carbon, Most Wanted, Undercover: 0x48 bytes,
    name[24], the solid hashes of LOD A, B, C at +24, +28, +32). A solid that is the A model of one info is LOD A, and so on."""
    out = {}
    for body, size in find_chunks(data, SCN_INFOS):
        b = body + size % stride
        for o in range(b, body + size - stride + 1, stride):
            name_end = data.find(b"\0", o, o + 24)
            name = data[o:name_end if name_end >= 0 else o + 24].decode("latin-1")
            for k, letter in enumerate("ABC"):
                h = struct.unpack_from("<I", data, o + 24 + 4 * k)[0]
                if h and (h not in out or letter < out[h][0]):
                    out[h] = (letter, name)
    return out


def assign_lods(solids, levels):
    """s.lod ('A'..'E'; unmarked solids are 'A') and s.base (the name without the LOD letter, or the scenery's name)."""
    for s in solids:
        name = s.name or ""
        m = LOD_NAME.search(name)
        if m:
            s.lod, s.base = m.group(1), name[:m.start()]
        elif s.hash in levels:
            s.lod, s.base = levels[s.hash][0], levels[s.hash][1]
        else:
            s.lod, s.base = "A", name


def load_model_file(path):
    """(solids, packs, notes, scene) of a file; scene is the decoded NIS scene (common/nis) when the file is one, else None. Packed files are unpacked first; the TEXTURES.BIN beside a GEOMETRY.BIN supplies textures."""
    with open(path, "rb") as f:
        data = f.read()
    notes = []
    name = pk.packer(data[:24])
    if name:
        data = pk.unpack(data)
        notes.append("unpacked (%s)" % name)
    solids = []
    for body, size in find_chunks(data, SOLID_LIST):
        try:
            solids += solids_reader.read_object_pack(data, body, size)
        except (ValueError, IndexError, struct.error) as exc:
            notes.append("a solid list could not be read: %s" % exc)
    scene = None
    if find_chunks(data, 0x80037020):
        try:
            scene = nis_reader.read(data)
            notes.append("NIS scene %s: %d animations, %d people" % (scene.head["name"] if scene.head else "?", len(scene.channels), len(scene.entities)))
        except (ValueError, IndexError, struct.error) as exc:
            notes.append("NIS scene not read: %s" % exc)
    levels = scenery_levels(data)
    assign_lods(solids, levels)
    if levels:
        notes.append("%d scenery models with LOD levels" % len(levels))
    packs = tpk.find(data)
    if os.path.basename(path).upper() == "GEOMETRY.BIN":
        for n in os.listdir(os.path.dirname(path)):
            if n.upper() == "TEXTURES.BIN":
                try:
                    with open(os.path.join(os.path.dirname(path), n), "rb") as f:
                        tdata = f.read()
                    if pk.packer(tdata[:24]):
                        tdata = pk.unpack(tdata)
                    packs += tpk.find(tdata)
                    notes.append("textures from " + n)
                except (OSError, ValueError, IndexError) as exc:
                    notes.append("textures not read: %s" % exc)
    return solids, packs, notes, scene


class ModelsTab(Tab):
    title = "Models"

    def __init__(self, host):
        super().__init__(host)
        self.path = ""
        self.solids = []
        self.sampler = None
        self.mesh = None
        self._q = queue.Queue()
        self._token = None
        self._drag = None
        self._pending = False
        self._names = {}
        self.visible = set()        # iids ("s<index>") of the solids that are shown
        self._refine = None
        self.scene, self.rigs, self.cur_frame, self.playing = None, [], 0, False
        self.last_palette, self._palette_size = None, 0
        self._pick = None
        self._framed = None
        self.nis = False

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
        self.info = WrapLabel(f, text="Pick a file with models (a car's GEOMETRY.BIN, a NIS scene ...).")
        self.info.pack(fill=tk.X)

        main = paned(f, "horizontal")
        main.pack(fill=tk.BOTH, expand=True, pady=4)
        left = ttk.Frame(main)
        self.filter_var = tk.StringVar()
        self.filter_var.trace_add("write", lambda *a: self._fill())
        ttk.Entry(left, textvariable=self.filter_var).pack(fill=tk.X, pady=(0, 2))
        lodbar = ttk.Frame(left)
        lodbar.pack(fill=tk.X, pady=2)
        ttk.Label(lodbar, text="LOD").pack(side=tk.LEFT)
        self.lod_var = tk.StringVar(value="Auto")
        self.lod_combo = ttk.Combobox(lodbar, textvariable=self.lod_var, values=["Auto", "A", "B", "C", "D", "E", "All"], state="readonly", width=6)
        self.lod_combo.pack(side=tk.LEFT, padx=4)
        self.lod_combo.bind("<<ComboboxSelected>>", lambda e: self._lod_changed())
        self.kit_var = tk.StringVar(value="All")
        ttk.Label(lodbar, text="Kit").pack(side=tk.LEFT, padx=(8, 0))
        self.kit_combo = ttk.Combobox(lodbar, textvariable=self.kit_var, values=["All"], state="readonly", width=7)
        self.kit_combo.pack(side=tk.LEFT, padx=4)
        self.kit_combo.bind("<<ComboboxSelected>>", lambda e: self._lod_changed())
        self.fallback = tk.BooleanVar(value=True)
        ttk.Checkbutton(lodbar, text="nearest if missing", variable=self.fallback, command=self._lod_changed).pack(side=tk.LEFT)
        tf = ttk.Frame(left)
        tf.pack(fill=tk.BOTH, expand=True)
        self.tree = ttk.Treeview(tf, columns=("show", "lod", "tris"), show="tree headings", selectmode="extended")
        self.tree.heading("#0", text="Solid")
        self.tree.heading("show", text="Show")
        self.tree.heading("lod", text="LOD")
        self.tree.heading("tris", text="Triangles")
        self.tree.column("#0", width=170, stretch=True)
        self.tree.column("show", width=44, anchor="center", stretch=False)
        self.tree.column("lod", width=36, anchor="center", stretch=False)
        self.tree.column("tris", width=66, anchor="e", stretch=False)
        sb = ttk.Scrollbar(tf, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.tree.bind("<ButtonRelease-1>", self._click)
        self.tree.bind("<space>", lambda e: self._toggle(self.tree.selection()) or "break")
        self.tree.bind("<Double-1>", lambda e: self._solo_at(e))
        self.tree.bind("<Button-3>", self._menu)
        self.tree.bind("<Button-2>", self._menu)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self.host.set_status(self.status_text()))
        vb = ttk.Frame(left)
        vb.pack(fill=tk.X, pady=2)
        ttk.Button(vb, text="Show all", command=self.show_all).pack(side=tk.LEFT, padx=1)
        ttk.Button(vb, text="Hide all", command=self.hide_all).pack(side=tk.LEFT, padx=1)
        ttk.Button(vb, text="Only selected", command=self.only_selected).pack(side=tk.LEFT, padx=1)

        right = ttk.Frame(main)
        self.view = Viewport(right, self.host.later, self.host.engine)
        self.view.pack(fill=tk.BOTH, expand=True)
        self.nis_bar = ttk.Frame(right)
        self.play_btn = ttk.Button(self.nis_bar, text="Play", width=6, command=self.toggle_play)
        self.play_btn.pack(side=tk.LEFT)
        self.frame_var = tk.DoubleVar(value=0)
        self.slider = ttk.Scale(self.nis_bar, from_=0, to=100, variable=self.frame_var, command=self._slider_moved)
        self.slider.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)
        self.frame_lbl = ttk.Label(self.nis_bar, text="frame 0", width=16)
        self.frame_lbl.pack(side=tk.LEFT)
        main.add(left, weight=0)
        main.add(right, weight=1)
        self.host.later(100, self._poll)
        self._refresh_candidates()
        return f

    # ----------------------------------------------------------------------------------------- files
    def _abs(self, rel):
        gf = self.host.ctx.game_folder()
        return rel if os.path.isabs(rel) or gf is None else os.path.join(gf.root, rel)

    def _refresh_candidates(self):
        gf = self.host.ctx.game_folder()
        out = []
        if gf is not None:
            for top in ("CARS", "NIS", "GLOBAL", "FRONTEND"):
                base = gf.path(top)
                for dp, _d, files in os.walk(base) if base else ():
                    for fn in files:
                        low = fn.lower()
                        if low == "geometry.bin" or (dp == base and low.endswith((".bun", ".lzc"))):
                            out.append(os.path.relpath(os.path.join(dp, fn), gf.root).replace("\\", "/"))
        self.combo.configure(values=sorted(out, key=str.lower)[:3000])

    def _browse(self):
        gf = self.host.ctx.game_folder()
        path = filedialog.askopenfilename(title="File with models", initialdir=gf.root if gf else None)
        if path:
            self.file_var.set(path)
            self.load_file(path)

    def open_path(self, path, nis=False, **options):
        self.nis = nis
        self.file_var.set(path)
        self.load_file(path)

    def load_file(self, path, sync=False):
        self.path = path
        self._clear()
        self.info.configure(text="Reading %s ..." % os.path.basename(path))
        token = self._token = object()

        def read():
            try:
                return load_model_file(path)
            except (OSError, ValueError, IndexError, struct.error) as exc:
                return [], [], ["could not read: %s" % exc], None
        if sync:
            self._finish(token, *read())
            return
        threading.Thread(target=lambda: self._q.put((token,) + read()), daemon=True).start()

    def _poll(self):
        try:
            while True:
                self._finish(*self._q.get_nowait())
        except queue.Empty:
            pass
        except tk.TclError:
            return
        self.host.later(100, self._poll)

    def _finish(self, token, solids, packs, notes, scene=None):
        if token is not self._token:
            return
        self.solids = solids
        self._setup_scene(scene)
        self.sampler = solids_mesh.Sampler(packs)
        txt = "%s: %d solids, %d texture(s) available" % (os.path.basename(self.path), len(solids), len(self.sampler.textures))
        if notes:
            txt += " - " + "; ".join(notes)
        if not solids:
            txt += ". No solids found in this file."
        self.info.configure(text=txt)
        kits = self._kits()
        self.kit_combo.configure(values=["All"] + kits)
        self.kit_var.set("KIT00" if "KIT00" in kits else "All")          # the stock car; the other kits are bodykits laid over it
        self._fill(select_all=True)

    # ----------------------------------------------------------------------------------------- list and mesh
    def _clear(self):
        self.solids, self.mesh, self._names, self.visible, self._framed = [], None, {}, set(), None
        if getattr(self, "tree", None) is not None:
            self.tree.delete(*self.tree.get_children())
            self.view.set_mesh(None)
            self.view.stats.configure(text="")

    def _chosen_levels(self):
        """{base: letter} for a forced LOD: the requested level, else (nearest if missing) the closest level that exists."""
        want = self.lod_var.get()
        if want in ("Auto", "All") or not self.fallback.get():
            return None
        have = {}
        for s in self.solids:
            have.setdefault(getattr(s, "base", s.name), set()).add(getattr(s, "lod", "A"))
        pick = {}
        for base, letters in have.items():
            pick[base] = want if want in letters else min(letters, key=lambda l: (abs(LODS.index(l) - LODS.index(want)), l))
        return pick

    def _shown(self, s):
        want = self.lod_var.get()
        lod = getattr(s, "lod", "A")
        if want != "All" and SHADOW_PART.search(s.name or ""):          # shadow meshes and damage parts only under All
            return False
        if want == "Auto":
            if lod != "A":
                return False
        elif want != "All":
            if self._pick is not None:
                if self._pick.get(getattr(s, "base", s.name)) != lod:
                    return False
            elif lod != want:
                return False
        kit = self.kit_var.get()
        if kit != "All":
            m = KIT_NAME.search(s.name or "")
            if m and m.group(1).upper() != kit:
                return False
        q = self.filter_var.get().strip().lower()
        return not q or q in (s.name or "").lower()

    def _kits(self):
        """Kits and styles named in the solids (CAR_KIT00_PART_A, CAR_STYLE07_HOOD_A ...): they all sit in the same place, so one is shown at a time."""
        return sorted(set(m.group(1).upper() for m in (KIT_NAME.search(s.name or "") for s in self.solids) if m))

    def _lod_changed(self):
        """Another forced LOD: the list is made again, what you had switched on stays on where the solid is still listed (a solid of the
        new level starts shown when its base was shown)."""
        old_visible_bases = set(getattr(self._names.get(i), "base", None) for i in self.visible if i in self._names)
        self._pick = self._chosen_levels()
        self._fill()
        self.visible = set(i for i, s in self._names.items() if getattr(s, "base", s.name) in old_visible_bases) or set(self._names)
        self._marks()
        self._rebuild()

    def _fill(self, select_all=False):
        """The list: every solid that passes the filter, with its show/hide mark. select_all: start with every listed solid shown
        (solids of other LODs and shadows stay hidden until you switch them on)."""
        self.tree.delete(*self.tree.get_children())
        self._names = {}
        if select_all:
            self._pick = self._chosen_levels()
        for i, s in enumerate(self.solids):
            if not self._shown(s):
                continue
            iid = "s%d" % i
            self._names[iid] = s
            tris = sum(len(m.indices) // 3 for m in s.materials)
            self.tree.insert("", tk.END, iid=iid, text=s.name or "?", values=("", getattr(s, "lod", ""), tris))
        if select_all:
            self.visible = set(self._names)
        self._marks()
        self._rebuild()

    def _marks(self):
        for iid in self._names:
            self.tree.set(iid, "show", "\u25cf" if iid in self.visible else "\u25cb")

    def _click(self, e):
        if self.tree.identify_region(e.x, e.y) == "cell" and self.tree.identify_column(e.x) == "#2":
            iid = self.tree.identify_row(e.y)
            if iid:
                self._toggle([iid])

    def _toggle(self, iids):
        iids = [i for i in iids if i in self._names]
        if not iids:
            return True
        turn_on = not all(i in self.visible for i in iids)
        for i in iids:
            (self.visible.add if turn_on else self.visible.discard)(i)
        self._marks()
        self._rebuild()
        return True

    def show_all(self):
        self.visible = set(self._names)
        self._marks()
        self._rebuild()
        self.frame_shown()

    def hide_all(self):
        self.visible = set()
        self._marks()
        self._rebuild()

    def only(self, iids):
        self.visible = set(i for i in iids if i in self._names)
        self._marks()
        self._rebuild()
        self.frame_shown()          # a solo may be anywhere in the world: look at it

    def only_selected(self):
        self.only(self.tree.selection())

    def _solo_at(self, e):
        if self.tree.identify_column(e.x) != "#2":          # double click on the name: show only that solid
            iid = self.tree.identify_row(e.y)
            if iid:
                self.only([iid])

    def _menu(self, e):
        iid = self.tree.identify_row(e.y)
        if iid:
            if iid not in self.tree.selection():
                self.tree.selection_set(iid)
        m = tk.Menu(self.tree, tearoff=False)
        sel = list(self.tree.selection())
        m.add_command(label="Show only this" if len(sel) <= 1 else "Show only these", command=lambda: self.only(sel))
        m.add_command(label="Show / hide", command=lambda: self._toggle(sel))
        m.add_separator()
        m.add_command(label="Show all", command=self.show_all)
        m.add_command(label="Hide all", command=self.hide_all)
        m.add_command(label="Invert", command=self.invert)
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    def invert(self):
        self.visible = set(i for i in self._names if i not in self.visible)
        self._marks()
        self._rebuild()

    def _rebuild(self):
        chosen = [self._names[i] for i in self._names if i in self.visible]
        if not chosen:
            self.mesh = None
            self.view.stats.configure(text="nothing shown")
            self.view.set_mesh(None)
            return
        self.mesh, st = solids_mesh.build(chosen, self.sampler)
        self._attach_skin(self.mesh)
        self._pose()
        self.view.stats.configure(text="%d of %d solids shown, %d triangles" % (st["solids"], len(self._names), st["triangles"]))
        frame = self._framed is None or self._framed[0] != self.path          # frame the first time a file is shown; toggling keeps the view
        self._framed = (self.path, len(chosen))
        self.view.set_mesh(self.mesh, frame=frame)
        if getattr(self.mesh, "skin", None) is not None:
            self.last_palette = self._palette()
            self.view.update_palette(self.last_palette, fast=False)

    # ----------------------------------------------------------------------------------------- NIS animation
    def _setup_scene(self, scene):
        """People of a NIS scene: for each entity the animation channel, the skeleton and the solids it wears."""
        self.scene, self.rigs, self.cur_frame, self.playing = scene, [], 0, False
        self.play_btn.configure(text="Play")
        byhash = dict((s.hash, s) for s in self.solids)
        if scene is not None:
            for e in scene.entities:
                ch = scene.channels.get(e["anim"])
                sk = next((k for k in scene.skeletons if k["hash"] == e["skeleton"]), None)
                worn = []
                for h in e["models"]:
                    if h in byhash and byhash[h] not in worn:
                        worn.append(byhash[h])
                if ch is not None and sk is not None and worn:
                    arrays = dict((id(w), skin.skin_arrays(w)) for w in worn)
                    self.rigs.append(dict(entity=e, channel=ch, skeleton=sk, solids=worn, arrays=arrays))
        if self.rigs:
            total = max(int(scene.head["total"]) if scene.head else 0, 1)
            self.slider.configure(to=total)
            self.nis_bar.pack(side=tk.BOTTOM, fill=tk.X)
        else:
            self.nis_bar.pack_forget()
        self.frame_var.set(0)

    def set_frame(self, frame, fast=False):
        self.cur_frame = max(0, frame)
        self.frame_lbl.configure(text="frame %d" % self.cur_frame)
        if self.mesh is not None and getattr(self.mesh, "skin", None) is not None:
            self.last_palette = self._palette()
            self.view.update_palette(self.last_palette, fast=fast)

    def _attach_skin(self, mesh):
        """Tell the mesh which bone of which rig moves each vertex (palette index = the rig's offset + its skeleton bone): the render engine
        poses the vertices from a palette of matrices each frame, so the window does no skinning."""
        mesh.skin = None
        self._palette_size = 0
        if not self.rigs or not getattr(mesh, "ranges", None):
            return
        n = len(mesh.positions)
        w, b = np.zeros((n, 3), np.float32), np.zeros((n, 3), np.uint32)
        off, used = 0, False
        for rig in self.rigs:
            rig["offset"] = off
            for solid in rig["solids"]:
                for si, (wt, bn) in rig["arrays"][id(solid)].items():
                    st = mesh.ranges.get((id(solid), si))
                    if st is None:
                        continue
                    w[st:st + len(wt)] = wt
                    b[st:st + len(wt)] = bn + off
                    used = True
            off += rig["skeleton"]["count"]
        self._palette_size = off
        if used:
            mesh.skin = dict(base_pos=mesh.positions.copy(), base_nrm=mesh.normals.copy(), weights=w, bones=b)

    def _palette(self):
        """(k, 4, 4) skin matrices of every rig at the current scene frame: what moves each vertex from its bind pose to the pose."""
        out = np.tile(np.eye(4, dtype=np.float32), (max(self._palette_size, 1), 1, 1))
        for rig in self.rigs:
            e, ch, sk = rig["entity"], rig["channel"], rig["skeleton"]
            t = anim.frame_of(e["rate"] * anim.CHARACTER_RATE if e["rate"] else anim.CHARACTER_RATE, e["start"], e["flags"], e["loop_a"], e["loop_b"], ch.length, self.cur_frame)
            pose = anim.rest_pose(sk)
            ch.apply(t, pose)
            world = anim.bone_matrices(sk, pose, np.array(e["matrix"], np.float64).reshape(4, 4))
            out[rig["offset"]:rig["offset"] + sk["count"]] = anim.skin_matrices(sk, world)
        return out

    def _pose(self):
        """Pose the mesh's own arrays at the current frame (the bounds the camera frames, and the CPU copy); the engine poses its own copy
        from the palette."""
        mesh = self.mesh
        sk = getattr(mesh, "skin", None) if mesh is not None else None
        if sk is None:
            return
        pos, nrm = anim.skin_vertices(self._palette(), sk["base_pos"], sk["base_nrm"], sk["weights"], sk["bones"])
        still = sk["weights"].sum(axis=1) <= 0.001
        pos[still], nrm[still] = sk["base_pos"][still], sk["base_nrm"][still]
        mesh.positions[:] = pos
        mesh.normals[:] = nrm
        mesh._vn = None

    def _slider_moved(self, value):
        f = int(float(value))
        if f != self.cur_frame:
            self.set_frame(f, fast=True)

    def toggle_play(self):
        self.playing = not self.playing
        self.play_btn.configure(text="Pause" if self.playing else "Play")
        if self.playing:
            self.host.later(33, self._play_tick)
        else:
            self.view.redraw()

    def _play_tick(self):
        if not self.playing or self.scene is None:
            return
        total = int(self.scene.head["total"]) if self.scene.head else 0
        nxt = self.cur_frame + 1
        if total and nxt > total:
            nxt = 0
        self.frame_var.set(nxt)
        self.set_frame(nxt, fast=True)
        self.host.later(33, self._play_tick)

    # ----------------------------------------------------------------------------------------- view
    def frame_shown(self):
        """Look at everything that is shown."""
        self.view.frame()

    def reset_view(self):
        self.view.reset()

    def save_png(self, path=None):
        return self.view.save_png(path)

    # ----------------------------------------------------------------------------------------- freezing
    def status_text(self):
        sel = self.tree.selection() if getattr(self, "tree", None) is not None else ()
        s = self._names.get(sel[0]) if sel else None
        return (s.name or "") if s is not None else ""

    def on_hide(self):
        """A hidden tab does no work: playback pauses (and does not draw into another tab's view)."""
        if self.playing:
            self.toggle_play()

    def suspend(self):
        if self.playing:
            return False
        self._token = None
        self._clear()
        self.scene, self.rigs = None, []
        self.view.release()
        self.nis_bar.pack_forget()
        return True

    def resume(self):
        if self.path:
            self.load_file(self.path)

    def game_changed(self):
        self._refresh_candidates()
