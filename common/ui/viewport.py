"""A 3D viewport for the render engine: toolbar (Textured / Solid / Wire, Smooth / Flat, Frame, Reset view, Save PNG) and a canvas you turn
with the left button, move with the right button and zoom with the wheel.

The picture is drawn by the render engine in its own process (common/gfx/engine): the window only sends the camera and shows what comes
back, so a heavy scene never freezes it. While you drag, the CPU engine draws a quick picture and the full one follows when you stop.

    vp = Viewport(parent, later, get_engine)     # later(ms, fn): the host's cancellable after(); get_engine(): the shared Engine
    vp.set_mesh(mesh, frame=True)                # a new scene
    vp.update_palette(matrices)                  # an animation frame of a skinned scene (mesh.skin): the engine moves the vertices
    vp.update_vertices(positions, normals)       # or move them yourself
    vp.release()                                 # this view is hidden or frozen: the engine forgets its scene
"""
import itertools
import tkinter as tk
from tkinter import filedialog, ttk

from common.gfx import software

_OWNERS = itertools.count(1)          # every viewport has its own scene and picture mailbox in the render engine


class Viewport(ttk.Frame):
    def __init__(self, parent, later, get_engine):
        super().__init__(parent)
        self._later = later
        self._get_engine = get_engine
        self._engine = None
        self.owner = next(_OWNERS)
        self.mesh = None
        self._palette = None                # the pose of a skinned mesh (kept to send again after the scene is sent again)
        self._scale = 1.0
        self._dirty = False                 # the engine has not seen the current mesh yet
        self.cam = software.Camera()
        self.photo = None
        self.last_image = None
        self._pending = False
        self._fast = False
        self._refine = None
        self._drag = None
        self._polling = False
        bar = ttk.Frame(self)
        bar.pack(fill=tk.X)
        self.mode = tk.StringVar(value="textured")
        for text, val in (("Textured", "textured"), ("Solid", "flat"), ("Wire", "wire")):
            ttk.Radiobutton(bar, text=text, value=val, variable=self.mode, command=self.redraw).pack(side=tk.LEFT, padx=2)
        ttk.Separator(bar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=6)
        self.shading = tk.StringVar(value="smooth")
        self.shading_buttons = []
        for text, val in (("Smooth", "smooth"), ("Flat", "flat")):
            b = ttk.Radiobutton(bar, text=text, value=val, variable=self.shading, command=self.redraw)
            b.pack(side=tk.LEFT, padx=2)
            self.shading_buttons.append(b)
        ttk.Button(bar, text="Frame", command=self.frame).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Button(bar, text="Reset view", command=self.reset).pack(side=tk.LEFT, padx=2)
        ttk.Button(bar, text="Save PNG...", command=self.save_png).pack(side=tk.LEFT)
        self.renderer = ttk.Label(bar, text="")
        self.renderer.pack(side=tk.RIGHT, padx=6)
        self.stats = ttk.Label(bar, text="")
        self.stats.pack(side=tk.RIGHT)
        self.canvas = tk.Canvas(self, background="#303034", highlightthickness=0)
        self.canvas.pack(fill=tk.BOTH, expand=True, pady=2)
        self.canvas.bind("<Configure>", lambda e: self.redraw())
        self.canvas.bind("<KeyPress-f>", lambda e: self.frame())
        self.canvas.bind("<ButtonPress-1>", lambda e: self._press(e, "orbit"))
        self.canvas.bind("<ButtonPress-2>", lambda e: self._press(e, "pan"))
        self.canvas.bind("<ButtonPress-3>", lambda e: self._press(e, "pan"))
        for b in ("<B1-Motion>", "<B2-Motion>", "<B3-Motion>"):
            self.canvas.bind(b, self._motion)
        for b in ("<ButtonRelease-1>", "<ButtonRelease-2>", "<ButtonRelease-3>"):
            self.canvas.bind(b, self._release)
        self.canvas.bind("<MouseWheel>", lambda e: self._zoom(0.88 if e.delta > 0 else 1.14))
        self.canvas.bind("<Button-4>", lambda e: self._zoom(0.88))
        self.canvas.bind("<Button-5>", lambda e: self._zoom(1.14))

    # ----------------------------------------------------------------------------------------- scene
    def set_mesh(self, mesh, frame=False):
        self.mesh = mesh
        self._dirty = True
        if mesh is None or getattr(mesh, "skin", None) is None:
            self._palette = None
        if frame and mesh is not None and len(mesh.triangles):
            self.cam.frame(mesh)
        self.redraw()

    def update_vertices(self, positions, normals=None, fast=True):
        """Same scene, vertices moved (an animation frame): only the vertices go to the engine."""
        eng = self._engine
        if eng is None or self._dirty or self.mesh is None:
            self.redraw(fast=fast)
            return
        eng.update_vertices(positions, normals, self.owner)
        self.redraw(fast=fast)

    def update_palette(self, matrices, fast=True):
        """A pose of a skinned scene: the engine moves the vertices (matrices (k, 4, 4), row vectors)."""
        self._palette = matrices
        eng = self._engine
        if eng is not None and not self._dirty and self.mesh is not None:
            eng.update_palette(matrices, self.owner)
        self.redraw(fast=fast)

    def release(self):
        """Hidden or frozen: the engine drops this view's scene (it is sent again when the view draws next)."""
        if self._engine is not None:
            self._engine.drop(self.owner)
        self._dirty = True
        self.photo = None
        self.last_image = None
        self.canvas.delete("all")

    def frame(self):
        if self.mesh is not None and len(self.mesh.triangles):
            self.cam.frame(self.mesh)
            self.redraw()

    def reset(self):
        self.cam = software.Camera()
        self.frame()

    # ----------------------------------------------------------------------------------------- drawing
    def redraw(self, fast=False):
        """Ask for a picture soon. fast: the quick one (while dragging); the full one follows 150 ms after the last change."""
        self._fast = fast
        if not self._pending:
            self._pending = True
            self._later(1, self._send)
        if self._refine is not None:
            try:
                self.after_cancel(self._refine)
            except tk.TclError:
                pass
            self._refine = None
        if fast:
            self._refine = self._later(150, self.redraw)

    def _send(self):
        self._pending = False
        eng = self._get_engine()
        if eng is not self._engine:
            self._engine = eng
            self._dirty = True
        if self._dirty:
            eng.set_mesh(self.mesh, self.owner)
            if self._palette is not None:
                eng.update_palette(self._palette, self.owner)
            self._dirty = False
        w, h = max(self.canvas.winfo_width(), 16), max(self.canvas.winfo_height(), 16)
        eng.request(self.cam, w, h, self.mode.get(), self.shading.get(), self._fast, 0.6 if self._fast else 1.0, self.owner)
        if not self._polling:
            self._polling = True
            self._later(10, self._poll)

    def _poll(self):
        eng = self._engine
        if eng is None:
            self._polling = False
            return
        img = eng.poll(self.owner)
        if img is not None:
            self._show(img)
        why = "  [%s]" % eng.note if eng.note and eng.software else ""        # why it is not the GPU: wgpu missing, no device ...
        self.renderer.configure(text="%s%s%s" % (eng.info, "  %d ms" % eng.last_ms if eng.last_ms else "", why))
        if eng.busy(self.owner) or not eng.ready:
            self._later(8, self._poll)
        else:
            self._polling = False

    def _show(self, img):
        from PIL import Image, ImageTk
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
        if w > 16 and h > 16 and img.size != (w, h):               # a quick picture was drawn smaller: stretch it
            img = img.resize((w, h), Image.BILINEAR)
        self.last_image = img
        self.photo = ImageTk.PhotoImage(img)
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, image=self.photo, anchor="nw")

    def wait_idle(self, timeout=60.0):
        """Block until the engine has drawn what was asked (tests, saving a picture)."""
        import time
        end = time.time() + timeout
        self.update_idletasks()
        if self._pending:                     # the request is queued on the window's timer: send it now
            self._send()
        eng = self._engine
        while eng is not None and time.time() < end:
            img = eng.poll(self.owner)
            if img is not None:
                self._show(img)
            if not eng.busy(self.owner) and self.last_image is not None:
                return True
            time.sleep(0.005)
        return False

    # ----------------------------------------------------------------------------------------- mouse
    def _press(self, e, kind):
        self._drag = (kind, e.x, e.y)
        self.canvas.focus_set()

    def _release(self, e):
        self._drag = None

    def _motion(self, e):
        if not self._drag:
            return
        kind, x, y = self._drag
        if kind == "orbit":
            self.cam.orbit(-(e.x - x) * 0.01, (e.y - y) * 0.01)
        else:
            self.cam.pan(e.x - x, e.y - y, max(self.canvas.winfo_height(), 1))
        self._drag = (kind, e.x, e.y)
        self.redraw(fast=True)

    def _zoom(self, factor):
        self.cam.zoom(factor)
        self.redraw(fast=True)

    def save_png(self, path=None):
        """Save the picture on screen."""
        if self.last_image is None:
            return False
        path = path or filedialog.asksaveasfilename(defaultextension=".png")
        if not path:
            return False
        self.last_image.save(path)
        return True
