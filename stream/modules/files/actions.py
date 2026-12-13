"""What the right-click menu of the Files tab offers for a file or folder. Each action is (label, function) or None for a separator.

The kind of a file comes from a quick look: plain files are scanned for chunk ids (texture packs 0xB3300000, solids 0x80134000,
NIS scenes 0x80037020); packed files are not unpacked just to open a menu, they get the actions that make sense for packed game
files and the tab that opens them says if there is nothing for it.
"""
import os
import pathlib as _pl
import struct
import subprocess
import sys as _sys
import tkinter as tk
from tkinter import filedialog, ttk

_root = str(_pl.Path(__file__).resolve().parents[3])
if _root not in _sys.path:
    _sys.path.insert(0, _root)

from common.pack import unpack as pk  # noqa: E402

SCAN_LIMIT = 48 * 1024 * 1024
KNOWN = {0xB3300000: "texture pack (TPK)", 0xB3310000: "pack info", 0xB3320000: "pack pixels", 0x80134000: "solid list (models)",
         0x80134010: "solid object", 0x80037020: "NIS scene", 0x00037030: "NIS scene head", 0x00037040: "NIS entities",
         0x80034100: "track streaming section", 0x00E34010: "NIS animation bank", 0x00E34009: "NIS skeletons", 0xB3300001: "pack head",
         0x80036000: "world triggers", 0x8003B801: "collision pack", 0x0003BC00: "emitter library", 0x00135000: "scenery"}
PADDING = (0x00000000, 0x11111111, 0xB3300000)


def chunk_walk(data, start, end, depth=0, out=None, budget=None):
    """[(depth, id, offset, size)] of the chunks between start and end; chunks whose id has the high bit hold chunks."""
    out = [] if out is None else out
    budget = [20000] if budget is None else budget
    off = start
    while off + 8 <= end and budget[0] > 0:
        cid, size = struct.unpack_from("<II", data, off)
        body = off + 8
        if body + size > end:
            break
        out.append((depth, cid, off, size))
        budget[0] -= 1
        if (cid & 0x80000000 or cid == 0xB3300000) and size >= 8 and depth < 6:
            chunk_walk(data, body, body + size, depth + 1, out, budget)
        off = body + size
    return out


def sniff(path):
    """{'dir', 'size', 'packed', 'kinds'} - what a file is, from its name and (when plain and not huge) its chunks."""
    info = dict(dir=os.path.isdir(path), size=0, packed="", kinds=set(), error="")
    if info["dir"]:
        return info
    name = os.path.basename(path).upper()
    try:
        info["size"] = os.path.getsize(path)
        with open(path, "rb") as f:
            head = f.read(24)
            info["packed"] = pk.packer(head)
            if name == "TEXTURES.BIN":
                info["kinds"].add("tpk")
            if name == "GEOMETRY.BIN":
                info["kinds"].add("solids")
            if name.startswith("SCENE_") and name.endswith(".BUN"):
                info["kinds"].add("nis")
            if not info["packed"] and info["size"] <= SCAN_LIMIT:
                f.seek(0)
                data = f.read()
                ids = set(c[1] for c in chunk_walk(data, 0, len(data)))
                if 0xB3300000 in ids:
                    info["kinds"].add("tpk")
                if 0x80134000 in ids:
                    info["kinds"].add("solids")
                if 0x80037020 in ids:
                    info["kinds"].add("nis")
    except OSError as exc:
        info["error"] = str(exc)
    return info


def reveal(path):
    """Show a file in the system's file manager."""
    try:
        if _sys.platform.startswith("win"):
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)] if os.path.isfile(path) else ["explorer", os.path.normpath(path)])
        elif _sys.platform == "darwin":
            subprocess.Popen(["open", "-R", path])
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(path) if os.path.isfile(path) else path])
    except OSError:
        pass


def actions_for(host, path, widget):
    info = sniff(path)
    out = []
    plausible = info["packed"] or os.path.splitext(path)[1].lower() in (".bun", ".bin", ".lzc", ".tpk", ".vyl")
    if info["dir"]:
        out.append(("Copy path", lambda: _copy(widget, path)))
        out.append(("Show in folder", lambda: reveal(path)))
        return out
    if "nis" in info["kinds"]:
        out.append(("Preview NIS scene", lambda: host.open_in("Models", path, nis=True)))
    if "tpk" in info["kinds"] or (info["packed"] and "solids" not in info["kinds"]) or (plausible and not info["kinds"]):
        out.append(("Open texture packs", lambda: host.open_in("Textures", path)))
    if "solids" in info["kinds"] or (info["packed"] and "tpk" not in info["kinds"]) or (plausible and not info["kinds"]):
        out.append(("Open models", lambda: host.open_in("Models", path)))
    if "tpk" in info["kinds"] and "solids" in info["kinds"]:
        pass
    out.append(None)
    out.append(("Show chunks...", lambda: ChunkDialog(widget.winfo_toplevel(), path)))
    if info["packed"]:
        out.append(("Unpack to file...", lambda: unpack_to(widget, path)))
    out.append(None)
    out.append(("Copy path", lambda: _copy(widget, path)))
    out.append(("Show in folder", lambda: reveal(path)))
    return out


def _copy(widget, text):
    widget.clipboard_clear()
    widget.clipboard_append(text)


def unpack_to(widget, path):
    with open(path, "rb") as f:
        data = f.read()
    try:
        raw = pk.unpack(data)
    except (ValueError, IndexError) as exc:
        from tkinter import messagebox
        messagebox.showerror("Unpack", "%s: %s" % (os.path.basename(path), exc), parent=widget)
        return None
    target = filedialog.asksaveasfilename(parent=widget, initialfile=os.path.splitext(os.path.basename(path))[0] + "_unpacked.bin")
    if target:
        with open(target, "wb") as f:
            f.write(raw)
    return target


def show_menu(host, widget, event, path):
    menu = tk.Menu(widget, tearoff=False)
    for item in actions_for(host, path, widget):
        if item is None:
            menu.add_separator()
        else:
            menu.add_command(label=item[0], command=item[1])
    try:
        menu.tk_popup(event.x_root, event.y_root)
    finally:
        menu.grab_release()
    return menu


class ChunkDialog(tk.Toplevel):
    """The chunk tree of a file (unpacked first when packed): id, name when known, offset, size."""
    def __init__(self, parent, path):
        super().__init__(parent)
        self.title("Chunks - " + os.path.basename(path))
        self.minsize(520, 300)
        self.geometry("760x520")
        with open(path, "rb") as f:
            data = f.read()
        note = ""
        name = pk.packer(data[:24])
        if name:
            try:
                data = pk.unpack(data)
                note = "unpacked (%s), " % name
            except (ValueError, IndexError) as exc:
                note = "%s: could not unpack (%s); " % (name, exc)
        self.rows = chunk_walk(data, 0, len(data))
        self.label = ttk.Label(self, text="%s%d chunks, %d bytes" % (note, len(self.rows), len(data)))
        self.label.pack(fill=tk.X, padx=6, pady=4)
        fr = ttk.Frame(self)
        fr.pack(fill=tk.BOTH, expand=True)
        self.tree = ttk.Treeview(fr, columns=("name", "offset", "size"), show="tree headings")
        self.tree.heading("#0", text="Chunk id")
        self.tree.heading("name", text="Known as")
        self.tree.heading("offset", text="Offset")
        self.tree.heading("size", text="Size")
        self.tree.column("#0", width=200)
        self.tree.column("name", width=240)
        self.tree.column("offset", width=90, anchor="e")
        self.tree.column("size", width=90, anchor="e")
        sb = ttk.Scrollbar(fr, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        stack = {}
        for i, (depth, cid, off, size) in enumerate(self.rows):
            parent_iid = stack.get(depth - 1, "")
            iid = self.tree.insert(parent_iid, tk.END, text="0x%08X" % cid, values=(KNOWN.get(cid, ""), off, size), open=depth < 1)
            stack[depth] = iid
