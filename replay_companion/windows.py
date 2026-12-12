"""Enumerate visible top-level windows on Windows with DPI-aware screen bounds."""
import ctypes
from ctypes import wintypes
import sys


def list_windows():
    if sys.platform != "win32":
        return []
    user32 = ctypes.windll.user32
    dwmapi = ctypes.windll.dwmapi
    try:
        user32.SetThreadDpiAwarenessContext(-4)
    except Exception:
        pass

    results = []
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        cloaked = ctypes.c_int(0)
        if dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0 and cloaked.value:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title or title in ("Program Manager", "Windows Input Experience"):
            return True
        rect = wintypes.RECT()
        if dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(rect), ctypes.sizeof(rect)) != 0:
            if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return True
        width = rect.right - rect.left
        height = rect.bottom - rect.top
        if width < 120 or height < 120:
            return True
        results.append({
            "hwnd": int(hwnd),
            "title": title[:120],
            "rect": [int(rect.left), int(rect.top), int(width), int(height)],
        })
        return True

    user32.EnumWindows(EnumWindowsProc(callback), 0)
    return results
