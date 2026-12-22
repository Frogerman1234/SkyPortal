"""Keeps Xenia attached to the portal.

Xenia Canary asks Windows about every device on the PC, and drops its portal when
ANY of them goes away: a sleeping controller, a headset, a USB stick, a monitor's
audio output. It looks for the portal again only when some device arrives. So:

  1. When a device disappears, tell Xenia "a device arrived" straight after, the
     same message Windows sends. If the portal was dropped, Xenia reopens it; if
     it was not, Xenia does nothing (it returns early while it holds a portal).
  2. If Xenia goes quiet anyway, send that message again, and as a last resort
     unplug and replug the virtual portal.

Everything is recorded, with the name of the device that vanished.
"""
from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time
from pathlib import PureWindowsPath

log = logging.getLogger(__name__)

STREAK = 200  # polls that count as "a game is really using the portal"
QUIET_S = 0.6  # longest normal pause seen in real sessions is 0.28 s
REPLUG_S = 2.5  # when Xenia could not be told
REPLUG_TOLD_S = 8.0  # when it was: then it is probably just loading
DETACHED_S = 1.0
_ARRIVAL, _REMOVED = 0x8000, 0x8004


class Watchdog:
    """Pure logic: feed it counters and a clock, act on what it returns."""

    def __init__(self) -> None:
        self._polls: int | None = None
        self._since = 0.0
        self._streak = 0
        self._stage = 0  # 0 fine, 1 nudged, 2 replugged
        self._told = False

    def told(self, ok: bool) -> None:
        self._told = ok

    def step(self, now: float, polls: int, attached: bool, enabled: bool) -> str | None:
        """"nudge", "replug", "resumed 1.2" or None."""
        if not enabled or self._polls is None:
            self._polls, self._since = polls, now
            if not enabled:
                self._streak = self._stage = 0
            return None
        if polls != self._polls:
            quiet = now - self._since
            self._streak += (polls - self._polls) & 0xFFFFFFFF
            self._polls, self._since = polls, now
            if self._stage:
                self._stage = 0
                return f"resumed {quiet:.1f}"
            return None
        if self._streak < STREAK:
            return None
        quiet = now - self._since
        if self._stage == 0 and quiet > QUIET_S:
            self._stage, self._told = 1, False
            return "nudge"
        if self._stage == 1:
            limit = DETACHED_S if not attached else REPLUG_TOLD_S if self._told else REPLUG_S
            if quiet > limit:
                self._stage = 2
                self._streak = 0  # one replug per outage
                return "replug"
        return None


class XeniaGuard(threading.Thread):
    def __init__(self, shm, bridge, note, windows=None) -> None:
        super().__init__(name="xenia-guard", daemon=True)
        self._shm, self._bridge, self._note = shm, bridge, note
        self._win = windows or (_Windows() if sys.platform == "win32" else None)
        self._quit = threading.Event()
        self._gone = threading.Event()  # a device just disappeared
        self._attached = False

    def stop(self) -> None:
        self._quit.set()
        self._gone.set()
        if self.is_alive():
            self.join(3)

    def device_changed(self, arrived: bool, name: str) -> None:
        """Called on the listener thread for each device Windows reports."""
        if "VID_1430&PID_1F17" in name.upper() or "VID_24C6&PID_FA00" in name.upper():
            return  # our own portal coming or going
        self._note(f"Windows device {'added' if arrived else 'removed'}: {name[:160]}")
        if not arrived:
            self._gone.set()

    def run(self) -> None:
        if self._win:
            self._win.listen(self.device_changed)
        dog = Watchdog()
        while not self._quit.is_set():
            if self._gone.wait(0.05) and not self._quit.is_set():
                self._gone.clear()
                if self._bridge.state == "on":
                    # Xenia has to handle the removal first. One device can report
                    # several times, so cover the following moments too.
                    for pause in (0.04, 0.1, 0.25):
                        self._quit.wait(pause)
                        self._tell_xenia()
            try:
                self._watch(dog)
            except Exception:
                log.exception("xenia guard")
                self._quit.wait(1)
        if self._win:
            self._win.stop()

    def _watch(self, dog: Watchdog) -> None:
        s = self._shm.s
        on = self._bridge.state == "on"
        attached = s.client_pid != 0
        if on and attached != self._attached:
            self._note("Virtual portal plugged into Windows" if attached
                       else "Virtual portal was unplugged by Windows or the USB driver")
        self._attached = attached
        action = dog.step(time.perf_counter(), s.status_polls, attached, on and s.mode == 0)
        if action is None:
            return
        if action == "nudge":
            ok = self._tell_xenia()
            dog.told(ok)
            self._note("Xenia stopped reading the portal. " +
                       ("Asked it to look again" if ok else "Could not reach a Xenia window"))
        elif action == "replug":
            if attached and self._win and not self._win.xenia_windows():
                self._note("Xenia was closed")
                return
            self._note("Xenia still is not reading; replugging the virtual portal")
            self._bridge.replug()
        else:
            self._note(f"Xenia is reading the portal again after {action.split()[1]} s")

    def _tell_xenia(self) -> bool:
        return bool(self._win) and self._win.announce_arrival()


class _Windows:
    """The few Win32 calls needed. Built only on Windows."""

    def __init__(self) -> None:
        from ctypes import wintypes as W
        self.W = W
        LRESULT = ctypes.c_ssize_t
        self.u = u = ctypes.WinDLL("user32", use_last_error=True)
        self.k = k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.WNDPROC = ctypes.WINFUNCTYPE(LRESULT, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
        self.ENUMPROC = ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
        u.DefWindowProcW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
        u.DefWindowProcW.restype = LRESULT
        u.EnumWindows.argtypes = [self.ENUMPROC, W.LPARAM]
        u.IsWindowVisible.argtypes = [W.HWND]
        u.GetWindowThreadProcessId.argtypes = [W.HWND, ctypes.POINTER(W.DWORD)]
        u.SendMessageTimeoutW.argtypes = [W.HWND, W.UINT, W.WPARAM, ctypes.c_void_p, W.UINT,
                                          W.UINT, ctypes.POINTER(ctypes.c_size_t)]
        u.SendMessageTimeoutW.restype = LRESULT
        u.CreateWindowExW.argtypes = [W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD] + [ctypes.c_int] * 4 \
            + [W.HWND, W.HMENU, W.HINSTANCE, ctypes.c_void_p]
        u.CreateWindowExW.restype = W.HWND
        u.RegisterDeviceNotificationW.argtypes = [W.HANDLE, ctypes.c_void_p, W.DWORD]
        u.RegisterDeviceNotificationW.restype = ctypes.c_void_p
        u.GetMessageW.argtypes = [ctypes.POINTER(W.MSG), W.HWND, W.UINT, W.UINT]
        u.DispatchMessageW.argtypes = [ctypes.POINTER(W.MSG)]
        u.PostThreadMessageW.argtypes = [W.DWORD, W.UINT, W.WPARAM, W.LPARAM]
        k.GetModuleHandleW.argtypes = [W.LPCWSTR]
        k.GetModuleHandleW.restype = W.HMODULE
        k.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
        k.OpenProcess.restype = W.HANDLE
        k.CloseHandle.argtypes = [W.HANDLE]
        k.QueryFullProcessImageNameW.argtypes = [W.HANDLE, W.DWORD, W.LPWSTR,
                                                 ctypes.POINTER(W.DWORD)]

        class Filter(ctypes.Structure):  # DEV_BROADCAST_DEVICEINTERFACE_W
            _fields_ = [("size", W.DWORD), ("type", W.DWORD), ("reserved", W.DWORD),
                        ("guid", ctypes.c_ubyte * 16), ("name", ctypes.c_wchar * 2)]

        class WndClass(ctypes.Structure):
            _fields_ = [("style", W.UINT), ("proc", self.WNDPROC), ("cls", ctypes.c_int),
                        ("wnd", ctypes.c_int), ("inst", W.HINSTANCE), ("icon", W.HANDLE),
                        ("cursor", W.HANDLE), ("brush", W.HANDLE), ("menu", W.LPCWSTR),
                        ("name", W.LPCWSTR)]
        self.Filter, self.WndClass = Filter, WndClass
        self._tid = 0

    def xenia_windows(self) -> list:
        found, names = [], {}

        def visit(hwnd, _):
            if self.u.IsWindowVisible(hwnd):
                pid = self.W.DWORD()
                self.u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value not in names:
                    names[pid.value] = self._exe(pid.value)
                if names[pid.value].startswith("xenia"):
                    found.append(hwnd)
            return True
        self.u.EnumWindows(self.ENUMPROC(visit), 0)
        return found

    def _exe(self, pid: int) -> str:
        handle = self.k.OpenProcess(0x1000, False, pid)
        if not handle:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = self.W.DWORD(len(buf))
            ok = self.k.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))
            return PureWindowsPath(buf.value).name.lower() if ok else ""
        finally:
            self.k.CloseHandle(handle)

    def announce_arrival(self) -> bool:
        """WM_DEVICECHANGE / DBT_DEVICEARRIVAL to Xenia's windows only."""
        info = self.Filter(size=ctypes.sizeof(self.Filter), type=5)
        done = False
        for hwnd in self.xenia_windows():
            result = ctypes.c_size_t()
            if self.u.SendMessageTimeoutW(hwnd, 0x0219, _ARRIVAL, ctypes.byref(info), 0x0002, 250,
                                          ctypes.byref(result)):
                done = True
        return done

    def listen(self, callback) -> None:
        threading.Thread(target=self._listen, args=(callback,), name="device-events",
                         daemon=True).start()

    def stop(self) -> None:
        if self._tid:
            self.u.PostThreadMessageW(self._tid, 0x0012, 0, 0)  # WM_QUIT

    def _listen(self, callback) -> None:
        def proc(hwnd, message, wparam, lparam):
            if message == 0x0219 and wparam in (_ARRIVAL, _REMOVED) and lparam:
                try:
                    if ctypes.c_uint32.from_address(lparam + 4).value == 5:
                        callback(wparam == _ARRIVAL, ctypes.wstring_at(lparam + 28))
                except Exception:
                    log.exception("device event")
                return 1
            return self.u.DefWindowProcW(hwnd, message, wparam, lparam)

        W, u = self.W, self.u
        self._proc = self.WNDPROC(proc)  # must outlive the window
        inst = self.k.GetModuleHandleW(None)
        cls = self.WndClass(proc=self._proc, inst=inst, name="SkyPortalDeviceEvents")
        u.RegisterClassW(ctypes.byref(cls))
        hwnd = u.CreateWindowExW(0, "SkyPortalDeviceEvents", None, 0, 0, 0, 0, 0,
                                 W.HWND(-3), None, inst, None)  # message-only window
        want = self.Filter(size=ctypes.sizeof(self.Filter), type=5)
        if not hwnd or not u.RegisterDeviceNotificationW(hwnd, ctypes.byref(want), 4):
            log.warning("cannot watch for device changes (error %d)", ctypes.get_last_error())
            return
        self._tid = self.k.GetCurrentThreadId()
        msg = W.MSG()
        while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u.DispatchMessageW(ctypes.byref(msg))
