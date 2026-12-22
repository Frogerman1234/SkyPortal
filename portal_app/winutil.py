"""Small platform helpers. Everything here is a no-op off Windows."""
from __future__ import annotations

import sys
from pathlib import Path

ABOVE_NORMAL, HIGH = 0x8000, 0x80


def app_dir() -> Path:
    """The folder holding the app: next to the .exe when packaged."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def keep_timing(priority: int) -> None:
    """Keep 1 ms timers and a CPU share while a game has the machine busy.

    Windows 11 quietly drops fine timers for programs whose window is covered,
    which is exactly our situation behind a full-screen Xenia, so opt out."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes as W

    class Throttling(ctypes.Structure):
        _fields_ = [("Version", W.ULONG), ("ControlMask", W.ULONG), ("StateMask", W.ULONG)]

    k = ctypes.WinDLL("kernel32")
    k.GetCurrentProcess.restype = W.HANDLE
    k.SetPriorityClass.argtypes = [W.HANDLE, W.DWORD]
    me = k.GetCurrentProcess()
    k.SetPriorityClass(me, priority)
    ctypes.WinDLL("winmm").timeBeginPeriod(1)
    if hasattr(k, "SetProcessInformation"):
        k.SetProcessInformation.argtypes = [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD]
        off = Throttling(1, 0x1 | 0x4, 0)  # no EcoQoS, honour timer resolution
        k.SetProcessInformation(me, 4, ctypes.byref(off), ctypes.sizeof(off))
