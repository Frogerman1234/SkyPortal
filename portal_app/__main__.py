"""python -m portal_app [--devmode]"""
from __future__ import annotations

import argparse
import logging
import sys
from logging.handlers import RotatingFileHandler

from .config import home_dir
from .packetlog import choose_folder
from .winutil import ABOVE_NORMAL, app_dir, keep_timing


def main() -> int:
    parser = argparse.ArgumentParser(prog="SkyPortal")
    parser.add_argument("--devmode", action="store_true",
                        help="open the live packet log (also Ctrl+Shift+D)")
    args, qt_args = parser.parse_known_args()
    from PySide6.QtCore import QLockFile, QTimer
    from PySide6.QtWidgets import QApplication, QMessageBox

    from .ui.main_window import MainWindow
    from .ui.widgets import STYLE

    home = home_dir()
    home.mkdir(parents=True, exist_ok=True)
    choose_folder(app_dir(), home).mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s",
        handlers=[RotatingFileHandler(choose_folder(app_dir(), home) / "skyportal.log", maxBytes=500_000, backupCount=2,
                                      encoding="utf-8")])
    app = QApplication([sys.argv[0], *qt_args])
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    lock = QLockFile(str(home / "skyportal.lock"))
    if not lock.tryLock(100):
        QMessageBox.warning(None, "SkyPortal", "SkyPortal is already running.")
        return 1
    keep_timing(ABOVE_NORMAL)
    window = MainWindow(devmode=args.devmode)
    app.aboutToQuit.connect(window.ctl.packets.stop)
    window.show()
    QTimer.singleShot(400, lambda: window.offer_driver(first_run=True))
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
