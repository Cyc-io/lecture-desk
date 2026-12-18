"""Native Windows desktop WebView2 container using pywebview (lazy-imported)."""
from __future__ import annotations

import ctypes
import importlib.util
import logging
from pathlib import Path
import sys
from typing import Callable, Optional


def desktop_window_available() -> bool:
    """Return True if pywebview is installed without importing GUI modules at startup."""
    return importlib.util.find_spec("webview") is not None


def hide_standalone_console() -> None:
    """Hide the auto-created CMD window when double-clicking LectureDesk.exe on Windows."""
    if sys.platform != "win32":
        return
    try:
        kernel32 = ctypes.windll.kernel32
        user32 = ctypes.windll.user32
        hwnd = kernel32.GetConsoleWindow()
        if not hwnd:
            return
        pids = (ctypes.c_uint32 * 4)()
        count = kernel32.GetConsoleProcessList(pids, 4)
        # Only hide when this process owns the sole console (launched via Explorer/shortcut).
        if count == 1:
            user32.ShowWindow(hwnd, 0)
    except Exception:
        pass


def _bind_fullscreen(window):
    """Mirror DOM fullscreen in the native WebView2 host."""
    from System import Action

    form = window.native

    def attach():
        core = form.webview.CoreWebView2
        if core is None or getattr(window, "_fullscreen_handler", None):
            return

        def changed(sender, _args):
            if bool(sender.ContainsFullScreenElement) != form.is_fullscreen:
                form.toggle_fullscreen()

        core.ContainsFullScreenElementChanged += changed
        window._fullscreen_handler = changed

    form.Invoke(Action(attach))


def run_desktop_window(
    url: str,
    *,
    title: str = "拾课",
    icon_path: Optional[Path] = None,
    storage_dir: Optional[Path] = None,
    on_window_created: Optional[Callable[[object], None]] = None,
) -> bool:
    """Open the local console inside a native WebView2 window and block until closed.

    Returns False if pywebview/WebView2 cannot be started so caller may fall back to browser.
    """
    if not desktop_window_available():
        return False
    if sys.platform == "win32":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Cyc.LectureDesk")
    try:
        import webview
    except Exception:
        logging.exception("无法载入拾课桌面窗口组件")
        return False

    webview.settings["ALLOW_DOWNLOADS"] = True
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True

    icon_arg: Optional[str] = None
    if icon_path is not None:
        resolved_icon = Path(icon_path)
        if resolved_icon.is_file():
            icon_arg = str(resolved_icon)

    storage_arg: Optional[str] = None
    if storage_dir is not None:
        resolved_storage = Path(storage_dir)
        resolved_storage.mkdir(parents=True, exist_ok=True)
        storage_arg = str(resolved_storage)

    try:
        window = webview.create_window(
            title,
            url,
            width=1280,
            height=820,
            min_size=(920, 620),
            text_select=True,
        )
        if sys.platform == "win32":
            window.events.loaded += lambda: _bind_fullscreen(window)
        if on_window_created is not None:
            on_window_created(window)
        hide_standalone_console()
        webview.start(
            gui="edgechromium" if sys.platform == "win32" else None,
            private_mode=(storage_arg is None),
            storage_path=storage_arg,
            icon=icon_arg,
        )
        return True
    except Exception:
        logging.exception("拾课桌面窗口启动失败")
        return False
