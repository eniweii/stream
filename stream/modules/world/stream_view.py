"""World tab, "Stream like the game": the camera's look-at point is the streaming position. The render process loads and unloads the
sections the game would (common/tracks/streaming), a map shows the drivable sections, a click on it jumps there.

The camera is first person. Keys (after a click on the 3D view): W A S D or the arrows move, Q / E down / up, Shift moves four
times as fast. Mouse: left drag looks around, right drag slides, wheel moves forward and back. A left click on an object shows its properties
beside the view; a second click on it, Close or Esc unselects it."""
import math
import os
import threading
import tkinter as tk
from tkinter import filedialog, ttk

import numpy as np

from common.shaders import build as shader_build
from common.tracks import streaming
from common.ui import prefs
from common.ui.tk_ui import WrapLabel, paned
from common.ui.viewport import Viewport

SHADER_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "outputs", "shaders", "carbon")

AS_PLACED = "as placed"          # the sky dome with the texture it names itself

MOVE_KEYS = {"w": (1, 0, 0), "up": (1, 0, 0), "s": (-1, 0, 0), "down": (-1, 0, 0), "a": (0, -1, 0), "left": (0, -1, 0),
             "d": (0, 1, 0), "right": (0, 1, 0), "q": (0, 0, -1), "e": (0, 0, 1)}


def region_of(stream_path):
    """TRACKS/STREAML5RA.BUN -> TRACKS/L5RA.BUN (None when there is no such file)."""
    folder, name = os.path.split(stream_path)
    if not name.lower().startswith("stream"):
        return None
    want = name[6:].lower()
    for n in os.listdir(folder or "."):
        if n.lower() == want:
            return os.path.join(folder, n)
    return None


def eye_of(cam):
    return cam.basis()[0]


def set_eye(cam, eye):
    """Put the camera there, looking the same way (the look-at point is kept `dist` ahead of it)."""
    cam.target = np.array(cam.target, float) + (np.array(eye, float) - eye_of(cam))


def look(cam, dyaw, dpitch):
    """Turn around the camera's own position (first person), not around the look-at point."""
    eye = eye_of(cam)
    cam.yaw += dyaw
    cam.pitch = max(-1.5, min(1.5, cam.pitch + dpitch))
    set_eye(cam, eye)


class StreamViewport(Viewport):
    """A viewport whose scene lives in the render process (a streamed world): only the camera is sent.
    Mouse: left drag looks around, right drag slides, wheel moves forward and back, a left click picks."""

    def __init__(self, parent, later, get_engine):
        super().__init__(parent, later, get_engine)
        self.on_pick = None
        self._click = None
        for b in self.shading_buttons:          # the streamed world has no lighting that would use it
            b.state(["disabled"])

    def _press(self, e, kind):
        super()._press(e, kind)
        self._click = (e.x, e.y) if kind == "orbit" else None

    def _release(self, e):
        super()._release(e)
        if self._click and abs(e.x - self._click[0]) + abs(e.y - self._click[1]) <= 4 and self.on_pick:
            self.on_pick(e.x, e.y)
        self._click = None

    def _motion(self, e):
        if not self._drag:
            return
        kind, x, y = self._drag
        self._drag = (kind, e.x, e.y)
        if kind == "orbit":
            look(self.cam, -(e.x - x) * 0.004, (e.y - y) * 0.004)
        else:
            _eye, _f, right, up = self.cam.basis()
            self.cam.target = self.cam.target + (-right * (e.x - x) + up * (e.y - y)) * 0.1
        self.redraw(fast=True)

    def _zoom(self, factor):
        self.cam.target = self.cam.target + self.cam.basis()[1] * (6.0 if factor < 1.0 else -6.0)
        self.redraw(fast=True)

    def _send(self):
        self._pending = False
        eng = self._get_engine()
        self._engine = eng
        w, h = max(self.canvas.winfo_width(), 16), max(self.canvas.winfo_height(), 16)
        eng.request(self.cam, w, h, self.mode.get(), self.shading.get(), self._fast, 0.6 if self._fast else 1.0, self.owner)
        if not self._polling:
            self._polling = True
            self._later(10, self._poll)

    def frame(self):
        self.redraw()

    def reset(self):
        """Level the view, facing north, from where the camera is."""
        eye = eye_of(self.cam)
        self.cam.yaw, self.cam.pitch, self.cam.dist = -math.pi / 2, 0.05, 10.0
        set_eye(self.cam, eye)
        self.redraw()


class StreamView(ttk.Frame):
    def __init__(self, parent, host):
        super().__init__(parent)
        self.host = host
        self.plan = None
        self.path = self.region_path = ""
        self.active = False
        self.engine = None
        self.state = {}
        self.revision = None
        self.sent_focus = None
        self.snap_ground = False
        self.zoom = 1.0
        self.keys = set()
        self._view_set = False
        self.pick_shown = 0                                 # number of the newest click whose answer is shown
        self.shaders = ""                                   # folder of the built shaders, '' = built-in shader
        self.shader_text = ""
        self._shader_job = None
        self._ov = {}                                       # what was read for the overlays: network, packs, links ...
        self._ov_sent = {}                                  # layer -> the setting it was sent with (None = removed)
        self._ov_job = None
        self._ov_dirty = False
        self._ov_note = ""
        self._links_window = False
        self._build()

    # ----------------------------------------------------------------------------------------- window
    def _build(self):
        opts = ttk.Frame(self)
        opts.pack(fill=tk.X, pady=(0, 2))

        def box(label, var, width, **kw):
            ttk.Label(opts, text=label).pack(side=tk.LEFT, padx=(8, 2))
            sp = ttk.Spinbox(opts, textvariable=var, width=width, command=self.send_options, **kw)
            sp.pack(side=tk.LEFT)
            sp.bind("<Return>", lambda e: self.send_options())
            sp.bind("<FocusOut>", lambda e: self.send_options())
        ttk.Label(opts, text="LOD").pack(side=tk.LEFT)
        self.lod_var = tk.StringVar(value="A")
        lod = ttk.Combobox(opts, textvariable=self.lod_var, values=["A", "B", "C"], state="readonly", width=3)
        lod.pack(side=tk.LEFT, padx=2)
        lod.bind("<<ComboboxSelected>>", lambda e: self.send_options())
        self.bright_var, self.power_var, self.fog_var = tk.DoubleVar(value=2.0), tk.DoubleVar(value=1.0), tk.IntVar(value=1500)
        box("Brightness", self.bright_var, 5, from_=0.2, to=8.0, increment=0.1, format="%.1f")
        box("Vertex power", self.power_var, 5, from_=0.2, to=4.0, increment=0.1, format="%.1f")
        box("Fog distance", self.fog_var, 6, from_=100, to=20000, increment=250, format="%.0f")
        self.reflect_var = tk.DoubleVar(value=0.3)
        box("Road reflection", self.reflect_var, 5, from_=0.0, to=3.0, increment=0.1, format="%.1f")
        self.fog_on, self.hidden_on = tk.BooleanVar(value=True), tk.BooleanVar(value=False)
        ttk.Checkbutton(opts, text="Fog", variable=self.fog_on, command=self.send_options).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Checkbutton(opts, text="Hidden objects", variable=self.hidden_on, command=self.send_options).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Label(opts, text="Sky").pack(side=tk.LEFT, padx=(8, 2))
        self.sky_var = tk.StringVar(value=AS_PLACED)
        self.sky_box = ttk.Combobox(opts, textvariable=self.sky_var, values=[AS_PLACED], state="readonly", width=20)
        self.sky_box.pack(side=tk.LEFT)
        self.sky_box.bind("<<ComboboxSelected>>", lambda e: self.send_options())
        ttk.Label(opts, text="Moon").pack(side=tk.LEFT, padx=(8, 2))
        self.moon_var = tk.StringVar(value=AS_PLACED)
        self.moon_box = ttk.Combobox(opts, textvariable=self.moon_var, values=[AS_PLACED, "none"], state="readonly", width=20)
        self.moon_box.pack(side=tk.LEFT)
        self.moon_box.bind("<<ComboboxSelected>>", lambda e: self.send_options())
        ttk.Button(opts, text="Rebuild shaders", command=lambda: self.prepare_shaders(force=True)).pack(side=tk.LEFT, padx=8)
        self.flares_on, self.emitters_on, self.lights_on = tk.BooleanVar(value=True), tk.BooleanVar(value=True), tk.BooleanVar(value=False)
        self.motion_on, self.texture_anim_on = tk.BooleanVar(value=True), tk.BooleanVar(value=True)
        self.mirror_on = tk.BooleanVar(value=True)
        layers = ttk.Frame(self)
        layers.pack(fill=tk.X)
        for label, var in (("Flares", self.flares_on), ("Emitters", self.emitters_on), ("Light packs", self.lights_on), ("Moving objects", self.motion_on), ("Texture animation", self.texture_anim_on), ("Road mirror", self.mirror_on)):
            ttk.Checkbutton(layers, text=label, variable=var, command=self.send_options).pack(side=tk.LEFT, padx=(0, 10))
        self.lanes_on, self.decision_on, self.notraffic_on, self.collision_on = (tk.BooleanVar(value=False) for _ in range(4))
        over = ttk.Frame(self)
        over.pack(fill=tk.X)
        self.groups_on, self.fill_on = tk.BooleanVar(value=False), tk.BooleanVar(value=False)
        self._ov_groups = None                              # None = every barrier group, else the set of group numbers to show
        for label, var in (("Lanes", self.lanes_on), ("Decision lanes", self.decision_on), ("NoTraffic lanes", self.notraffic_on),
                           ("Collision walls", self.collision_on), ("Barrier groups", self.groups_on), ("Solid fill", self.fill_on)):
            ttk.Checkbutton(over, text=label, variable=var, command=self.overlays_changed).pack(side=tk.LEFT, padx=(0, 10))
        self.race_on, self.race_shortcuts, self.race_route, self.race_barriers = (tk.BooleanVar(value=v) for v in (False, True, True, True))
        self._race_name, self._race_report, self._race_start, self._race_win = "", "", None, None
        self.race_names, self.race_language = tk.BooleanVar(value=False), tk.StringVar(value="English")
        ttk.Checkbutton(over, text="Race preview", variable=self.race_on, command=self.race_toggled).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(over, text="Races...", command=self.show_races).pack(side=tk.LEFT, padx=(0, 10))
        self.markers_on, self.marker_ring = tk.BooleanVar(value=False), tk.StringVar(value="(no ring)")
        ttk.Checkbutton(over, text="Event markers", variable=self.markers_on, command=self.overlays_changed).pack(side=tk.LEFT, padx=(0, 4))
        self.marker_ring_box = ttk.Combobox(over, textvariable=self.marker_ring, values=["(no ring)"], state="readonly", width=24)
        self.marker_ring_box.pack(side=tk.LEFT, padx=(0, 10))
        self.marker_ring_box.bind("<<ComboboxSelected>>", lambda e: self.overlays_changed())
        self.light_dist_var = tk.IntVar(value=250)
        ttk.Label(over, text="Light distance").pack(side=tk.LEFT)
        sp = ttk.Spinbox(over, textvariable=self.light_dist_var, width=5, from_=25, to=5000, increment=25, command=self.send_options)
        sp.pack(side=tk.LEFT, padx=(2, 10))
        sp.bind("<Return>", lambda e: self.send_options())
        sp.bind("<FocusOut>", lambda e: self.send_options())
        ttk.Button(over, text="Barrier links...", command=self.show_links).pack(side=tk.LEFT, padx=4)
        self.overlay_text = ttk.Label(over, text="")
        self.overlay_text.pack(side=tk.LEFT, padx=8)
        self.status = WrapLabel(self, text="Pick a stream file above.")
        self.status.pack(fill=tk.X)
        main = paned(self, "horizontal")
        main.pack(fill=tk.BOTH, expand=True, pady=2)
        self.map = tk.Canvas(main, width=300, background="#202024", highlightthickness=0)
        self.view = StreamViewport(main, self.host.later, self.host.engine)
        main.add(self.map, weight=0)
        main.add(self.view, weight=1)
        self.main = main
        self.view.on_pick = self.pick
        self.props = ttk.Frame(main, width=340)
        bar = ttk.Frame(self.props)
        bar.pack(fill=tk.X)
        ttk.Label(bar, text="Properties").pack(side=tk.LEFT)
        ttk.Button(bar, text="Close", command=self.unselect).pack(side=tk.RIGHT)
        ttk.Button(bar, text="Copy", command=self.copy_props).pack(side=tk.RIGHT)
        self.tree = ttk.Treeview(self.props, columns=("value",), selectmode="extended")
        self.tree.heading("#0", text="Property")
        self.tree.heading("value", text="Value")
        self.tree.column("#0", width=110, stretch=False)
        self.tree.column("value", width=420, stretch=True)
        across = ttk.Scrollbar(self.props, orient=tk.HORIZONTAL, command=self.tree.xview)
        down = ttk.Scrollbar(self.props, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(xscrollcommand=across.set, yscrollcommand=down.set)
        across.pack(side=tk.BOTTOM, fill=tk.X)
        down.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.pack(fill=tk.BOTH, expand=True)
        self.view.canvas.bind("<Escape>", lambda e: self.unselect())
        self.map.bind("<Configure>", lambda e: self.draw_map())
        self.map.bind("<ButtonRelease-1>", self._map_click)
        self.map.bind("<MouseWheel>", lambda e: self._map_zoom(1.25 if e.delta > 0 else 0.8))
        self.map.bind("<Button-4>", lambda e: self._map_zoom(1.25))
        self.map.bind("<Button-5>", lambda e: self._map_zoom(0.8))
        self.view.canvas.bind("<KeyPress>", self._key_down)
        self.view.canvas.bind("<KeyRelease>", lambda e: self.keys.discard(e.keysym.lower()))
        self.view.canvas.bind("<FocusOut>", lambda e: self.keys.clear())

    # ----------------------------------------------------------------------------------------- open, close
    def load_file(self, path, region_path=None):
        region_path = region_path or region_of(path)
        if region_path is None:
            region_path = filedialog.askopenfilename(title="Region file of this stream file (L5RA.BUN ...)", initialdir=os.path.dirname(path))
            if not region_path:
                return False
        try:
            plan = streaming.StreamPlan(region_path)
            if not plan.boundaries:
                raise ValueError("no drivable sections in the region file")
        except Exception as exc:
            self.status.configure(text="%s: %s" % (os.path.basename(region_path), exc))
            return False
        same = path == self.path
        self.close()
        self.plan, self.path, self.region_path = plan, path, region_path
        self._ov, self._ov_sent = {}, {}
        if not same or not self._view_set:
            b = min(plan.boundaries, key=lambda x: x.ID)
            self.view.reset()
            set_eye(self.view.cam, (b.pos[0], b.pos[1], 5.0))
            self.snap_ground, self._view_set, self.zoom = True, True, 1.0
        self.open()
        return True

    def open(self):
        if self.plan is None or self.active:
            return
        self.active = True
        self.engine = None
        self.prepare_shaders()
        self.status.configure(text="Opening %s ..." % os.path.basename(self.path))
        self.draw_map()
        self._tick()

    def close(self):
        """The render process lets go of the world (the position is kept)."""
        if self.active:
            self.active = False
            self.view.release()
            self.state, self.revision, self.sent_focus = {}, None, None
            self.pick_shown = 0
            self.close_props()

    def send_options(self):
        if not self.active or self.engine is None:
            return
        try:
            o = dict(lod="ABC".index(self.lod_var.get()), show_hidden=bool(self.hidden_on.get()), power=float(self.power_var.get()),
                     brightness=float(self.bright_var.get()), fog=bool(self.fog_on.get()), fog_distance=float(self.fog_var.get()),
                     reflection=float(self.reflect_var.get()), sky="" if self.sky_var.get() == AS_PLACED else self.sky_var.get(),
                     moon="" if self.moon_var.get() == AS_PLACED else self.moon_var.get(), mirror=bool(self.mirror_on.get()), shaders=self.shaders, flares=bool(self.flares_on.get()),
                     emitters=bool(self.emitters_on.get()), lights=bool(self.lights_on.get()), animations=bool(self.motion_on.get()), texture_anim=bool(self.texture_anim_on.get()),
                     light_distance=float(self.light_dist_var.get()), fill=bool(self.fill_on.get()))
        except (tk.TclError, ValueError):
            return
        self.engine.world_options(o, self.view.owner)

    def prepare_shaders(self, force=False):
        """Build the game's shaders (in a thread) when a dx9dec folder is set and they are missing or out of date."""
        if not self.path or self._shader_job is not None:
            return
        saved = prefs.load()
        folder, detail = saved["dx9dec"], saved["shader_detail"]
        game = os.path.dirname(os.path.dirname(os.path.abspath(self.path)))          # <game>/TRACKS/STREAM....BUN
        out = os.path.abspath(SHADER_FOLDER)
        if not force and shader_build.up_to_date(out, game, detail):
            self.shaders, self.shader_text = out, "game shaders"
            return
        if not folder:
            self.shaders, self.shader_text = "", "plain shader (set the dx9dec folder in Settings)"
            return
        job = self._shader_job = {}

        def run():
            try:
                job["index"] = shader_build.build(folder, game, out, detail)
            except Exception as exc:
                job["error"] = "%s: %s" % (type(exc).__name__, exc)
        job["thread"] = threading.Thread(target=run, daemon=True)
        self.shader_text = "building shaders ..."
        job["thread"].start()

    def _shader_tick(self):
        job = self._shader_job
        if job is None or job["thread"].is_alive():
            return
        self._shader_job = None
        if "error" in job:
            self.shaders, self.shader_text = "", "plain shader: " + job["error"]
        else:
            failed = job["index"]["failed"]
            self.shaders = os.path.abspath(SHADER_FOLDER)
            self.shader_text = "game shaders" + ("" if not failed else " (%d effects plain)" % len(failed))
        if self.engine is not None:
            self.send_options()
            self.engine.world_options(dict(reload=True), self.view.owner)

    # ----------------------------------------------------------------------------------------- properties
    def pick(self, x, y):
        if self.active and self.engine is not None:
            c = self.view.canvas
            self.engine.world_pick(self.view.cam, max(c.winfo_width(), 16), max(c.winfo_height(), 16), x, y, self.view.owner)

    def unselect(self):
        """Close the panel and take the outline off the object."""
        self.close_props()
        if self.active and self.engine is not None:
            self.engine.world_unpick(self.view.owner)

    def show_props(self, rows):
        self.tree.delete(*self.tree.get_children())
        for name, value in rows:
            self.tree.insert("", tk.END, text=name, values=(value,))
        if str(self.props) not in self.main.panes():
            self.main.add(self.props, weight=0)

    def close_props(self):
        if str(self.props) in self.main.panes():
            self.main.forget(self.props)

    def copy_props(self):
        """The selected rows, or all of them, as text."""
        rows = self.tree.selection() or self.tree.get_children()
        self.clipboard_clear()
        self.clipboard_append("\n".join("%s\t%s" % (self.tree.item(r, "text"), self.tree.item(r, "values")[0]) for r in rows))

    # ----------------------------------------------------------------------------------------- running
    def _key_down(self, e):
        k = e.keysym.lower()
        if k in ("shift_l", "shift_r"):
            self.keys.add("shift")
        elif k in MOVE_KEYS:
            self.keys.add(k)

    def move(self, forward, side, up, seconds=0.05):
        cam = self.view.cam
        speed = 40.0 * (4.0 if "shift" in self.keys else 1.0) * seconds
        f = np.array([-math.cos(cam.yaw), -math.sin(cam.yaw), 0.0])
        r = np.array([f[1], -f[0], 0.0])
        cam.target = cam.target + (f * forward + r * side + np.array([0.0, 0.0, up * 0.5])) * speed

    def _tick(self):
        if not self.active:
            return
        try:
            eng = self.host.engine()
            if eng is not self.engine:                        # first run, or the renderer was changed in Settings
                self.engine = eng
                eng.world_open(self.region_path, self.path, self.view.owner)
                self.sent_focus = self.revision = None
                self.send_options()
                self._ov_sent = {}
                self._ov_dirty = True
            step = [MOVE_KEYS[k] for k in self.keys if k in MOVE_KEYS]
            if step:
                self.move(*[sum(c) for c in zip(*step)])
                self.view.redraw(fast=True)
            x, y, z = [float(v) for v in eye_of(self.view.cam)]
            if self.sent_focus is None or (x - self.sent_focus[0]) ** 2 + (y - self.sent_focus[1]) ** 2 + (z - self.sent_focus[2]) ** 2 > 4.0:
                self.sent_focus = (x, y, z)
                eng.world_focus(x, y, z, self.view.owner)
                self.draw_position()
            self._shader_tick()
            self._overlay_tick()
            self._overlay_label()
            eng.poll(-1)
            state = eng.world_states.get(self.view.owner)
            if state is not None:
                self._take(state)
                if not self.view._drag and ((self.emitters_on.get() and state.get("emitters")) or self.flares_on.get() or
                                            (self.motion_on.get() and state.get("moving")) or (self.texture_anim_on.get() and state.get("live"))):
                    self.view.redraw()                          # particles, blinking flares and moving objects
        finally:
            self.host.later(50, self._tick)

    # ----------------------------------------------------------------------------------------- overlays
    def overlays_changed(self):
        self._ov_dirty = True
        self.send_options()                                 # Solid fill also fills the light ranges

    def _want(self):
        """layer -> its setting (None = off). The setting decides when a layer is built again."""
        fill = bool(self.fill_on.get())
        groups = None if self._ov_groups is None else frozenset(self._ov_groups)
        return dict(lanes=(bool(self.decision_on.get()), bool(self.notraffic_on.get()), fill) if self.lanes_on.get() else None,
                    collision=(fill,) if self.collision_on.get() else None,
                    collision_groups=(fill, groups) if self.groups_on.get() else None,
                    markers=((self.marker_ring.get(), fill) if self.markers_on.get() else None),
                    race=((self._race_name, bool(self.race_shortcuts.get()), bool(self.race_route.get()), bool(self.race_barriers.get()), fill, self.race_language.get())
                          if self.race_on.get() and self._race_name else None))

    def _read(self, what):
        """The data an overlay needs, read once per stream file (runs in the job thread)."""
        import overlays                                 # imported here: the overlays are only needed once a layer is switched on
        from common.tracks import carp, collision_pack, scenery
        ov, game = self._ov, os.path.dirname(os.path.dirname(os.path.abspath(self.path)))
        if what == "network" and "network" not in ov:
            with open(self.region_path, "rb") as f:
                data = f.read()
            offset = carp.find_carp_offset(data)
            network = carp.load_road_network_from_carp(data, offset) if offset is not None else None
            if network is None or not network.nodes:
                raise ValueError("no road network in %s" % os.path.basename(self.region_path))
            ov["network"] = network
            from common.tracks import trackpath
            import race_preview
            ov["roads"] = race_preview.prepare_roads(network, trackpath.load_track_paths(data))
        elif what == "packs" and "packs" not in ov:
            ov["packs"] = collision_pack.load_collision_packs(self.path)
        elif what == "links" and "links" not in ov:
            self._read("packs")
            with open(self.region_path, "rb") as f:
                groups = scenery.parse_stream_scenery(f.read()).groups
            calls, note = {}, ""
            try:
                import race_scan
                calls = race_scan.barrier_calls(race_scan.Vault.from_game_files(game))
            except Exception as exc:                        # without the race data every group stays uncalled
                note = "race data not read (%s: %s)" % (type(exc).__name__, str(exc)[:60])
            ov["links"] = overlays.barrier_links(groups, ov["packs"], calls)
            ov["links_note"] = note
        elif what == "markers" and "markers" not in ov:
            import event_marker_layer
            ov["markers"] = event_marker_layer.load(game)
        elif what == "races" and "races" not in ov:
            import race_preview
            ov["races"] = race_preview.load_races(game=game)
            ov["strings"], ov["strings_note"] = race_preview.load_strings(game)
        return ov.get(what)

    def _build_race(self, setting):
        """(layer, report text, start point) of one race: its objects, the route over the game's roads and the barrier walls it calls."""
        import overlays
        import race_preview
        name, show_shortcut_route, show_route, show_barriers, fill, language = setting
        network = self._read("network")
        ctx = dict(data=self._read("races"), network=network, roads=self._ov["roads"], packs=self._read("packs"), links=self._read("links"),
                   strings=self._ov.get("strings"), strings_note=self._ov.get("strings_note", ""))
        done = race_preview.compute_race(ctx, name, language)
        layers = [race_preview.race_layer(done["objects"], done["route"], fill, show_route, done["route_shortcuts"], show_shortcut_route)]
        if show_barriers and done["numbers"]:
            layers.append(overlays.collision_layer(ctx["packs"], ctx["links"], "groups", done["numbers"], fill))
        start = next(((float(o["x"]), float(o["y"]), float(o["z"])) for o in done["objects"] if o["role"] == "start"), None)
        return race_preview.join_layers(*layers), done["report"], start

    def _overlay_tick(self):
        import overlays
        job = self._ov_job
        if job is not None:
            if job["thread"].is_alive():
                return
            self._ov_job = None
            if "error" in job:
                self._ov_note = "%s: %s" % (job["name"], job["error"])
                self._ov_sent[job["name"]] = job["setting"]                 # do not try again until the setting changes
            elif job["name"] == "races":
                self._ov_note = ""
                self._open_races_window()
            elif job["name"] == "links":
                self._ov_note = overlays.summary(self._ov["links"]) + (" - " + self._ov["links_note"] if self._ov["links_note"] else "")
                if self._links_window:
                    self._links_window = False
                    self._open_links_window()
            else:
                if job["name"] == "race":
                    self._race_report, self._race_start = job["report"], job["start"]
                    self._refresh_race_window()
                self.engine.world_overlay(job["name"], job["data"], self.view.owner)
                if job["name"] == "race":
                    self.engine.world_markers(job.get("flares", []), self.view.owner, "race")
                if job["name"] == "markers":
                    self.engine.world_markers(job["placements"], self.view.owner)
                    self.marker_ring_box.configure(values=["(no ring)"] + job["rings"])
                self._ov_note = job.get("note", "") if job["name"] == "markers" else ""
                self._ov_sent[job["name"]] = job["setting"]
                self._ov_dirty = True
        if self._ov_job is not None or not self._ov_dirty or self.engine is None or not self.path:
            return
        self._ov_dirty = False
        for name, setting in self._want().items():
            if self._ov_sent.get(name, None) == setting and name in self._ov_sent:
                continue
            if setting is None:
                self.engine.world_overlay(name, None, self.view.owner)
                if name == "markers":
                    self.engine.world_markers([], self.view.owner)
                if name == "race":
                    self.engine.world_markers([], self.view.owner, "race")
                self._ov_sent[name] = None
                self.view.redraw()
                continue
            self._start_job(name, setting)
            self._ov_dirty = True
            return
        self.view.redraw()

    def _overlay_label(self):
        counts = (self.state or {}).get("overlay") or {}
        text = " - ".join(t for t in (", ".join("%d %s lines" % (n, k) for k, n in sorted(counts.items())), self._ov_note) if t)
        if text != self.overlay_text.cget("text"):
            self.overlay_text.configure(text=text)

    def _start_job(self, name, setting):
        import overlays
        job = self._ov_job = dict(name=name, setting=setting)

        def run():
            try:
                if name == "lanes":
                    job["data"] = overlays.lane_layer(self._read("network"), decision=setting[0], no_traffic=setting[1], fill=setting[2])
                elif name == "collision":
                    job["data"] = overlays.collision_layer(self._read("packs"), None, "base", None, setting[0])
                elif name == "collision_groups":
                    job["data"] = overlays.collision_layer(self._read("packs"), self._read("links"), "groups", setting[1], setting[0])
                elif name == "race":
                    job["data"], job["report"], job["start"] = self._build_race(setting)
                    import race_preview
                    from common.hash.hashing import vlt_hash
                    races = self._read("races")
                    objects = races["objects"].get(setting[0], [])
                    job["flares"] = race_preview.flare_placements(objects, vlt_hash)
                    race = next((r for r in races["races"] if r["race"] == setting[0]), {})
                    traps, source = race_preview.speed_traps(race, objects, races.get("positions", {}))
                    identity = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
                    job["flares"] += [(vlt_hash(race_preview.TRAP_GROUP), at, identity) for at in traps]
                    job["report"] += "\nflares: %d, speed cameras: %d%s" % (len(job["flares"]) - len(traps), len(traps),
                                                                          " (%s)" % source if traps else "")
                elif name == "markers":
                    import event_marker_layer
                    got = self._read("markers")
                    job["rings"], job["note"] = sorted(got["rings"]), got["note"]
                    job["data"] = event_marker_layer.layer(got["rows"], got["rings"].get(setting[0]), fill=setting[1])
                    job["placements"] = event_marker_layer.placements(got["rows"])
                else:
                    self._read(name)
            except Exception as exc:
                job["error"] = "%s: %s" % (type(exc).__name__, str(exc)[:100])
        job["thread"] = threading.Thread(target=run, daemon=True)
        self._ov_note = "building %s ..." % name
        job["thread"].start()

    def race_toggled(self):
        if self.race_on.get() and not self._race_name:
            self.show_races()
        self.overlays_changed()

    def show_races(self):
        """Window with the races of the game: pick one and it is shown in the 3D view."""
        if "races" in self._ov:
            self._open_races_window()
        elif self.path and self._ov_job is None:
            self._start_job("races", None)

    def _open_races_window(self):
        if self._race_win is not None and self._race_win.winfo_exists():
            self._race_win.lift()
            return
        data = self._ov["races"]
        win = self._race_win = tk.Toplevel(self)
        win.title("Races - %d from the game" % len(data["races"]))
        body = ttk.Frame(win)
        body.pack(fill=tk.BOTH, expand=True, padx=6, pady=4)

        def picked(race):
            self._race_name, self._race_report = race["race"], "building the race ..."
            self.race_on.set(True)
            self._refresh_race_window()
            self.overlays_changed()
        import race_list_widget
        rlist = race_list_widget.RaceList(body, picked, on_language=lambda: self.overlays_changed() if self._race_name else None,
                                          names=self.race_names, language=self.race_language)
        rlist.pack(side=tk.LEFT, fill=tk.Y)
        rlist.set_races(data["races"], self._ov.get("strings"))
        rlist.select(self._race_name)
        text = tk.Text(body, width=64, height=22, wrap="word")
        text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(6, 0))
        self._race_text = text
        bottom = ttk.Frame(win)
        bottom.pack(fill=tk.X, padx=6, pady=4)
        for label, var in (("Show race", self.race_on), ("Route with shortcuts", self.race_shortcuts), ("Route", self.race_route), ("Barrier walls", self.race_barriers)):
            ttk.Checkbutton(bottom, text=label, variable=var, command=self.overlays_changed).pack(side=tk.LEFT, padx=(0, 10))

        def go_start():
            # the camera is what moves; the streaming focus follows it on the next tick
            if self._race_start is not None:
                x, y, z = self._race_start
                set_eye(self.view.cam, (x, y, z + 3.0))
                self.snap_ground, self.sent_focus = True, None
                self.draw_position()
                self.view.redraw()
        ttk.Button(bottom, text="Go to start", command=go_start).pack(side=tk.LEFT, padx=4)
        self._refresh_race_window()

    def _refresh_race_window(self):
        win = self._race_win
        if win is not None and win.winfo_exists():
            self._race_text.delete("1.0", tk.END)
            self._race_text.insert("1.0", self._race_report or "Pick a race.")

    def show_links(self):
        """Window with the barrier links: collision group number, scenery group, how the race data calls it."""
        if "links" in self._ov:
            self._open_links_window()
        elif self.path and self._ov_job is None:
            self._links_window = True
            self._start_job("links", None)

    def _open_links_window(self):
        import overlays
        rows = self._ov["links"]
        win = tk.Toplevel(self)
        win.title("Barrier links - %s" % overlays.summary(rows))
        cols = ("group_number", "key", "name", "race_form", "call_as", "races", "instances", "sections", "status")
        tree = ttk.Treeview(win, columns=cols, show="headings", height=24, selectmode="extended")
        for c in cols:
            tree.heading(c, text=c)
            tree.column(c, width=170 if c in ("name", "call_as") else 90, anchor="w")
        for r in rows:
            tree.insert("", "end", values=[r[c] for c in cols])
        bar = ttk.Scrollbar(win, command=tree.yview)
        tree.configure(yscrollcommand=bar.set)

        def save():
            path = filedialog.asksaveasfilename(parent=win, title="Save barrier links", defaultextension=".tsv", initialfile="barrier_links.tsv")
            if path:
                overlays.write_links_tsv(rows, path)
        def show(only):
            """Barrier groups layer: only the selected groups (rows with a group number), or all of them."""
            numbers = set(int(tree.item(i, "values")[0]) for i in tree.selection()) - {0} if only else None
            if only and not numbers:
                return
            self._ov_groups = numbers
            self.groups_on.set(True)
            self.overlays_changed()
        bottom = ttk.Frame(win)
        bottom.pack(side=tk.BOTTOM, fill=tk.X)
        ttk.Button(bottom, text="Save TSV...", command=save).pack(side=tk.LEFT, padx=4, pady=4)
        ttk.Button(bottom, text="Show selected groups", command=lambda: show(True)).pack(side=tk.LEFT, padx=4)
        ttk.Button(bottom, text="Show all groups", command=lambda: show(False)).pack(side=tk.LEFT, padx=4)
        ttk.Label(bottom, text=self._ov.get("links_note", "")).pack(side=tk.LEFT, padx=8)
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        bar.pack(side=tk.RIGHT, fill=tk.Y)

    def _take(self, state):
        if state is self.state:
            return
        old, self.state = self.state, state
        if state.get("error"):
            self.status.configure(text=state["error"])
            return
        skies = [AS_PLACED] + state.get("skies", [])
        if list(self.sky_box.cget("values")) != skies:
            self.sky_box.configure(values=skies)
            self.moon_box.configure(values=[AS_PLACED, "none"] + [n for n in skies if "MOON" in n])
        picked = state.get("picked")
        if picked and picked[0] != self.pick_shown:
            self.pick_shown = picked[0]
            if picked[1] is None:
                self.close_props()
            else:
                self.show_props(picked[1])
        if state["revision"] != self.revision:
            self.revision = state["revision"]
            self.view.redraw()
        if self.snap_ground and state.get("ground") is not None and not state["pending"]:
            self.snap_ground = False
            eye = eye_of(self.view.cam)
            set_eye(self.view.cam, (eye[0], eye[1], state["ground"] + 3.0))
            self.view.redraw()
        self.view.stats.configure(text="%d instances, %d triangles, %d draws" % (state["instances"], state["triangles"], state["draws"]))
        text = "Section %s: %d of %d sections loaded, %d solids, %d textures, %d MB on the GPU, %d MB read" % (
            state["zone"], len(state["wanted"]) - len(state["pending"]) - len(state["failed"]), len(state["wanted"]), state["solids"],
            state["textures"], state["gpu_bytes"] >> 20, state["read_bytes"] >> 20)
        if state["pending"]:
            text += " - loading ..."
        if state["failed"]:
            n, why = next(iter(state["failed"].items()))
            text += " - %d failed, first: section %s: %s" % (len(state["failed"]), n, why)
        if state["notes"]:
            text += " - %s" % state["notes"][0]
        text += " - %d emitters, %d lights, %d moving objects, %d animated texture parts" % (state.get("emitters", 0), state.get("lights", 0),
                                                                                          state.get("moving", 0), state.get("live", 0))
        tm = state.get("timing")
        if tm and state["pending"]:
            text += " - seconds: groups %.1f, effects %.1f, decode %.1f (%d), add %.1f (%d), draw lists %.1f (%d)" % (
                tm.get("groups", 0), tm.get("effects", 0), tm.get("decode", 0), tm.get("decodes", 0), tm["add"], tm["adds"], tm["record"], tm["records"])
        if state.get("hidden_movers"):
            text += " - " + state["hidden_movers"]
        if state.get("geometry_note"):
            text += " - " + state["geometry_note"]
        if state.get("effect_note"):
            text += " - " + state["effect_note"]
        text += " - " + self.shader_text
        if self.engine is not None and self.engine.errors:        # something went wrong in the render process: its last line
            text += " - ERROR: " + self.engine.errors[-1].strip().splitlines()[-1][:200]
        self.status.configure(text=text)
        if old.get("zone") != state["zone"] or old.get("loaded") != state["loaded"]:
            self.draw_map()

    # ----------------------------------------------------------------------------------------- map
    def _transform(self):
        """(scale, x0, y0, width, height) of the map: everything at zoom 1, else centred on the position."""
        w, h = max(self.map.winfo_width(), 50), max(self.map.winfo_height(), 50)
        xs = [v for b in self.plan.boundaries for v in (b.boundsMin[0], b.boundsMax[0])]
        ys = [v for b in self.plan.boundaries for v in (b.boundsMin[1], b.boundsMax[1])]
        scale = 0.95 * min(w / max(max(xs) - min(xs), 1.0), h / max(max(ys) - min(ys), 1.0))
        cx, cy = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2
        if self.zoom > 1.0:
            cx, cy = [float(v) for v in eye_of(self.view.cam)[:2]]
        return scale * self.zoom, cx, cy, w, h

    def draw_map(self):
        self.map.delete("all")
        if self.plan is None:
            return
        s, cx, cy, w, h = self._transform()
        zone = self.plan.base_of.get(self.state.get("zone"), self.state.get("zone"))
        wanted, loaded = set(self.state.get("wanted", ())), set(self.state.get("loaded", ()))
        for b in self.plan.boundaries:
            pts = [c for x, y in b.points for c in (w / 2 + (x - cx) * s, h / 2 - (y - cy) * s)]
            if len(pts) < 6:
                continue
            fill = "#b08020" if b.ID == zone else ("#2e6e46" if b.ID in loaded else ("#585838" if b.ID in wanted else ""))
            self.map.create_polygon(pts, fill=fill, outline="#6a6a78")
        self.draw_position()

    def draw_position(self):
        if self.plan is None:
            return
        self.map.delete("pos")
        s, cx, cy, w, h = self._transform()
        cam = self.view.cam
        ex, ey = eye_of(cam)[:2]
        x, y = w / 2 + (ex - cx) * s, h / 2 - (ey - cy) * s
        self.map.create_line(x, y, x - 16 * math.cos(cam.yaw), y + 16 * math.sin(cam.yaw), fill="#ffffff", arrow="last", tags="pos")
        self.map.create_oval(x - 3, y - 3, x + 3, y + 3, fill="#ff4040", outline="", tags="pos")

    def jump(self, x, y):
        set_eye(self.view.cam, (x, y, float(eye_of(self.view.cam)[2])))
        self.snap_ground = True
        self.sent_focus = None
        self.view.redraw()

    def _map_click(self, e):
        if self.plan is None:
            return
        s, cx, cy, w, h = self._transform()
        self.jump(cx + (e.x - w / 2) / s, cy - (e.y - h / 2) / s)
        self.draw_map()

    def _map_zoom(self, factor):
        self.zoom = max(1.0, min(self.zoom * factor, 40.0))
        self.draw_map()
