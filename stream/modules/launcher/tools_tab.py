"""Tools tab: components and tools on the left, details, arguments and the log on the right.

Everything resizes with the window; the dividers can be dragged. Tools run as separate processes (python <script> <arguments>);
their output is shown in the log pane. The Game and the Game folder come from the window's GameContext.
"""
import ast
import importlib.util
import os
import pathlib
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import ttk

ROOT = pathlib.Path(__file__).resolve().parents[3]
MODULES = ROOT / "stream" / "modules"
for _p in (str(ROOT), str(pathlib.Path(__file__).resolve().parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from common.ui.tabs import Tab                # noqa: E402
from common.ui.tk_ui import WrapBar, WrapLabel, paned, set_min_size   # noqa: E402
import tool_registry as registry                               # noqa: E402


def first_paragraph(script):
    """Docstring of a script without importing it (first paragraph)."""
    try:
        doc = ast.get_docstring(ast.parse(pathlib.Path(script).read_text(encoding="utf-8", errors="replace"))) or ""
    except (OSError, SyntaxError):
        return ""
    return " ".join(doc.strip().split("\n\n")[0].split())


def split_args(line):
    """Arguments line to a list. Double quotes group (paths with spaces); backslashes stay as they are (Windows paths)."""
    out, cur, quoted, have = [], [], False, False
    for ch in line:
        if ch == '"':
            quoted, have = not quoted, True
        elif ch.isspace() and not quoted:
            if have or cur:
                out.append("".join(cur))
                cur, have = [], False
        else:
            cur.append(ch)
    if have or cur:
        out.append("".join(cur))
    return out


def load_placeholder(rel):
    spec = importlib.util.spec_from_file_location("placeholder_" + rel.split("/")[0], str(MODULES / rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.COMPONENT


class ToolsTab(Tab):
    title = "Tools"

    def __init__(self, host):
        super().__init__(host)
        self.items = {}            # tree id -> ("component"|"tool"|"placeholder", payload)
        self.proc = None
        self.q = queue.Queue()

    def build(self, parent):
        root = ttk.Frame(parent)
        self.root = root
        left = ttk.Frame(root)
        self.tree = ttk.Treeview(left, show="tree", selectmode="browse")
        sb = ttk.Scrollbar(left, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.tree.bind("<<TreeviewSelect>>", self._selected)

        right = paned(root, "vertical")
        info = ttk.Frame(right, padding=4)
        info.columnconfigure(0, weight=1)
        self.title_lbl = ttk.Label(info, text="", font=("TkDefaultFont", 11, "bold"))
        self.title_lbl.grid(row=0, column=0, sticky="w")
        self.desc = WrapLabel(info, text="Pick a tool on the left.")
        self.desc.grid(row=1, column=0, sticky="ew", pady=2)
        self.args_var = tk.StringVar()
        self.args_row = ttk.Frame(info)
        self.args_row.columnconfigure(1, weight=1)
        ttk.Label(self.args_row, text="Arguments").grid(row=0, column=0, sticky="w")
        self.args_entry = ttk.Entry(self.args_row, textvariable=self.args_var)
        self.args_entry.grid(row=0, column=1, sticky="ew", padx=4)
        self.args_entry.bind("<Return>", lambda e: self.run())
        self.args_row.grid(row=2, column=0, sticky="ew")
        self.bar = WrapBar(info)
        self.bar.grid(row=3, column=0, sticky="ew")
        self.btn_help = self.bar.add(ttk.Button(self.bar, text="Show help", command=self.show_help))
        self.btn_run = self.bar.add(ttk.Button(self.bar, text="Run", command=self.run))
        self.btn_stop = self.bar.add(ttk.Button(self.bar, text="Stop", command=self.stop, state=tk.DISABLED))
        self.bar.add(ttk.Button(self.bar, text="Clear log", command=self.clear_log))
        self.hint = WrapLabel(info, text="Placeholders in the arguments: {folder} {global} {tracks} {game} {region} {stream}")
        self.hint.grid(row=4, column=0, sticky="ew")

        logf = ttk.Frame(right)
        self.log = tk.Text(logf, wrap="word", height=10, state=tk.DISABLED)
        lsb = ttk.Scrollbar(logf, orient=tk.VERTICAL, command=self.log.yview)
        self.log.configure(yscrollcommand=lsb.set)
        lsb.pack(side=tk.RIGHT, fill=tk.Y)
        self.log.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        right.add(info, weight=0)
        right.add(logf, weight=1)

        main = paned(root, "horizontal")
        main.add(left, weight=0)
        main.add(right, weight=1)
        main.pack(fill=tk.BOTH, expand=True)
        left.lift()             # the panes are older than the split window, which would cover them
        right.lift()
        self._fill_tree()
        self.host.later(80, self._pump)
        return root

    def suspend(self):
        """A tool that is running keeps the tab as it is; otherwise there is nothing big to give back."""
        return self.proc is None or self.proc.poll() is not None

    # ----------------------------------------------------------------------------------------- tree
    def _fill_tree(self):
        for key, title, desc, tools in registry.COMPONENTS:
            cid = self.tree.insert("", tk.END, text=title, open=False)
            self.items[cid] = ("component", (title, desc, tools))
            for label, rel, kind, default in tools:
                tid = self.tree.insert(cid, tk.END, text=label)
                self.items[tid] = ("tool", (label, rel, kind, default))
        for key, rel in registry.PLACEHOLDERS:
            comp = load_placeholder(rel)
            pid = self.tree.insert("", tk.END, text=comp.title + " (placeholder)")
            self.items[pid] = ("placeholder", comp)

    def select(self, text):
        """Select the node with this label (used by tests)."""
        for iid in self.items:
            if self.tree.item(iid, "text") == text:
                parent = self.tree.parent(iid)
                if parent:
                    self.tree.item(parent, open=True)
                self.tree.selection_set(iid)
                self.tree.see(iid)
                self.root.update_idletasks()
                self._selected()
                return True
        return False

    def _current(self):
        sel = self.tree.selection()
        return self.items.get(sel[0]) if sel else None

    def _selected(self, _e=None):
        cur = self._current()
        self.args_row.grid_remove()
        self.btn_help.state(["disabled"])
        self.btn_run.state(["disabled"])
        if cur is None:
            return
        kind, data = cur
        if kind == "component":
            title, desc, tools = data
            self.title_lbl.configure(text=title)
            self.desc.configure(text=desc + ". Tools: " + ", ".join(t[0] for t in tools) + ".")
        elif kind == "placeholder":
            self.title_lbl.configure(text=data.title + " (placeholder)")
            self.desc.configure(text=data.description)
            self.btn_run.configure(text="Open")
            self.btn_run.state(["!disabled"])
        else:
            label, rel, tkind, default = data
            self.title_lbl.configure(text=label)
            self.desc.configure(text=first_paragraph(MODULES / rel) or rel)
            self.args_var.set(default)
            self.args_row.grid()
            self.btn_run.configure(text="Open" if tkind == "gui" else "Run")
            self.btn_run.state(["!disabled"])
            if tkind == "cli":
                self.btn_help.state(["!disabled"])

    # ----------------------------------------------------------------------------------------- log
    def say(self, text):
        self.log.configure(state=tk.NORMAL)
        self.log.insert(tk.END, text if text.endswith("\n") else text + "\n")
        self.log.see(tk.END)
        self.log.configure(state=tk.DISABLED)

    def clear_log(self):
        self.log.configure(state=tk.NORMAL)
        self.log.delete("1.0", tk.END)
        self.log.configure(state=tk.DISABLED)

    def log_text(self):
        return self.log.get("1.0", tk.END)

    # ----------------------------------------------------------------------------------------- running
    def _fill(self, line):
        gf = self.host.ctx.game_folder()
        vals = {"game": self.host.ctx.game, "folder": "", "global": "", "tracks": "", "region": "", "stream": ""}
        if gf is not None:
            vals["folder"] = gf.root
            vals["global"] = gf.global_dir() or ""
            vals["tracks"] = gf.tracks_dir() or ""
            regs = gf.regions()
            if regs:
                vals["region"], vals["stream"] = regs[0][1], regs[0][2]
        for k, v in vals.items():
            line = line.replace("{%s}" % k, '"%s"' % v if v else "")
        return line

    def _env(self):
        env = dict(os.environ)
        env["STREAM_GAME"] = self.host.ctx.game
        gf = self.host.ctx.game_folder()
        env["STREAM_GAME_FOLDER"] = gf.root if gf else ""
        env["PYTHONIOENCODING"] = "utf-8"
        return env

    def show_help(self):
        cur = self._current()
        if cur and cur[0] == "tool":
            self._start(cur[1], ["--help"], capture=True)

    def run(self):
        cur = self._current()
        if cur is None:
            return
        kind, data = cur
        if kind == "placeholder":
            try:
                gf = self.host.ctx.game_folder()
                vault = None
                if gf is not None:
                    try:
                        vault = gf.vault()
                    except (OSError, ValueError, KeyError) as exc:
                        self.say("vault data not loaded: %s" % exc)
                data.open(gf, vault)
            except NotImplementedError as exc:
                self.say(str(exc))
        elif kind == "tool":
            self._start(data, split_args(self._fill(self.args_var.get())), capture=(data[2] == "cli"))

    def _start(self, tool, args, capture):
        label, rel, kind, _default = tool
        if self.proc is not None and self.proc.poll() is None:
            self.say("A tool is still running. Stop it first.")
            return
        cmd = [sys.executable, "-u", str(MODULES / rel)] + args
        self.say("> %s %s" % (rel, " ".join(args)))
        try:
            if capture:
                self.proc = subprocess.Popen(cmd, cwd=str(ROOT), env=self._env(), stdout=subprocess.PIPE,
                                             stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
                threading.Thread(target=self._reader, args=(self.proc,), daemon=True).start()
                self.btn_stop.state(["!disabled"])
            else:
                self.proc = subprocess.Popen(cmd, cwd=str(ROOT), env=self._env())
                self.say("started (window), pid %d" % self.proc.pid)
        except OSError as exc:
            self.say("could not start: %s" % exc)

    def _reader(self, proc):
        for raw in iter(proc.stdout.readline, b""):
            self.q.put(raw.decode("utf-8", "replace"))
        proc.wait()
        self.q.put(None)

    def _pump(self):
        try:
            while True:
                item = self.q.get_nowait()
                if item is None:
                    code = self.proc.returncode if self.proc else "?"
                    self.say("[finished, exit code %s]" % code)
                    self.btn_stop.state(["disabled"])
                else:
                    self.say(item.rstrip("\r\n"))
        except queue.Empty:
            pass
        self.host.later(80, self._pump)

    def stop(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            self.say("[stopped]")
