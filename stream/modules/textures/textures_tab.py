"""Textures tab: the texture packs of a game file - pick a file (cars' TEXTURES.BIN, GLOBAL, FRONTEND, NIS ...), see every texture
with its size and format, look at it, save it as PNG. Read-only.

The file is read in a thread (packed files are unpacked first); a frozen tab drops the packs and the picture and loads the file
again when it comes back.
"""
import os
import pathlib as _pl
import queue
import sys as _sys
import threading
import tkinter as tk
from tkinter import filedialog, ttk

_root = str(_pl.Path(__file__).resolve().parents[3])
if _root not in _sys.path:
    _sys.path.insert(0, _root)

from common.pack import unpack as pk  # noqa: E402
from common.tpk import reader  # noqa: E402
from common.ui.tabs import Tab  # noqa: E402
from common.ui.tk_ui import WrapLabel, paned  # noqa: E402

CANDIDATE_DIRS = ("GLOBAL", "FRONTEND", "NIS", "CARS", "TRACKS", "LANGUAGES")
CHECKER = ((200, 200, 200), (150, 150, 150))


def candidates(gf, limit=3000):
    """Relative paths of files that may hold texture packs: every TEXTURES.BIN, and the .BUN/.BIN/.LZC files of the main folders."""
    out = []
    if gf is None:
        return out
    for top in CANDIDATE_DIRS:
        base = gf.path(top)
        if not base:
            continue
        for dirpath, dirs, files in os.walk(base):
            for f in files:
                low = f.lower()
                if low == "textures.bin" or (dirpath == base and low.endswith((".bun", ".bin", ".lzc"))):
                    out.append(os.path.relpath(os.path.join(dirpath, f), gf.root).replace("\\", "/"))
        if len(out) > limit:
            break
    return sorted(out, key=str.lower)[:limit]


def load_packs(path):
    """(packs, notes): the packs of a file, unpacking it first when it is packed."""
    with open(path, "rb") as f:
        data = f.read()
    notes = []
    name = pk.packer(data[:24])
    if name:
        try:
            data = pk.unpack(data)
            notes.append("unpacked (%s)" % name)
        except (ValueError, IndexError) as exc:
            return [], ["%s: could not unpack: %s" % (name, exc)]
    return reader.find(data), notes


def checker(w, h, cell=8):
    from PIL import Image
    img = Image.new("RGB", (w, h), CHECKER[0])
    px = img.load()
    for y in range(h):
        for x in range(w):
            px[x, y] = CHECKER[((x // cell) + (y // cell)) & 1]
    return img


class TexturesTab(Tab):
    title = "Textures"

    def __init__(self, host):
        super().__init__(host)
        self.packs = []
        self.rows = {}              # tree iid -> Texture
        self.path = ""
        self.photo = None
        self._q = queue.Queue()
        self._token = None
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
        self.info = WrapLabel(f, text="Pick a file with texture packs.")
        self.info.pack(fill=tk.X)

        main = paned(f, "horizontal")
        main.pack(fill=tk.BOTH, expand=True, pady=4)
        left = ttk.Frame(main)
        self.filter_var = tk.StringVar()
        self.filter_var.trace_add("write", lambda *a: self._fill())
        ttk.Entry(left, textvariable=self.filter_var).pack(fill=tk.X, pady=(0, 2))
        tf = ttk.Frame(left)
        tf.pack(fill=tk.BOTH, expand=True)
        cols = ("size", "format", "mips", "alpha")
        self.tree = ttk.Treeview(tf, columns=cols, show="tree headings", selectmode="browse")
        self.tree.heading("#0", text="Texture")
        self.tree.column("#0", width=230, stretch=True)
        for c, w in (("size", 80), ("format", 60), ("mips", 40), ("alpha", 90)):
            self.tree.heading(c, text=c.capitalize())
            self.tree.column(c, width=w, stretch=False, anchor="w")
        sb = ttk.Scrollbar(tf, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.tree.bind("<<TreeviewSelect>>", self._selected)

        right = ttk.Frame(main)
        self.detail = WrapLabel(right, text="")
        self.detail.pack(fill=tk.X)
        bar = ttk.Frame(right)
        bar.pack(fill=tk.X, pady=2)
        ttk.Button(bar, text="Save PNG...", command=self.save_png).pack(side=tk.LEFT)
        self.canvas = tk.Canvas(right, background="#808080", highlightthickness=0)
        self.canvas.pack(fill=tk.BOTH, expand=True)
        self.canvas.bind("<Configure>", lambda e: self._draw())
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
        self.combo.configure(values=candidates(self.host.ctx.game_folder()))

    def _browse(self):
        gf = self.host.ctx.game_folder()
        path = filedialog.askopenfilename(title="File with texture packs", initialdir=gf.root if gf else None)
        if path:
            self.file_var.set(path)
            self.load_file(path)

    def open_path(self, path, **options):
        self.file_var.set(path)
        self.load_file(path)

    def load_file(self, path, sync=False):
        self.path = path
        self._clear()
        self.info.configure(text="Reading %s ..." % os.path.basename(path))
        token = self._token = object()
        if sync:
            self._finish(token, *self._read(path))
            return
        threading.Thread(target=lambda: self._q.put((token,) + self._read(path)), daemon=True).start()

    @staticmethod
    def _read(path):
        try:
            return load_packs(path)
        except OSError as exc:
            return [], [str(exc)]

    def _poll(self):
        try:
            while True:
                token, packs, notes = self._q.get_nowait()
                self._finish(token, packs, notes)
        except queue.Empty:
            pass
        except tk.TclError:
            return
        self.host.later(100, self._poll)

    def _finish(self, token, packs, notes):
        if token is not self._token:
            return
        self.packs = packs
        n = sum(len(p.textures()) for p in packs)
        txt = "%s: %d pack(s), %d textures" % (os.path.basename(self.path), len(packs), n)
        if notes:
            txt += " - " + "; ".join(notes)
        problems = [pr for p in packs for pr in p.problems]
        if problems:
            txt += ". Not read: " + "; ".join(sorted(set(problems)))
        self.info.configure(text=txt)
        self._fill()
        if self._want:
            for iid, t in self.rows.items():
                if t.key == self._want:
                    self.tree.selection_set(iid)
                    self.tree.see(iid)
            self._want = None

    # ----------------------------------------------------------------------------------------- list
    def _clear(self):
        self.packs, self.rows, self.photo = [], {}, None
        if getattr(self, "tree", None) is not None:
            self.tree.delete(*self.tree.get_children())
            self.canvas.delete("all")
            self.detail.configure(text="")

    def _fill(self):
        self.tree.delete(*self.tree.get_children())
        self.rows = {}
        q = self.filter_var.get().strip().lower()
        for pi, p in enumerate(self.packs):
            tex = [t for t in p.textures() if not q or q in t.name.lower()]
            if not tex:
                continue
            parent = self.tree.insert("", tk.END, iid="p%d" % pi, text="%s (%d)" % (p.name or "pack", len(tex)), open=True)
            for i, t in enumerate(tex):
                iid = "p%dt%d" % (pi, i)
                self.rows[iid] = t
                self.tree.insert(parent, tk.END, iid=iid, text=t.name or "0x%08X" % t.key,
                                 values=("%dx%d" % (t.w, t.h), t.format_name, max(1, t.mips), reader.USAGE.get(t.usage, t.usage)))

    def _selected(self, _e=None):
        sel = self.tree.selection()
        t = self.rows.get(sel[0]) if sel else None
        if t is None:
            return
        sc = t.scrolling()
        lines = ["%s   key 0x%08X   %dx%d %s   %d mip level(s)   alpha %s" % (t.name, t.key, t.w, t.h, t.format_name, max(1, t.mips), reader.USAGE.get(t.usage, t.usage))]
        if sc:
            lines.append("scrolls: %s, S %.3f T %.3f" % (sc["kind"], sc["s"], sc["t"]))
        if t.problem:
            lines.append("not shown: %s" % t.problem)
        self.detail.configure(text="   ".join(lines))
        self._draw()
        self.host.set_status(t.name)

    def _current(self):
        sel = self.tree.selection()
        return self.rows.get(sel[0]) if sel else None

    # ----------------------------------------------------------------------------------------- picture
    def _draw(self):
        self.canvas.delete("all")
        self.photo = None
        t = self._current()
        img = reader.decode(t) if t is not None else None
        if img is None:
            return
        from PIL import Image, ImageTk
        w, h, rgba = img
        cw, ch = max(self.canvas.winfo_width(), 16), max(self.canvas.winfo_height(), 16)
        scale = min(cw / w, ch / h)
        scale = min(scale, 8.0) if scale >= 1 else scale
        if scale >= 1:
            scale = max(1.0, float(int(scale)))             # whole steps up: sharp pixels
        nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
        pic = Image.frombytes("RGBA", (w, h), rgba).resize((nw, nh), Image.NEAREST if scale >= 1 else Image.LANCZOS)
        bg = checker(nw, nh).convert("RGBA")
        bg.alpha_composite(pic)
        self.photo = ImageTk.PhotoImage(bg.convert("RGB"))
        self.canvas.create_image(cw // 2, ch // 2, image=self.photo)

    def save_png(self, path=None):
        t = self._current()
        img = reader.decode(t) if t is not None else None
        if img is None:
            return False
        from PIL import Image
        path = path or filedialog.asksaveasfilename(defaultextension=".png", initialfile=(t.name or "texture") + ".png")
        if not path:
            return False
        Image.frombytes("RGBA", img[:2], img[2]).save(path)
        return True

    # ----------------------------------------------------------------------------------------- freezing
    def status_text(self):
        t = self._current() if getattr(self, "tree", None) is not None else None
        return t.name if t is not None else ""

    def suspend(self):
        t = self._current()
        self._want = t.key if t is not None else None
        self._token = None
        self._clear()
        return True

    def resume(self):
        if self.path:
            self.load_file(self.path)

    def game_changed(self):
        self._refresh_candidates()
