"""Run Tk on the main thread of a short-lived process."""
import ctypes
import json
import tkinter as tk


def run_region_picker() -> int:
    user = ctypes.windll.user32
    if hasattr(user, "SetThreadDpiAwarenessContext"):
        user.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    user.GetParent.argtypes = [ctypes.c_void_p]
    user.GetParent.restype = ctypes.c_void_p
    user.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p] + [ctypes.c_int] * 5
    x, y, w, h = (user.GetSystemMetrics(i) for i in range(76, 80))
    root = tk.Tk()
    root.overrideredirect(True)
    root.attributes("-topmost", True, "-alpha", .36)
    root.geometry(f"{w}x{h}+0+0")
    canvas = tk.Canvas(root, bg="black", highlightthickness=0, cursor="crosshair")
    canvas.pack(fill="both", expand=True)
    canvas.create_text(28, 30, anchor="nw", fill="white", text="拖动框选录制区域  ·  Esc 取消", font=("", 20))
    box = canvas.create_rectangle(0, 0, 0, 0, outline="cyan", width=5, fill="white")
    start = [0, 0]

    def begin(event):
        start[0], start[1] = event.x, event.y

    def finish(event):
        a, b = start
        print(json.dumps([x + min(a, event.x), y + min(b, event.y), abs(event.x - a), abs(event.y - b)]), flush=True)
        root.destroy()

    canvas.bind("<Button-1>", begin)
    canvas.bind("<B1-Motion>", lambda e: canvas.coords(box, start[0], start[1], e.x, e.y))
    canvas.bind("<ButtonRelease-1>", finish)
    root.bind("<Escape>", lambda _: root.destroy())
    root.update()
    window = user.GetParent(root.winfo_id()) or root.winfo_id()
    user.SetWindowPos(window, -1, x, y, w, h, 0x40)
    root.focus_force()
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(run_region_picker())
