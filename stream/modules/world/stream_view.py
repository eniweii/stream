"""World tab, "Stream like the game": the camera's look-at point is the streaming position. The render process loads and unloads the
sections the game would (common/tracks/streaming), a map shows the drivable sections, a click on it jumps there.

The camera is first person. Keys (after a click on the 3D view): W A S D or the arrows move, Q / E down / up, Shift moves four
times as fast. Mouse: left drag looks around, right drag slides, wheel moves forward and back."""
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
    Mouse: left drag looks around, right drag slides, wheel moves forward and back."""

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
        self.shaders = ""                                   # folder of the built shaders, '' = built-in shader
        self.shader_text = ""
        self._shader_job = None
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
        ttk.Button(opts, text="Rebuild shaders", command=lambda: self.prepare_shaders(force=True)).pack(side=tk.LEFT, padx=8)
        self.flares_on, self.emitters_on, self.lights_on = tk.BooleanVar(value=True), tk.BooleanVar(value=True), tk.BooleanVar(value=False)
        self.motion_on, self.texture_anim_on = tk.BooleanVar(value=True), tk.BooleanVar(value=True)
        layers = ttk.Frame(self)
        layers.pack(fill=tk.X)
        for label, var in (("Flares", self.flares_on), ("Emitters", self.emitters_on), ("Light packs", self.lights_on), ("Moving objects", self.motion_on), ("Texture animation", self.texture_anim_on)):
            ttk.Checkbutton(layers, text=label, variable=var, command=self.send_options).pack(side=tk.LEFT, padx=(0, 10))
        self.status = WrapLabel(self, text="Pick a stream file above.")
        self.status.pack(fill=tk.X)
        main = paned(self, "horizontal")
        main.pack(fill=tk.BOTH, expand=True, pady=2)
        self.map = tk.Canvas(main, width=300, background="#202024", highlightthickness=0)
        self.view = StreamViewport(main, self.host.later, self.host.engine)
        main.add(self.map, weight=0)
        main.add(self.view, weight=1)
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

    def send_options(self):
        if not self.active or self.engine is None:
            return
        try:
            o = dict(lod="ABC".index(self.lod_var.get()), show_hidden=bool(self.hidden_on.get()), power=float(self.power_var.get()),
                     brightness=float(self.bright_var.get()), fog=bool(self.fog_on.get()), fog_distance=float(self.fog_var.get()),
                     reflection=float(self.reflect_var.get()), shaders=self.shaders, flares=bool(self.flares_on.get()),
                     emitters=bool(self.emitters_on.get()), lights=bool(self.lights_on.get()), animations=bool(self.motion_on.get()), texture_anim=bool(self.texture_anim_on.get()))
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
            eng.poll(-1)
            state = eng.world_states.get(self.view.owner)
            if state is not None:
                self._take(state)
                if not self.view._drag and ((self.emitters_on.get() and state.get("emitters")) or self.flares_on.get() or
                                            (self.motion_on.get() and state.get("moving")) or (self.texture_anim_on.get() and state.get("live"))):
                    self.view.redraw()                          # particles, blinking flares and moving objects
        finally:
            self.host.later(50, self._tick)

    def _take(self, state):
        if state is self.state:
            return
        old, self.state = self.state, state
        if state.get("error"):
            self.status.configure(text=state["error"])
            return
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
        if state.get("effect_note"):
            text += " - " + state["effect_note"]
        text += " - " + self.shader_text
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
