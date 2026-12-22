"""Starts the USB/IP bridge process and plugs it into Windows with usbip.exe.
All slow work runs on one background thread, in order."""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .driver_setup import BAD_VERSION, VERSION
from .physical import KNOWN_PORTALS
from .winutil import app_dir

log = logging.getLogger(__name__)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def bridge_command() -> list[str]:
    if getattr(sys, "frozen", False):
        return [str(app_dir() / "SkyPortalBridge.exe")]
    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe":  # needs working stdin and stdout
        python = python.with_name("python.exe")
    return [str(python), "-m", "portal_app.usbip_bridge"]


def find_usbip() -> str | None:
    found = shutil.which("usbip")
    if found:
        return found
    for var in ("ProgramW6432", "ProgramFiles"):
        candidate = Path(os.environ.get(var, "")) / "USBip" / "usbip.exe"
        if os.environ.get(var) and candidate.exists():
            return str(candidate)
    return None


class BridgeManager:
    """state is "off", "starting", "on" or "error"."""

    def __init__(self, on_change, status_ms: float = 4.0) -> None:
        self.status_ms = status_ms
        self.state = "off"
        self.identity = KNOWN_PORTALS[0]
        self._on_change = on_change
        self._pool = ThreadPoolExecutor(1, "usbip")
        self._proc: subprocess.Popen | None = None
        self._port: str | None = None

    def connect(self) -> None:
        self._pool.submit(self._guard, self._start)

    def disconnect(self) -> None:
        self._pool.submit(self._guard, self._stop)

    def avoid(self, ids: tuple) -> None:
        """A physical portal with these IDs appeared. Canary opens only the first
        match per ID pair, so ours must use the other pair it looks for."""
        self._pool.submit(self._guard, self._avoid, ids)

    def reattach(self) -> None:
        """Unplugging a physical portal can make Canary drop its handle, and it
        looks again only when a device arrives, so plug ours in afresh."""
        self._pool.submit(self._guard, self._reattach)

    def replug(self) -> None:
        """Unplug and plug the virtual device, keeping the bridge process."""
        self._pool.submit(self._guard, self._replug)

    def shutdown(self) -> None:
        self.disconnect()
        self._pool.shutdown(wait=True)

    # ---- pool thread -----------------------------------------------------
    def _guard(self, fn, *args) -> None:
        try:
            fn(*args)
        except Exception as e:
            log.exception("usbip")
            self._kill()
            self._set("error", str(e))

    def _set(self, state: str, text: str = "") -> None:
        self.state = state
        self._on_change(state, text)

    def _avoid(self, ids: tuple) -> None:
        if ids == self.identity:
            self.identity = next(p for p in KNOWN_PORTALS if p != ids)
            self._reattach()

    def _reattach(self) -> None:
        if self.state == "on":
            self._stop()
            self._start()

    def _replug(self) -> None:
        exe = find_usbip()
        if self.state != "on" or not exe:
            return
        if self._proc and self._proc.poll() is None:
            self._detach(exe)
            if self._attach(exe) is None:
                return
        self._stop()
        self._start()

    def _detach(self, exe: str) -> None:
        if self._port:
            subprocess.run([exe, "detach", "-p", self._port], capture_output=True,
                           timeout=30, creationflags=_NO_WINDOW)

    def _attach(self, exe: str) -> str | None:
        """None on success, else what usbip said."""
        done = subprocess.run([exe, "attach", "-r", "127.0.0.1", "-b", "1-1"],
                              capture_output=True, text=True, timeout=60, creationflags=_NO_WINDOW)
        output = (done.stdout + done.stderr).strip()
        if done.returncode:
            return output or str(done.returncode)
        match = re.search(r"port\D{0,3}(\d+)", output)
        self._port = match.group(1) if match else None
        return None

    @staticmethod
    def _follow(proc: subprocess.Popen) -> None:
        """Log whatever the bridge says after it is ready."""
        try:
            for line in proc.stdout:
                log.warning("bridge: %s", line.strip())
        except ValueError:
            pass  # closed by _kill

    def _start(self) -> None:
        if self._proc:
            return
        exe = find_usbip()
        if not exe:
            self._set("error", "usbip.exe not found. Install usbip-win2 (see README), then retry.")
            return
        self._set("starting")
        if BAD_VERSION in self._version(exe):
            self._set("error", f"usbip-win2 {BAD_VERSION} can crash Windows, by its author's own "
                      f"warning. Uninstall it and connect again to get {VERSION}.")
            return
        vid, pid = self.identity
        self._proc = subprocess.Popen(
            [*bridge_command(), "--child", "--status-ms", str(self.status_ms),
             "--vid", f"{vid:04X}", "--pid", f"{pid:04X}"],
            cwd=app_dir(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, creationflags=_NO_WINDOW)
        timer = threading.Timer(15, self._proc.kill)
        timer.start()
        line = self._proc.stdout.readline().strip()
        timer.cancel()
        if line != "READY":
            self._kill()
            self._set("error", line or "The USB bridge did not start.")
            return
        threading.Thread(target=self._follow, args=(self._proc,), name="bridge-output",
                         daemon=True).start()
        problem = self._attach(exe)
        if problem is not None:
            self._kill()
            self._set("error", f"usbip attach failed: {problem}")
            return
        self._set("on")

    @staticmethod
    def _version(exe: str) -> str:
        try:
            done = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=10,
                                  creationflags=_NO_WINDOW)
            return done.stdout + done.stderr
        except (OSError, subprocess.TimeoutExpired):
            return ""

    def _stop(self) -> None:
        exe = find_usbip()
        if exe:
            self._detach(exe)
        self._kill()
        self._set("off")

    def _kill(self) -> None:
        proc, self._proc, self._port = self._proc, None, None
        if proc:
            proc.stdin.close()  # the bridge exits when its stdin closes
            try:
                proc.wait(3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
