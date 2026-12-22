# PyInstaller spec: two programs sharing one folder and one private Python.
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

ROOT = Path(SPECPATH).parent
usb_datas, usb_bins, usb_hidden = collect_all("libusb_package")

app = Analysis([str(ROOT / "packaging" / "app_entry.py")], pathex=[str(ROOT)],
               binaries=usb_bins,
               datas=usb_datas + [(str(ROOT / "portal_app" / "data" / "catalog.json"), "portal_app/data")],
               hiddenimports=usb_hidden + ["usb.core", "usb.util", "usb.backend.libusb1"],
               excludes=["tkinter", "pytest"])
bridge = Analysis([str(ROOT / "packaging" / "bridge_entry.py")], pathex=[str(ROOT)],
                  excludes=["tkinter", "pytest", "PySide6"])

app_exe = EXE(PYZ(app.pure), app.scripts, exclude_binaries=True, name="SkyPortal",
              console=False, upx=False)
# A console program, because it talks to the app over stdin and stdout.
bridge_exe = EXE(PYZ(bridge.pure), bridge.scripts, exclude_binaries=True, name="SkyPortalBridge",
                 console=True, upx=False)
COLLECT(app_exe, app.binaries, app.datas, bridge_exe, bridge.binaries, bridge.datas,
        name="SkyPortal", upx=False)
