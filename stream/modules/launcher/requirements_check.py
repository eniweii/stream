"""What the program needs, checked before the window opens. Only the standard library is used here, so that this runs when the rest
cannot."""
import importlib
import sys

PYTHON = (3, 9)
# (module to import, pip name, needed to start, what it is for)
NEEDS = (("tkinter", None, True, "the window (install Python with Tcl/Tk; Linux: the python3-tk package)"),
         ("numpy", "numpy", True, "reading and drawing"),
         ("PIL.ImageTk", "pillow", True, "pictures in the window"),
         ("wgpu", "wgpu", False, "the GPU renderer and the streamed world"))


def missing(needs=NEEDS, version=None):
    """[(text, pip name or None, needed to start)] of what is not there."""
    out = []
    version = version or sys.version_info[:2]
    if version < PYTHON:
        out.append(("Python %d.%d or newer (this is %d.%d)" % (PYTHON + tuple(version)), None, True))
    for module, pip, needed, why in needs:
        try:
            importlib.import_module(module)
        except Exception as exc:                # not installed, or installed and broken
            out.append(("%s: %s [%s]" % (module.split(".")[0], why, str(exc)[:100]), pip, needed))
    return out


def message(found):
    lines = ["Missing:"] + ["  - %s%s" % (text, "" if needed else " (optional)") for text, _pip, needed in found]
    pips = [pip for _text, pip, _needed in found if pip]
    if pips:
        lines += ["", "Install with:", "  %s -m pip install %s" % (sys.executable or "python", " ".join(pips))]
    return "\n".join(lines)


def _show(text, can_continue):
    """A window with the text (copyable); True to go on. Without tkinter: the system message box, else the console."""
    print(text, file=sys.stderr)
    try:
        import tkinter as tk
        root = tk.Tk()
    except Exception:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, text, "Stream: something is missing", 0x10)
        return can_continue
    answer = [False]
    root.title("Stream: something is missing")
    box = tk.Text(root, width=90, height=text.count("\n") + 3, wrap="word", padx=10, pady=10)
    box.insert("1.0", text)
    box.configure(state="disabled")
    box.pack(fill=tk.BOTH, expand=True)
    bar = tk.Frame(root)
    bar.pack(fill=tk.X, padx=8, pady=8)

    def done(go):
        answer[0] = go
        root.destroy()
    tk.Button(bar, text="Quit", command=lambda: done(False)).pack(side=tk.RIGHT)
    if can_continue:
        tk.Button(bar, text="Start anyway", command=lambda: done(True)).pack(side=tk.RIGHT, padx=6)
    root.mainloop()
    return answer[0]


def check():
    """True when the program may start."""
    found = missing()
    if not found:
        return True
    return _show(message(found), not any(needed for _text, _pip, needed in found))
