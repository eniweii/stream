"""Files tab: the game folder as a tree (left) and the folder's contents as a table (right). Read-only.

Scans the game folder once (in a thread) into an index of nodes; frozen tabs drop the index and the widgets and scan again when
they come back. Esc goes back, / goes to the find box, double click on a folder goes into it.
"""
import os
import pathlib as _pl
import queue
import sys as _sys
import threading
import time
import tkinter as tk
from tkinter import ttk

_root = str(_pl.Path(__file__).resolve().parents[3])
for _p in (_root, str(_pl.Path(__file__).resolve().parent)):
    if _p not in _sys.path:
        _sys.path.insert(0, _p)

import actions  # noqa: E402
from common.ui.tabs import Tab  # noqa: E402
from common.ui.tk_ui import WrapLabel, paned  # noqa: E402

KINDS = {".exe": "Program", ".dll": "Library", ".bat": "Text", ".txt": "Text", ".ini": "Text", ".log": "Text", ".xml": "XML file",
         ".bun": "BUN file", ".bin": "BIN file", ".lzc": "LZC file", ".big": "BIG file", ".fng": "FNG file", ".ico": "ICO file",
         ".dds": "DDS image", ".png": "PNG image", ".jpg": "JPG image", ".bmp": "BMP image", ".mp3": "MP3 audio", ".wav": "WAV audio",
         ".ogg": "OGG audio", ".mus": "MUS audio", ".asf": "ASF audio", ".bnk": "BNK audio", ".vp6": "VP6 video", ".vp8": "VP8 video"}
MAX_FOUND = 400
HINT = "Find a file ..."


def fmt_size(n):
    if n < 1024:
        return "%d B" % n
    for unit in ("KB", "MB", "GB", "TB"):
        n /= 1024.0
        if n < 1024 or unit == "TB":
            return "%.1f %s" % (n, unit)


def fmt_date(t):
    d = time.localtime(t)
    return "%d/%d/%d" % (d.tm_mon, d.tm_mday, d.tm_year)


def kind_of(name):
    ext = os.path.splitext(name)[1].lower()
    if not ext:
        return "File"
    return KINDS.get(ext, ext[1:].upper() + " file")


class Node(object):
    __slots__ = ("name", "path", "is_dir", "size", "mtime", "children", "parent", "files", "folders", "bytes")

    def __init__(self, name, path, is_dir, size=0, mtime=0, parent=None):
        self.name, self.path, self.is_dir, self.size, self.mtime, self.parent = name, path, is_dir, size, mtime, parent
        self.children = []
        self.files = 0          # files below (recursive)
        self.folders = 0        # folders below (recursive)
        self.bytes = size       # bytes below (recursive)


def scan(root_path, stop=None):
    """Index of a folder: (root Node, {path: Node}). Folders come first in every folder, names sorted without case."""
    root = Node(os.path.basename(root_path.rstrip("\\/")) or root_path, root_path, True)
    index = {root_path: root}
    stack = [root]
    order = []
    while stack:
        node = stack.pop()
        order.append(node)
        if stop is not None and stop.is_set():
            return None, {}
        try:
            entries = list(os.scandir(node.path))
        except OSError:
            continue
        dirs, files = [], []
        for e in entries:
            try:
                st = e.stat()
                is_dir = e.is_dir()
            except OSError:
                continue
            kid = Node(e.name, e.path, is_dir, 0 if is_dir else st.st_size, st.st_mtime, node)
            index[e.path] = kid
            (dirs if is_dir else files).append(kid)
        dirs.sort(key=lambda n: n.name.lower())
        files.sort(key=lambda n: n.name.lower())
        node.children = dirs + files
        stack.extend(dirs)
    for node in reversed(order):            # children before parents
        for kid in node.children:
            if kid.is_dir:
                node.files += kid.files
                node.folders += 1 + kid.folders
            else:
                node.files += 1
            node.bytes += kid.bytes
    return root, index


class FilesTab(Tab):
    title = "Files"

    def __init__(self, host):
        super().__init__(host)
        self.root_node = None
        self.index = {}
        self.shown = None           # Node whose contents the table shows
        self.history = []
        self.sort = ("name", False)
        self._stop = None
        self._q = queue.Queue()
        self._want = None           # path to show again after a rescan

    # ----------------------------------------------------------------------------------------- build
    def build(self, parent):
        f = ttk.Frame(parent)
        main = paned(f, "horizontal")
        main.pack(fill=tk.BOTH, expand=True)

        left = ttk.Frame(main)
        ttk.Label(left, text="Files", font=("TkDefaultFont", 11, "bold")).pack(anchor="w", padx=4, pady=(4, 2))
        self.find_var = tk.StringVar()
        self.find = ttk.Entry(left, textvariable=self.find_var)
        self.find.pack(fill=tk.X, padx=4, pady=2)
        self._ph = True                      # the hint "Find a file ..." is showing
        self.find_var.set(HINT)
        self.find.configure(foreground="gray")
        self.find_var.trace_add("write", lambda *a: self._find_changed())
        self.find.bind("<FocusIn>", self._find_in)
        self.find.bind("<FocusOut>", self._find_out)
        tf = ttk.Frame(left)
        tf.pack(fill=tk.BOTH, expand=True)
        self.tree = ttk.Treeview(tf, columns=("n",), show="tree", selectmode="browse")
        self.tree.column("#0", width=190, stretch=True)
        self.tree.column("n", width=70, anchor="e", stretch=False)
        sb = ttk.Scrollbar(tf, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.foot = ttk.Label(left, text="", relief=tk.SUNKEN, anchor="w")
        self.foot.pack(fill=tk.X, padx=2, pady=2)
        self.tree.bind("<<TreeviewOpen>>", self._tree_open)
        self.tree.bind("<<TreeviewSelect>>", self._tree_select)

        right = ttk.Frame(main)
        head = ttk.Frame(right, padding=(8, 6))
        head.pack(fill=tk.X)
        head.columnconfigure(0, weight=1)
        self.h_name = ttk.Label(head, text="", font=("TkDefaultFont", 14, "bold"))
        self.h_name.grid(row=0, column=0, sticky="w")
        self.h_sub = WrapLabel(head, text="")
        self.h_sub.grid(row=1, column=0, sticky="ew")
        chips = ttk.Frame(head)
        chips.grid(row=0, column=1, rowspan=2, sticky="e")
        self.chip_folders = ttk.Label(chips, text="", relief=tk.GROOVE, padding=(4, 1))
        self.chip_files = ttk.Label(chips, text="", relief=tk.GROOVE, padding=(4, 1))
        self.chip_size = ttk.Label(chips, text="", relief=tk.GROOVE, padding=(4, 1))
        for c in (self.chip_folders, self.chip_files, self.chip_size):
            c.pack(side=tk.LEFT, padx=2)
        tbl = ttk.Frame(right)
        tbl.pack(fill=tk.BOTH, expand=True)
        self.table = ttk.Treeview(tbl, columns=("name", "kind", "size", "changed"), show="headings", selectmode="browse")
        for key, text, w, anchor in (("name", "Name", 260, "w"), ("kind", "Kind", 150, "w"), ("size", "Size", 90, "e"), ("changed", "Changed", 90, "w")):
            self.table.heading(key, text=text, command=lambda k=key: self._sort_by(k))
            self.table.column(key, width=w, anchor=anchor, stretch=(key == "name"))
        tsb = ttk.Scrollbar(tbl, orient=tk.VERTICAL, command=self.table.yview)
        self.table.configure(yscrollcommand=tsb.set)
        tsb.pack(side=tk.RIGHT, fill=tk.Y)
        self.table.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.table.tag_configure("odd", background="#f3f3f3")
        self.table.bind("<Double-1>", self._table_open)
        self.table.bind("<Return>", self._table_open)
        self.table.bind("<<TreeviewSelect>>", lambda e: self._status())
        for w in (self.table, self.tree):
            w.bind("<Button-3>", lambda e, w=w: self._context(e, w))
            w.bind("<Button-2>", lambda e, w=w: self._context(e, w))

        main.add(left, weight=0)
        main.add(right, weight=1)
        self._refresh()
        self.host.later(100, self._poll)
        return f

    # ----------------------------------------------------------------------------------------- scanning
    def _refresh(self):
        gf = self.host.ctx.game_folder()
        self._clear_widgets()
        self.root_node, self.index = None, {}
        if self._stop is not None:
            self._stop.set()
        if gf is None:
            self.h_name.configure(text="No game folder")
            self.h_sub.configure(text="Pick the game folder with the folder button in the top bar.")
            self.foot.configure(text="")
            return
        self.h_name.configure(text=os.path.basename(gf.root.rstrip("\\/")) or gf.root)
        self.h_sub.configure(text="Reading the folder ...")
        stop = self._stop = threading.Event()
        threading.Thread(target=self._scan_thread, args=(gf.root, stop), daemon=True).start()

    def _scan_thread(self, path, stop):
        root, index = scan(path, stop)
        if not stop.is_set():
            self._q.put((stop, root, index))

    def _poll(self):
        try:
            while True:
                stop, root, index = self._q.get_nowait()
                if stop is self._stop and not stop.is_set():
                    self.root_node, self.index = root, index
                    self._fill_tree()
        except queue.Empty:
            pass
        except tk.TclError:
            return
        self.host.later(100, self._poll)

    def scan_now(self):
        """Scan in this thread (tests, and when the caller needs the index at once)."""
        gf = self.host.ctx.game_folder()
        if gf is None:
            return
        if self._stop is not None:
            self._stop.set()
        self._stop = threading.Event()
        self.root_node, self.index = scan(gf.root)
        self._fill_tree()

    def _clear_widgets(self):
        if getattr(self, "tree", None) is None:
            return
        self.tree.delete(*self.tree.get_children())
        self.table.delete(*self.table.get_children())

    # ----------------------------------------------------------------------------------------- left tree
    def _fill_tree(self):
        self._clear_widgets()
        r = self.root_node
        if r is None:
            return
        self._insert_children("", r)
        self.foot.configure(text="%d files in %d folders" % (r.files, r.folders))
        want = self.index.get(self._want) if self._want else None
        self._want = None
        self.show_folder(want if want is not None and want.is_dir else r, record=False)

    def _insert_children(self, parent_iid, node):
        for kid in node.children:
            iid = self.tree.insert(parent_iid, tk.END, iid=kid.path, text=kid.name, values=(kid.files if kid.is_dir else fmt_size(kid.size),))
            if kid.is_dir and kid.children:
                self.tree.insert(iid, tk.END, iid=kid.path + "\x01", text="")      # something to open

    def _tree_open(self, _e=None):
        iid = self.tree.focus()
        kids = self.tree.get_children(iid)
        if len(kids) == 1 and kids[0].endswith("\x01"):
            self.tree.delete(kids[0])
            self._insert_children(iid, self.index[iid])

    def _tree_select(self, _e=None):
        sel = self.tree.selection()
        if not sel:
            return
        node = self.index.get(sel[0])
        if node is None:
            return
        if node.is_dir:
            self.show_folder(node)
        else:
            self.show_folder(node.parent, select=node.path)

    # ----------------------------------------------------------------------------------------- right table
    def show_folder(self, node, select=None, record=True):
        if node is None:
            return
        if record and self.shown is not None and self.shown is not node:
            self.history.append(self.shown.path)
            self.history = self.history[-50:]
        self.shown = node
        gf = self.host.ctx.game_folder()
        rel = os.path.relpath(node.path, self.root_node.path) if self.root_node is not None else ""
        self.h_name.configure(text=node.name)
        self.h_sub.configure(text="%s \u00b7 %s" % (self.host.ctx.label(), "game folder" if rel == "." else rel.replace("\\", "/")))
        folders = sum(1 for k in node.children if k.is_dir)
        files = len(node.children) - folders
        self.chip_folders.configure(text="%d folders" % folders)
        self.chip_files.configure(text="%d files" % files)
        self.chip_size.configure(text=fmt_size(node.bytes))
        self._fill_table(select)

    def _sort_by(self, key):
        col, rev = self.sort
        self.sort = (key, (not rev) if col == key else False)
        if self.shown is not None:
            self._fill_table(self.table.selection()[0] if self.table.selection() else None)

    def _fill_table(self, select=None):
        self.table.delete(*self.table.get_children())
        key, rev = self.sort
        kids = list(self.shown.children)
        keyf = {"name": lambda n: n.name.lower(), "kind": lambda n: (kind_of(n.name) if not n.is_dir else "Folder"),
                "size": lambda n: n.bytes, "changed": lambda n: n.mtime}[key]
        dirs = sorted((k for k in kids if k.is_dir), key=keyf, reverse=rev)
        files = sorted((k for k in kids if not k.is_dir), key=keyf, reverse=rev)
        for i, n in enumerate(dirs + files):
            if n.is_dir:
                row = (n.name, "Folder \u00b7 %d file%s" % (n.files, "" if n.files == 1 else "s"), fmt_size(n.bytes), "")
            else:
                row = (n.name, kind_of(n.name), fmt_size(n.size), fmt_date(n.mtime))
            self.table.insert("", tk.END, iid=n.path, values=row, tags=("odd",) if i % 2 else ())
        if select and self.table.exists(select):
            self.table.selection_set(select)
            self.table.see(select)
        self._status()

    def _table_open(self, _e=None):
        sel = self.table.selection()
        node = self.index.get(sel[0]) if sel else None
        if node is not None and node.is_dir:
            self._select_in_tree(node)

    def _select_in_tree(self, node):
        """Select a folder in the left tree (opening the folders above it) which shows it in the table."""
        if self._query():
            self._ph = False
            self.find_var.set("")
            self._find_out()
        chain = []
        n = node
        while n is not None and n is not self.root_node:
            chain.append(n)
            n = n.parent
        for n in reversed(chain[1:]):
            if self.tree.exists(n.path):
                self.tree.item(n.path, open=True)
                self._tree_open_iid(n.path)
        if self.tree.exists(node.path):
            self.tree.selection_set(node.path)
            self.tree.see(node.path)
        else:
            self.show_folder(node)

    def _tree_open_iid(self, iid):
        kids = self.tree.get_children(iid)
        if len(kids) == 1 and kids[0].endswith("\x01"):
            self.tree.delete(kids[0])
            self._insert_children(iid, self.index[iid])

    def _status(self):
        sel = self.table.selection() if getattr(self, "table", None) is not None else ()
        name = os.path.basename(sel[0]) if sel else (self.shown.name if self.shown is not None else "")
        if self.host.tabs and self.host.current >= 0 and self.host.tabs[self.host.current] is self:
            self.host.set_status(name)

    def status_text(self):
        sel = self.table.selection()
        return os.path.basename(sel[0]) if sel else (self.shown.name if self.shown else "")

    # ----------------------------------------------------------------------------------------- right click
    def _context(self, event, widget):
        iid = widget.identify_row(event.y)
        if not iid or iid.endswith("\x01"):
            return
        widget.selection_set(iid)
        node = self.index.get(iid)
        if node is not None:
            actions.show_menu(self.host, widget, event, node.path)

    # ----------------------------------------------------------------------------------------- find
    def _find_in(self, _e=None):
        if self._ph:
            self._ph = False
            self.find.configure(foreground="")
            self.find_var.set("")

    def _find_out(self, _e=None):
        if not self.find_var.get() and not self._ph:
            self._ph = True
            self.find_var.set(HINT)
            self.find.configure(foreground="gray")

    def _query(self):
        return "" if self._ph else self.find_var.get().strip().lower()

    def _find_changed(self):
        q = self._query()
        if self.root_node is None:
            return
        self.tree.delete(*self.tree.get_children())
        if not q:
            self._insert_children("", self.root_node)
            return
        found = 0
        for node in self.index.values():
            if node is self.root_node or q not in node.name.lower():
                continue
            rel = os.path.relpath(node.parent.path, self.root_node.path)
            self.tree.insert("", tk.END, iid=node.path, text=node.name, values=("" if rel == "." else rel.replace("\\", "/"),))
            found += 1
            if found >= MAX_FOUND:
                break

    def focus_search(self):
        self.find.focus_set()
        self._find_in()
        return True

    def on_escape(self):
        if self._query():
            self.find_var.set("")
            self._find_out()
            return True
        if self.history:
            node = self.index.get(self.history.pop())
            if node is not None:
                self.shown = None            # going back must not push again
                self.show_folder(node, record=False)
                return True
        return False

    # ----------------------------------------------------------------------------------------- freezing
    def suspend(self):
        """Give the index and the rows back; the folder that was shown is shown again on resume."""
        self._want = self.shown.path if self.shown is not None else None
        if self._stop is not None:
            self._stop.set()
        self._clear_widgets()
        self.root_node, self.index, self.shown = None, {}, None
        return True

    def resume(self):
        self._refresh()

    def game_changed(self):
        self._want = None
        self.history = []
        self._refresh()
