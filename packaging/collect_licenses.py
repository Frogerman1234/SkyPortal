"""Copies the license files of everything the installer bundles into licenses/."""
import shutil
import sys
from importlib import metadata
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "licenses"
PACKAGES = ("PySide6_Essentials", "shiboken6", "pyusb", "libusb-package", "pyinstaller")


def main() -> None:
    for name in PACKAGES:
        try:
            files = metadata.files(name) or []
        except metadata.PackageNotFoundError:
            sys.exit(f"{name} is not installed; run build_exe.bat")
        for f in files:
            if f.name.upper().startswith(("LICENSE", "LICENCE", "COPYING", "NOTICE")):
                source = Path(f.locate())
                if source.is_file():
                    folder = OUT / name
                    folder.mkdir(parents=True, exist_ok=True)
                    shutil.copy(source, folder / f.name)
    python = Path(sys.base_prefix) / "LICENSE.txt"
    if python.is_file():
        shutil.copy(python, OUT / "Python.txt")


if __name__ == "__main__":
    main()
