"""Reference-counted Windows power request; no persistent power-plan changes."""
import ctypes
import sys
import threading

POWER_REQUEST_SYSTEM_REQUIRED = 1


class _SimpleReason(ctypes.Union):
    _fields_ = [("simple_reason", ctypes.c_wchar_p), ("reserved", ctypes.c_void_p)]


class _ReasonContext(ctypes.Structure):
    _anonymous_ = ("reason",)
    _fields_ = [("version", ctypes.c_ulong), ("flags", ctypes.c_ulong), ("reason", _SimpleReason)]


class _WindowsPowerBackend:
    def __init__(self):
        self.handle = None
        self.context = None

    def start(self):
        if sys.platform != "win32":
            return False
        try:
            api = ctypes.WinDLL("Kernel32.dll", use_last_error=True)
            context = _ReasonContext()
            context.version = 0
            context.flags = 0x1
            context.simple_reason = "Lecture Desk 正在录制"
            create = api.PowerCreateRequest
            create.argtypes = [ctypes.POINTER(_ReasonContext)]
            create.restype = ctypes.c_void_p
            handle = create(ctypes.byref(context))
            if not handle or handle == ctypes.c_void_p(-1).value:
                return False
            self.api, self.handle, self.context = api, handle, context
            request = api.PowerSetRequest
            request.argtypes = [ctypes.c_void_p, ctypes.c_int]
            request.restype = ctypes.c_int
            if not request(handle, POWER_REQUEST_SYSTEM_REQUIRED):
                self.stop()
                return False
            return True
        except (AttributeError, OSError, TypeError, ValueError, ctypes.ArgumentError):
            self.stop()
            return False

    def stop(self):
        if self.handle is None:
            return
        handle, self.handle = self.handle, None
        try:
            clear = self.api.PowerClearRequest
            clear.argtypes = [ctypes.c_void_p, ctypes.c_int]
            clear.restype = ctypes.c_int
            clear(handle, POWER_REQUEST_SYSTEM_REQUIRED)
        except (AttributeError, OSError, TypeError, ValueError, ctypes.ArgumentError):
            pass
        finally:
            close = self.api.CloseHandle
            close.argtypes = [ctypes.c_void_p]
            close.restype = ctypes.c_int
            close(handle)
            self.context = None


class PowerManager:
    def __init__(self, backend=None):
        self.backend = backend or _WindowsPowerBackend()
        self.lock = threading.RLock()
        self.references = 0
        self.available = False

    def acquire(self):
        with self.lock:
            if self.references == 0:
                self.available = bool(self.backend.start())
            self.references += 1
            return self.available

    def release(self):
        with self.lock:
            if self.references == 0:
                return
            self.references -= 1
            if self.references == 0:
                self.backend.stop()
                self.available = False

    def close(self):
        with self.lock:
            if self.references:
                self.references = 0
                self.backend.stop()
            self.available = False
