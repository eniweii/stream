"""One streamed world in the render process: follows a position, reads and decodes sections in a thread, uploads them in the server
loop, and lets go of the ones no longer needed."""
import os
import threading
import time
from collections import OrderedDict

import numpy as np

from ..tracks import streaming
from . import world_data, world_effects

KEEP = 12           # sections that stay loaded after they are no longer wanted (driving back and forth costs nothing)


class Session(object):
    def __init__(self, gpu, region_path, stream_path):
        self.gpu = gpu                      # WorldGpu
        self.plan = streaming.StreamPlan(region_path)
        self.stream_path = stream_path
        with open(stream_path, "rb"):
            pass
        self.zone = None
        self.focus = None
        self.wanted = []
        self.old = OrderedDict()            # loaded but not wanted, least recently wanted first
        self.ready = []
        self.failed = {}
        self.busy = None
        self.revision = 0
        self.read_bytes = 0
        self.closed = False
        self.game_root = os.path.dirname(os.path.dirname(os.path.abspath(stream_path)))   # <game>/TRACKS/STREAM....BUN
        self.effect_data = None             # (definitions, GLOBAL textures) once the loader thread has read them
        self.effect_note = "reading effect definitions"
        self.cond = threading.Condition()
        self.thread = threading.Thread(target=self._load, daemon=True)
        self.thread.start()

    def close(self):
        with self.cond:
            self.closed = True
            self.cond.notify_all()
        self.thread.join(timeout=10)
        for n in list(self.gpu.sections):
            self.gpu.remove(n)

    def set_focus(self, x, y, z):
        self.focus = (x, y, z)
        zone = self.plan.zone_at(x, y, z, self.zone)
        if zone == self.zone:
            return False
        with self.cond:
            self.zone = zone
            self.wanted = self.plan.wanted(zone, (x, y))
            self.failed = {}
            for n in self.wanted:
                self.old.pop(n, None)
            for n in self.gpu.sections:
                if n not in self.wanted:
                    self.old.setdefault(n, True)
            self.cond.notify_all()
        self.revision += 1
        return True

    def _next(self):
        have = set(self.gpu.sections) | set(s.number for s in self.ready) | set(self.failed)
        return next((n for n in self.wanted if n not in have), None)

    def _load_effects(self):
        notes, db, textures = [], None, {}
        try:
            from ..vlt import reader
            db = reader.load_game(self.game_root, "CARBON")
        except Exception as exc:
            notes.append("no emitter / flare definitions (%s)" % str(exc)[:80])
        try:
            textures = world_effects.global_textures(self.game_root)
            if not textures:
                notes.append("no GLOBAL/GLOBALB textures: effects use soft dots")
        except Exception as exc:
            notes.append("GLOBALB: %s" % str(exc)[:80])
        with self.cond:
            self.effect_data = (world_effects.Definitions(db), textures)
            self.effect_note = "; ".join(notes)

    def _load(self):
        self._load_effects()
        with open(self.stream_path, "rb") as f:
            while True:
                with self.cond:
                    while not self.closed and (len(self.ready) >= 2 or self._next() is None):
                        self.cond.wait(0.2)
                    if self.closed:
                        return
                    n = self.busy = self._next()
                    solids, textures = set(self.gpu.meshes), set(self.gpu.textures)
                try:
                    data = streaming.read_section(f, self.plan.table[n])
                    section = world_data.decode(n, data, solids, textures)
                    self.read_bytes += len(data)
                    with self.cond:
                        self.ready.append(section)
                except Exception as exc:                # one bad section must not stop the rest
                    with self.cond:
                        self.failed[n] = "%s: %s" % (type(exc).__name__, exc)
                self.busy = None

    def step(self):
        """Upload one decoded section and drop old ones. True when the picture has changed."""
        with self.cond:
            section = self.ready.pop(0) if self.ready else None
            self.cond.notify_all()
        changed = False
        with self.cond:
            if self.effect_data is not None:
                self.gpu.sprites.defs, self.gpu.sprites.globals = self.effect_data
                self.effect_data = None
                changed = True
        if section is not None:
            with self.cond:
                self.gpu.add(section)
            if section.number not in self.wanted:
                self.old[section.number] = True
            changed = True
        # not while a section is being decoded: it may count on a model or texture that only an old section holds
        while len(self.old) > KEEP and self.busy is None and not self.ready:
            n, _ = self.old.popitem(last=False)
            with self.cond:
                self.gpu.remove(n)
            changed = True
        for s in self.gpu.sections.values():      # draw lists are recorded here, so that the counts are known before a picture
            if s.bundles is None:
                self.gpu._record(s)
                changed = True
            if s.moving_version != self.gpu.anim_version:
                self.gpu._bind_anim(s)
                changed = True
        if changed:
            self.revision += 1
        return changed

    def pending(self):
        return [n for n in self.wanted if n not in self.gpu.sections and n not in self.failed]

    def ground(self, radius=80.0):
        """A height near the followed position: the median of the instances placed around it (None before they are loaded)."""
        if self.focus is None:
            return None
        x, y = self.focus[0], self.focus[1]
        heights = []
        for s in self.gpu.sections.values():
            t = s.data.transforms
            if len(t):
                near = (np.abs(t[:, 3] - x) < radius) & (np.abs(t[:, 7] - y) < radius)
                heights.append(t[near, 11])
        h = np.concatenate(heights) if heights else np.zeros(0)
        return float(np.median(h)) if len(h) else None

    def state(self):
        g = self.gpu
        loaded = list(g.sections.values())
        return dict(zone=self.zone, wanted=list(self.wanted), loaded=sorted(g.sections), pending=self.pending(),
                    failed=dict(self.failed), revision=self.revision, gpu_bytes=g.nbytes(), read_bytes=self.read_bytes,
                    instances=sum(s.drawn for s in loaded), triangles=sum(s.triangles for s in loaded),
                    draws=sum(s.draws for s in loaded), solids=len(g.meshes), textures=len(g.textures),
                    ground=self.ground(), notes=(g.shader_notes + [n for s in loaded for n in s.data.notes])[:20], effects=sorted(g.effects),
                    sprites=dict(g.sprites.counts), emitters=sum(len(s.data.triggers) for s in loaded),
                    lights=sum(len(s.data.lights) for s in loaded), effect_note=self.effect_note, animated=g.sprites.animated(), moving=g.moving_count(), live=g.live_count(), error="")
