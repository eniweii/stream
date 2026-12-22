"""The render engine in its own process, so the window never waits for a frame.

    eng = Engine("auto")                                  # "auto", "gpu" (Vulkan/Metal/DX12 through wgpu) or "cpu" (the numpy renderer)
    eng.set_mesh(mesh, owner)                             # a scene for one 3D view (owner: any int); it stays on the server until dropped
    eng.update_palette(matrices, owner)                   # a pose of a skinned scene (mesh.skin): the server moves the vertices
    eng.update_vertices(positions, normals, owner)        # or move the vertices yourself
    eng.request(cam, w, h, "textured", "smooth", fast=False, scale=1.0, owner=owner)
    frame = eng.poll(owner)                               # that view's newest finished picture (PIL image) or None; call from a timer
    eng.drop(owner); eng.close()

Every 3D view has its own scene and its own mailbox, so views never draw each other's pictures. Up to two requests are in flight; for each
view a newer request replaces one that has not gone out yet, so dragging never queues up work. `scale` draws smaller and the view stretches
the picture (quick, while dragging). Pictures return through two shared memory buffers. If the GPU backend cannot start the server uses the CPU
renderer and says so (eng.info, eng.note); eng.adapters lists the graphics devices that were found.
"""
import multiprocessing as mp
import sys
import time
from collections import OrderedDict
from multiprocessing import shared_memory

import numpy as np

MAX_W, MAX_H = 4096, 2304
FRAME_BYTES = MAX_W * MAX_H * 3
MAX_IN_FLIGHT = 2


def _cam_state(cam):
    return (cam.yaw, cam.pitch, cam.dist, tuple(float(x) for x in cam.target), cam.fov)


def _make_cam(state):
    from . import software
    c = software.Camera()
    c.yaw, c.pitch, c.dist, c.target, c.fov = state[0], state[1], state[2], np.array(state[3], np.float64), state[4]
    return c


# ================================================================================================ server (the other process)
class _CpuBackend(object):
    name = "CPU (numpy)"
    software = True

    def __init__(self):
        self.scenes = {}
        self.textures = {}

    def set_scene(self, owner, sc, new_textures, budget=768 * 1024 * 1024):
        from . import software
        self.textures.update(new_textures)
        evicted = []
        total = sum(a.nbytes for a in self.textures.values() if a is not None)
        keep = set(t for o in self.scenes.values() for t in o["tids"] if t is not None) | set(t for t in sc["tids"] if t is not None)
        for k in list(self.textures):
            if total <= budget:
                break
            if k not in keep:
                a = self.textures.pop(k)
                total -= a.nbytes if a is not None else 0
                evicted.append(k)
        tex = [self.textures.get(t) if t is not None else None for t in sc["tids"]]
        mesh = software.Mesh(sc["pos"], sc["tris"], sc["colors"], sc["nrm"], sc["uv"], sc["tri_mat"], tex)
        self.scenes[owner] = dict(mesh=mesh, tids=sc["tids"], skin=sc.get("skin"))
        return evicted

    def drop(self, owner):
        self.scenes.pop(owner, None)

    def update_vertices(self, owner, pos, nrm):
        sc = self.scenes.get(owner)
        if sc is not None:
            m = sc["mesh"]
            m.positions[:] = pos
            if nrm is not None and m.normals is not None:
                m.normals[:] = nrm
            m._vn = None

    def update_palette(self, owner, matrices):
        sc = self.scenes.get(owner)
        if sc is None or sc["skin"] is None:
            return
        from ..nis import anim
        sk = sc["skin"]
        pos, nrm = anim.skin_vertices(np.asarray(matrices, np.float64).reshape(-1, 4, 4), sk["base_pos"], sk["base_nrm"], sk["weights"], sk["bones"])
        still = sk["weights"].sum(axis=1) <= 0.001                 # vertices no bone owns stay where they are
        pos[still], nrm[still] = sk["base_pos"][still], sk["base_nrm"][still]
        self.update_vertices(owner, pos, nrm)

    def render(self, owner, cam, w, h, mode, shading, fast):
        from . import software
        sc = self.scenes.get(owner)
        if sc is None:
            return np.full((h, w, 3), (48, 48, 52), np.uint8)
        return np.asarray(software.render(sc["mesh"], cam, w, h, mode, shading=shading, fast=fast))


class _CachedTexture(object):
    """Stand-in for a texture the GPU already has (its bind group is looked up by id)."""


_Cached = _CachedTexture()
_EMPTY_SCENE = dict(tri_count=0)


class _GpuBackend(object):
    software = False

    def __init__(self, device=""):
        from . import gpu
        self.r = gpu.GpuRenderer(device=device)
        self.name = "Vulkan: " + self.r.name
        self.software = self.r.is_software
        self.scenes = {}
        self.worlds = {}                # owner -> world_session.Session

    def world(self, owner, what, args):
        """A streamed world for a view: what = 'open' (region, stream), 'focus' (x, y, z), 'options' (dict) or 'overlay' (layer name, line vertices)."""
        from . import world_gpu, world_session
        if what == "open":
            self.drop(owner)
            self.worlds[owner] = world_session.Session(world_gpu.WorldGpu(self.r), *args)
        elif owner in self.worlds:
            if what == "focus":
                self.worlds[owner].set_focus(*args)
            elif what == "unpick":
                self.worlds[owner].unpick()
            elif what == "pick":
                self.worlds[owner].pick(_make_cam(args[0]), *args[1:])
            elif what == "overlay":
                self.worlds[owner].gpu.overlay.set(*args)
                self.worlds[owner].revision += 1
            elif what == "markers":
                sprites = self.worlds[owner].gpu.sprites
                sprites.extra_sets[args[1]] = list(args[0])
                sprites.extra = [p for placed in sprites.extra_sets.values() for p in placed]
                self.worlds[owner].revision += 1
            else:
                self.worlds[owner].gpu.set_options(args[0])
                self.worlds[owner].revision += 1

    def set_scene(self, owner, sc, new_textures):
        before = set(self.r.tex_cache)
        arrs = []
        for t in sc["tids"]:
            if t is None:
                arrs.append(None)
            elif t in new_textures and new_textures[t] is not None:
                arrs.append(new_textures[t])
            elif t in self.r.tex_cache:
                arrs.append(_Cached)
            else:
                arrs.append(None)
        skin = None
        if sc.get("skin") is not None:
            skin = (sc["skin"]["weights"], sc["skin"]["bones"])
        self.scenes[owner] = self.r.set_scene(sc["pos"], sc["nrm"], sc["uv"], sc["tris"], sc["tri_mat"], arrs, tex_ids=sc["tids"], skin=skin)
        return [t for t in before if t not in self.r.tex_cache]

    def drop(self, owner):
        self.scenes.pop(owner, None)
        session = self.worlds.pop(owner, None)
        if session is not None:
            session.close()

    def update_vertices(self, owner, pos, nrm):
        if owner in self.scenes:
            self.r.update_vertices(pos, nrm, self.scenes[owner])

    def update_palette(self, owner, matrices):
        if owner in self.scenes:
            self.r.update_palette(matrices, self.scenes[owner])

    def render(self, owner, cam, w, h, mode, shading, fast):
        session = self.worlds.get(owner)
        if session is not None:
            session.gpu.options["untextured"] = mode == "flat"
            session.gpu.set_view_mode(mode)
            return session.gpu.render(cam, w, h)
        return self.r.render(cam, w, h, mode, shading, scene=self.scenes.get(owner, _EMPTY_SCENE))        # a view without a scene draws the background


def server_main(conn, backend, shm_names, device=""):
    """Entry point of the render process."""
    import traceback
    shms = [shared_memory.SharedMemory(name=n) for n in shm_names]
    be, note, adapters = None, "", []
    try:
        from . import gpu
        adapters = gpu.list_adapters()
        if not adapters:
            note = "no graphics device found"
    except ImportError:
        note = "the GPU renderer needs wgpu: pip install wgpu"
    except Exception as exc:
        note = "graphics devices could not be listed: %s" % exc
    if backend in ("auto", "gpu") and adapters:
        for attempt in (device, ""):                  # the chosen device, then the best one
            try:
                be = _GpuBackend(attempt)
                if attempt != device:
                    note = "graphics device %s not found, using the default" % device
                if backend == "auto" and be.software:
                    be, note = None, "no GPU found (only %s)" % be.name
                break
            except Exception as exc:                  # a driver that refuses, a device that is not there
                if not attempt and note == "":
                    note = "GPU renderer not available: %s" % exc
                be = None
                if not device:
                    break
    if be is None:
        be = _CpuBackend()
    conn.send(("hello", be.name, bool(be.software), note, adapters))
    slot = 0
    worlds = getattr(be, "worlds", {})
    sent = {}                                                      # owner -> the world revision the window knows
    try:
        while True:
            for owner, session in list(worlds.items()):
                try:
                    session.step()
                    key = (session.revision, len(session.failed))
                    if sent.get(owner) != key:
                        sent[owner] = key
                        conn.send(("world", owner, session.state()))
                except Exception:
                    tb = traceback.format_exc()
                    if sent.get(("error", owner)) != tb:            # once, not every frame
                        sent[("error", owner)] = tb
                        conn.send(("error", tb))
            # while a world is open, wake up to take in loaded sections even when the window sends nothing
            if worlds and not conn.poll(0.03):
                continue
            batch = [conn.recv()]
            while conn.poll(0):
                batch.append(conn.recv())
            renders = OrderedDict()                   # per view the newest request, oldest view first
            for m in batch:
                kind = m[0]
                try:
                    if kind == "quit":
                        return
                    if kind == "scene":
                        evicted = be.set_scene(m[1], m[2], m[3])
                        conn.send(("scene_ok", evicted))
                    elif kind == "verts":
                        be.update_vertices(m[1], m[2], m[3])
                    elif kind == "palette":
                        be.update_palette(m[1], m[2])
                    elif kind == "drop":
                        be.drop(m[1])
                        sent.pop(m[1], None)
                    elif kind == "world":
                        _, owner, what, args = m
                        try:
                            if not hasattr(be, "world"):
                                raise RuntimeError("the streamed world needs the GPU renderer (pip install wgpu); " + (note or "Settings: renderer"))
                            be.world(owner, what, args)
                            if what == "open":
                                sent.pop(owner, None)
                        except Exception as exc:
                            conn.send(("world", owner, dict(error="%s: %s" % (type(exc).__name__, exc))))
                            conn.send(("error", traceback.format_exc()))
                    elif kind == "render":
                        old = renders.pop(m[2], None)
                        if old is not None:                 # superseded before it was drawn: answer it empty so the client stops waiting
                            conn.send(("frame", old[1], old[2], 0, 0, 0, 0.0))
                        renders[m[2]] = m
                except Exception:
                    conn.send(("error", traceback.format_exc()))
            for owner, m in renders.items():
                _, rid, _o, cam_state, w, h, mode, shading, fast, scale = m
                try:
                    t0 = time.time()
                    w, h = max(8, min(int(w * scale), MAX_W)), max(8, min(int(h * scale), MAX_H))
                    px = be.render(owner, _make_cam(cam_state), w, h, mode, shading, fast)
                    view = np.ndarray((h, w, 3), np.uint8, buffer=shms[slot].buf)
                    view[:] = px
                    conn.send(("frame", rid, owner, w, h, slot, (time.time() - t0) * 1000.0))
                    slot ^= 1
                except Exception:
                    conn.send(("error", traceback.format_exc()))
                    conn.send(("frame", rid, owner, 0, 0, slot, 0.0))
    except (EOFError, KeyboardInterrupt):
        return
    finally:
        for s in shms:
            s.close()


# ================================================================================================ client (in the window's process)
class Engine(object):
    def __init__(self, backend="auto", device=""):
        self.backend = backend
        self.device = device
        self.adapters = []
        self.info = "starting ..."
        self.software = None
        self.note = ""
        self.errors = []
        self.last_ms = 0.0
        self.started = False
        self.proc = None
        self.conn = None
        self.shms = []
        self.sent = set()
        self.in_flight = {}              # request id -> owner
        self.pending = OrderedDict()     # owner -> the request that has not gone out yet
        self.rid = 0
        self.frames = {}                 # owner -> newest finished picture not yet taken
        self.scene_sent = 0
        self.ready = False
        self.world_states = {}          # owner -> newest state of its streamed world

    # ------------------------------------------------------------------------------------- process
    def start(self):
        if self.started:
            return
        ctx = mp.get_context("spawn")
        self.shms = [shared_memory.SharedMemory(create=True, size=FRAME_BYTES) for _ in range(2)]
        parent, child = ctx.Pipe()
        self.conn = parent
        self.proc = ctx.Process(target=server_main, args=(child, self.backend, [s.name for s in self.shms], self.device), daemon=True)
        self.proc.start()
        child.close()
        self.started = True

    def close(self):
        if not self.started:
            return
        try:
            self.conn.send(("quit",))
        except (OSError, BrokenPipeError):
            pass
        if self.proc is not None:
            self.proc.join(timeout=3)
            if self.proc.is_alive():
                self.proc.terminate()
        for s in self.shms:
            try:
                s.close()
                s.unlink()
            except (FileNotFoundError, OSError):
                pass
        self.started = False

    def _send(self, msg):
        try:
            self.conn.send(msg)
            return True
        except (OSError, BrokenPipeError):
            self.started = False
            return False

    # ------------------------------------------------------------------------------------- scenes
    def set_mesh(self, mesh, owner=0):
        """Send a scene for a view. mesh: common.gfx.software.Mesh; mesh.skin (optional) = dict(base_pos, base_nrm, weights, bones)."""
        self.start()
        if mesh is None or not len(mesh.triangles):
            payload = dict(pos=np.zeros((0, 3), np.float32), nrm=np.zeros((0, 3), np.float32), uv=np.zeros((0, 2), np.float32),
                           tris=np.zeros((0, 3), np.uint32), tri_mat=np.zeros(0, np.int64), colors=None, tids=[], skin=None)
            self._send(("scene", owner, payload, {}))
            return
        keys = getattr(mesh, "tex_keys", None)
        tids, new = [], {}
        for i, t in enumerate(mesh.textures):
            tid = keys[i] if keys is not None and i < len(keys) else id(t)
            tids.append(tid if t is not None else None)
            if t is not None and tid not in self.sent:
                new[tid] = np.ascontiguousarray(t)
                self.sent.add(tid)
        n = len(mesh.positions)
        skin = getattr(mesh, "skin", None)
        pos, nrm = (skin["base_pos"], skin["base_nrm"]) if skin else (mesh.positions, mesh.normals)
        payload = dict(pos=np.ascontiguousarray(pos, np.float32),
                       nrm=np.ascontiguousarray(nrm if nrm is not None else np.zeros((n, 3)), np.float32),
                       uv=np.ascontiguousarray(mesh.uvs if mesh.uvs is not None else np.zeros((n, 2)), np.float32),
                       tris=np.ascontiguousarray(mesh.triangles, np.uint32),
                       tri_mat=np.ascontiguousarray(mesh.tri_mat if mesh.tri_mat is not None else np.full(len(mesh.triangles), -1), np.int64),
                       colors=mesh.colors, tids=tids,
                       skin=None if not skin else dict(base_pos=np.ascontiguousarray(skin["base_pos"], np.float32),
                                                       base_nrm=np.ascontiguousarray(skin["base_nrm"], np.float32),
                                                       weights=np.ascontiguousarray(skin["weights"], np.float32),
                                                       bones=np.ascontiguousarray(skin["bones"], np.uint32)))
        if self._send(("scene", owner, payload, new)):
            self.scene_sent += 1

    def update_vertices(self, positions, normals=None, owner=0):
        self.start()
        self._send(("verts", owner, np.ascontiguousarray(positions, np.float32), None if normals is None else np.ascontiguousarray(normals, np.float32)))

    def update_palette(self, matrices, owner=0):
        """A pose for a skinned scene: matrices (k, 4, 4), row vectors (p @ M)."""
        self.start()
        self._send(("palette", owner, np.ascontiguousarray(matrices, np.float32).reshape(-1, 4, 4)))

    def drop(self, owner):
        """A view is gone or frozen: the server forgets its scene."""
        if self.started:
            self._send(("drop", owner))
        self.pending.pop(owner, None)
        self.frames.pop(owner, None)
        self.world_states.pop(owner, None)

    # ------------------------------------------------------------------------------------- streamed world
    def world_open(self, region_path, stream_path, owner=0):
        self.start()
        self.world_states.pop(owner, None)
        self._send(("world", owner, "open", (region_path, stream_path)))

    def world_focus(self, x, y, z, owner=0):
        self._send(("world", owner, "focus", (float(x), float(y), float(z))))

    def world_pick(self, cam, w, h, px, py, owner=0):
        """Which object is at the pixel (px, py) of a w x h picture: the answer is in the world's state, 'picked'."""
        self._send(("world", owner, "pick", (_cam_state(cam), int(w), int(h), float(px), float(py))))

    def world_unpick(self, owner=0):
        self._send(("world", owner, "unpick", ()))

    def world_options(self, options, owner=0):
        self._send(("world", owner, "options", (dict(options),)))

    def world_overlay(self, name, data, owner=0):
        """A line layer of the world (common/gfx/world_overlay.LINE vertices, two per line); None removes the layer."""
        self._send(("world", owner, "overlay", (name, data)))

    def world_markers(self, placements, owner=0, name="markers"):
        """Emitter placements [(vlt hash of an effect name, (x, y, z), 3 rotation rows)] drawn besides those of the sections; [] removes them."""
        self._send(("world", owner, "markers", (list(placements), name)))

    # ------------------------------------------------------------------------------------- frames
    def request(self, cam, w, h, mode="textured", shading="smooth", fast=False, scale=1.0, owner=0):
        self.start()
        self.pending.pop(owner, None)
        self.pending[owner] = (_cam_state(cam), int(w), int(h), mode, shading, bool(fast), float(scale))
        self._pump()

    def _pump(self):
        while len(self.in_flight) < MAX_IN_FLIGHT and self.pending:
            owner, args = self.pending.popitem(last=False)
            self.rid += 1
            if not self._send(("render", self.rid, owner) + args):
                return
            self.in_flight[self.rid] = owner

    def busy(self, owner=None):
        """True while a picture for this view (any view when owner is None) is being drawn or waits to be."""
        if owner is None:
            return bool(self.in_flight) or bool(self.pending)
        return owner in self.in_flight.values() or owner in self.pending

    def poll(self, owner=0):
        """This view's newest finished picture as a PIL image, or None when nothing new has arrived. Also takes in every other message."""
        if not self.started:
            return None
        try:
            while self.conn.poll(0):
                m = self.conn.recv()
                if m[0] == "hello":
                    self.info, self.software, self.note, self.ready = m[1], m[2], m[3], True
                    self.adapters = m[4] if len(m) > 4 else []
                elif m[0] == "scene_ok":
                    for t in m[1]:
                        self.sent.discard(t)
                elif m[0] == "world":
                    self.world_states[m[1]] = m[2]
                elif m[0] == "error":
                    self.errors.append(m[1])
                    sys.stderr.write(m[1] + "\n")
                    sys.stderr.flush()
                elif m[0] == "frame":
                    _, rid, who, w, h, slot, ms = m
                    self.last_ms = ms
                    self.in_flight.pop(rid, None)
                    if w and h:
                        from PIL import Image
                        raw = np.ndarray((h, w, 3), np.uint8, buffer=self.shms[slot].buf)
                        self.frames[who] = Image.fromarray(raw.copy(), "RGB")
        except (EOFError, OSError):
            self.started = False
            return None
        self._pump()
        return self.frames.pop(owner, None)

    def wait_frame(self, timeout=30.0, owner=0):
        """Block until this view's outstanding requests are drawn (tests, saving a picture)."""
        end = time.time() + timeout
        got = None
        while time.time() < end:
            f = self.poll(owner)
            if f is not None:
                got = f
            if not self.busy(owner) and got is not None:
                return got
            time.sleep(0.005)
        return got

    def wait_ready(self, timeout=30.0):
        self.start()
        end = time.time() + timeout
        while time.time() < end and not self.ready:
            self.poll(-1)
            time.sleep(0.01)
        return self.ready
