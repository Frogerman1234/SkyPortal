"""Downloads and installs the usbip-win2 driver, after the user agrees.

The version is pinned on purpose. The author's notes for 0.9.7.8 warn of memory
corruption and blue screens and send users to the release before it, so "latest"
is not good enough for a kernel driver. The checksum means a changed or damaged
download is never run. To move to another version, change both constants together.
"""
from __future__ import annotations

import hashlib
import platform
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

VERSION = "0.9.7.7"
BAD_VERSION = "0.9.7.8"
URL = ("https://github.com/vadimgrn/usbip-win2/releases/download/"
       f"v.{VERSION}/USBip-{VERSION}-x64.exe")
SHA256 = "51620fa5f9f8be5932bc9d786deee557ce06d5407a99cab490dcfac71f185fea"
RELEASES = "https://github.com/vadimgrn/usbip-win2/releases"
MAX_SIZE = 200 * 1024 * 1024


class SetupError(Exception):
    pass


def supported() -> bool:
    return sys.platform == "win32" and platform.machine().upper() in ("AMD64", "X86_64")


def download(target: Path, url: str = URL, sha256: str = SHA256, progress=lambda pct: None) -> None:
    digest, done = hashlib.sha256(), 0
    try:
        with urllib.request.urlopen(url, timeout=30) as src, open(target, "wb") as dst:
            total = int(src.headers.get("Content-Length") or 0)
            while chunk := src.read(1 << 16):
                done += len(chunk)
                if done > MAX_SIZE:
                    raise SetupError("The download is far larger than expected.")
                digest.update(chunk)
                dst.write(chunk)
                if total:
                    progress(done * 100 // total)
    except OSError as e:
        raise SetupError(f"Download failed: {e}") from e
    if digest.hexdigest() != sha256:
        target.unlink(missing_ok=True)
        raise SetupError("The download does not match its expected checksum, so it was not run. "
                         f"You can install version {VERSION} by hand from {RELEASES}")


def install(progress=lambda pct: None) -> None:
    """Blocking; call from a background thread. Windows asks for admin rights."""
    if not supported():
        raise SetupError(f"Automatic setup needs 64-bit x86 Windows. See {RELEASES}")
    with tempfile.TemporaryDirectory(prefix="skyportal_") as folder:
        exe = Path(folder) / f"USBip-{VERSION}-x64.exe"
        download(exe, progress=progress)
        quoted = str(exe).replace("'", "''")
        done = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "$ErrorActionPreference='Stop'; "
             f"$p = Start-Process -FilePath '{quoted}' -ArgumentList '/SILENT','/NORESTART' "
             "-Verb RunAs -Wait -PassThru; exit $p.ExitCode"],
            capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW)
    if done.returncode:
        raise SetupError("The driver was not installed. If you declined the Windows prompt, press "
                         f"Connect to Xenia to try again. (code {done.returncode})")
