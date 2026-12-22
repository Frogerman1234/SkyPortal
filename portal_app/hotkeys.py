"""Global hotkeys through RegisterHotKey, on their own message-loop thread.

A registered hotkey is swallowed system-wide. Plain 1-5 would therefore break
typing everywhere, so by default keys are registered only while a Xenia window is
in front; "everywhere" is opt-in.
"""
from __future__ import annotations

import ctypes
import logging
import sys
import threading
from pathlib import PureWindowsPath

log = logging.getLogger(__name__)

_MODS = {"alt": 1, "ctrl": 2, "control": 2, "shift": 4, "win": 8}
_KEYS = {"space": 0x20, "tab": 0x09, "enter": 0x0D, "backspace": 0x08, "delete": 0x2E,
         "insert": 0x2D, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
         "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, "pause": 0x13}
_KEYS.update({f"f{n}": 0x6F + n for n in range(1, 25)})
_KEYS.update({f"num{n}": 0x60 + n for n in range(10)})
MOD_NOREPEAT = 0x4000


def parse_hotkey(text: str) -> tuple[int, int] | None:
    """"Ctrl+Shift+F1" -> (modifiers, virtual key). None if empty.
    Raises ValueError with a readable reason."""
    parts = [p.strip().lower() for p in text.split("+") if p.strip()]
    if not parts:
        return None
    mods = 0
    for p in parts[:-1]:
        if p not in _MODS:
            raise ValueError(f"'{p}' is not a modifier (use Ctrl, Alt, Shift or Win)")
        mods |= _MODS[p]
    key = parts[-1]
    if len(key) == 1 and key.isascii() and key.isalnum():
        return mods, ord(key.upper())
    if key in _KEYS:
        return mods, _KEYS[key]
    raise ValueError(f"unknown key '{key}'")


class HotkeyThread(threading.Thread):
    """Calls on_press(index) for each binding. Windows only; elsewhere a no-op."""

    WM_HOTKEY, WM_TIMER, WM_QUIT, WM_APP = 0x0312, 0x0113, 0x0012, 0x8000

    def __init__(self, on_press, on_error) -> None:
        super().__init__(name="hotkeys", daemon=True)
        self._on_press, self._on_error = on_press, on_error
        self._lock = threading.Lock()
        self._bindings: list = []
        self._everywhere = False
        self._registered: list[int] = []
        self._tid = 0
        self._ready = threading.Event()

    def configure(self, keys: list[str], everywhere: bool) -> None:
        """Raises ValueError for a bad or repeated key; nothing changes then."""
        parsed = [parse_hotkey(k) for k in keys]
        used = [p for p in parsed if p]
        if len(set(used)) != len(used):
            raise ValueError("the same hotkey is used twice")
        with self._lock:
            self._bindings, self._everywhere = parsed, everywhere
        self._post(self.WM_APP)

    def stop(self) -> None:
        self._post(self.WM_QUIT)
        if self.is_alive():
            self.join(2)

    def _post(self, message: int) -> None:
        if sys.platform == "win32" and self.is_alive() and self._ready.wait(2):
            ctypes.windll.user32.PostThreadMessageW(self._tid, message, 0, 0)

    def run(self) -> None:
        if sys.platform != "win32":
            return
        from ctypes import wintypes as W
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32.GetForegroundWindow.restype = W.HWND
        user32.GetWindowThreadProcessId.argtypes = [W.HWND, ctypes.POINTER(W.DWORD)]
        user32.GetMessageW.argtypes = [ctypes.POINTER(W.MSG), W.HWND, W.UINT, W.UINT]
        user32.PeekMessageW.argtypes = [ctypes.POINTER(W.MSG), W.HWND, W.UINT, W.UINT, W.UINT]
        user32.RegisterHotKey.argtypes = [W.HWND, ctypes.c_int, W.UINT, W.UINT]
        user32.UnregisterHotKey.argtypes = [W.HWND, ctypes.c_int]
        user32.SetTimer.argtypes = [W.HWND, ctypes.c_size_t, W.UINT, ctypes.c_void_p]
        user32.SetTimer.restype = ctypes.c_size_t
        kernel32.OpenProcess.restype = W.HANDLE
        kernel32.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
        kernel32.CloseHandle.argtypes = [W.HANDLE]
        kernel32.QueryFullProcessImageNameW.argtypes = [
            W.HANDLE, W.DWORD, W.LPWSTR, ctypes.POINTER(W.DWORD)]

        def xenia_in_front() -> bool:
            pid = W.DWORD()
            user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(pid))
            handle = kernel32.OpenProcess(0x1000, False, pid.value)
            if not handle:
                return False
            try:
                buf = ctypes.create_unicode_buffer(1024)
                size = W.DWORD(len(buf))
                ok = kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))
                return bool(ok) and PureWindowsPath(buf.value).name.lower().startswith("xenia")
            finally:
                kernel32.CloseHandle(handle)

        def unregister() -> None:
            for i in self._registered:
                user32.UnregisterHotKey(None, i)
            self._registered = []

        def refresh(force: bool) -> None:
            with self._lock:
                bindings, everywhere = list(self._bindings), self._everywhere
            want = everywhere or xenia_in_front()
            if want == self._active and not force:
                return
            unregister()
            self._active = want
            if not want:
                return
            for i, binding in enumerate(bindings):
                if not binding:
                    continue
                if user32.RegisterHotKey(None, i + 1, binding[0] | MOD_NOREPEAT, binding[1]):
                    self._registered.append(i + 1)
                else:
                    self._on_error(f"Hotkey #{i + 1} is already taken by another program.")

        self._active = False
        msg = W.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)  # creates the queue
        self._tid = kernel32.GetCurrentThreadId()
        self._ready.set()
        user32.SetTimer(None, 0, 200, None)
        refresh(True)
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == self.WM_HOTKEY:
                self._on_press(int(msg.wParam) - 1)
            elif msg.message == self.WM_APP:
                refresh(True)
            elif msg.message == self.WM_TIMER:
                refresh(False)
        unregister()
