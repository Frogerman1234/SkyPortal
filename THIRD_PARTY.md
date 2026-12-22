# Third-party software

SkyPortal's own code is under the [MIT license](LICENSE). `run.bat` downloads the software below from its
own sources. An installer made with `build_exe.bat` contains it, unmodified. License texts are in `licenses/`, and the build adds the license files that each
installed package ships with.

| Software | License | Source |
|---|---|---|
| Python | PSF License | https://www.python.org/downloads/source/ |
| Qt 6 and PySide6 / Shiboken6 | LGPL-3.0 | https://code.qt.io/cgit/pyside/pyside-setup.git/ and https://download.qt.io/official_releases/qt/ |
| libusb | LGPL-2.1-or-later | https://github.com/libusb/libusb |
| libusb-package | Apache-2.0 | https://github.com/pyocd/libusb-package |
| PyUSB | BSD-3-Clause | https://github.com/pyusb/pyusb |
| PyInstaller bootloader | GPL-2.0 with an exception that allows any use | https://github.com/pyinstaller/pyinstaller |

Qt, PySide6 and libusb are separate files in the program's `_internal` folder. You may replace them
with your own compatible builds, and you may reverse engineer SkyPortal to debug such changes.

## Downloaded, not included

SkyPortal can download the [usbip-win2](https://github.com/vadimgrn/usbip-win2) driver from its
author's GitHub page, if the user agrees. It has its own license and is not part of SkyPortal.
