from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox, QPushButton, QTabWidget, QVBoxLayout, QWidget,
)

from .. import AUTHOR, PROJECT_URL, __version__, driver_setup
from .. import profiles as G
from .. import protocol as P
from ..bridge_manager import find_usbip
from ..config import SEATS
from ..controller import Controller
from ..hotkeys import HotkeyThread
from ..winutil import app_dir
from ..worker import PASSTHROUGH, SlotView
from .icons import IconFactory
from .packet_view import PacketDock
from .widgets import FilterPanel, HotSeat, IconGrid, PortalPlate

TABS = (("Figures", {G.CORE, G.MINI, G.SENSEI}), ("Swappers", {G.TOP, G.BOTTOM}),
        ("Traps", {G.TRAP}), ("Vehicles", {G.VEHICLE}), ("Creation Crystals", {G.CRYSTAL}),
        ("Items and places", {G.ITEM, G.LOCATION, G.TROPHY}))


class _Events(QObject):
    """Carries callbacks from other threads into the UI thread."""
    message = Signal(str)
    bridge = Signal(str, str)
    hotkey = Signal(int)
    driver = Signal(bool, str)


class HotkeyDialog(QDialog):
    def __init__(self, config, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Hotkeys")
        form = QFormLayout(self)
        self.edits = [QLineEdit(k) for k in config.seat_hotkeys] + [QLineEdit(config.remove_hotkey)]
        for i, edit in enumerate(self.edits):
            edit.setPlaceholderText("none")
            form.addRow(f"Hot seat {i + 1}" if i < SEATS else "Remove", edit)
        self.everywhere = QCheckBox("Work in every program, not only in Xenia")
        self.everywhere.setChecked(config.hotkeys_everywhere)
        self.everywhere.setToolTip("Other programs stop receiving these keys while SkyPortal runs")
        form.addRow(self.everywhere)
        hint = QLabel("Examples: 1, F5, Ctrl+Alt+1, Num0. Leave blank for none.")
        hint.setObjectName("muted")
        form.addRow(hint)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def keys(self) -> list[str]:
        return [e.text().strip() for e in self.edits]


class MainWindow(QMainWindow):
    def __init__(self, controller_factory=Controller, devmode: bool = False) -> None:
        super().__init__()
        self.setWindowTitle("SkyPortal")
        self.resize(1120, 800)
        self.events = _Events()
        self.events.message.connect(self._show_message)
        self.events.bridge.connect(self._bridge_changed)
        self.events.hotkey.connect(self._hotkey)
        self.events.driver.connect(self._driver_done)
        self.ctl = controller_factory(on_message=self.events.message.emit,
                                      on_bridge=self.events.bridge.emit)
        self.icons = IconFactory(self.ctl.home / "icons",
                                 app_dir() / "icons")
        self._view = None
        self._build()
        self._game_changed()
        self._refresh_seats()
        self.hotkeys = HotkeyThread(self.events.hotkey.emit, self.events.message.emit)
        self.hotkeys.start()
        self._apply_hotkeys()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll)
        self._timer.start(50)
        self.packet_dock = PacketDock(self.ctl.packets, self)
        self.packet_dock.message.connect(self._show_message)
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self.packet_dock)
        self.packet_dock.setVisible(devmode)
        # Qt's right-click menu would list the hidden log for everyone.
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        shortcut = QShortcut(QKeySequence("Ctrl+Shift+D"), self)
        shortcut.activated.connect(self._toggle_devmode)

    # ---- layout ------------------------------------------------------------
    def _build(self) -> None:
        self.seats = [HotSeat(i) for i in range(SEATS)]
        seat_row = QHBoxLayout()
        for seat in self.seats:
            seat.load.connect(self._use_seat)
            seat.assign.connect(self._assign_seat)
            seat.empty.connect(lambda i: self._store_seat(i, []))
            seat_row.addWidget(seat, 1)

        self.game = QComboBox()
        for key, profile in G.PROFILES.items():
            self.game.addItem(profile.name, key)
        self.game.setCurrentIndex(list(G.PROFILES).index(self.ctl.profile.key))
        self.game.currentIndexChanged.connect(self._game_changed)
        self.mode = QLabel()
        self.mode.setObjectName("title")
        self.xenia = QLabel()
        self.xenia.setObjectName("muted")
        self.connect_btn = QPushButton("Connect to Xenia")
        self.connect_btn.clicked.connect(self._toggle_bridge)
        keys_btn = QPushButton("Hotkeys")
        keys_btn.clicked.connect(self._edit_hotkeys)
        about_btn = QPushButton("About")
        about_btn.clicked.connect(self._about)
        self.plate = PortalPlate()
        self.plate.slot_selected.connect(lambda _i: self._update_buttons())
        self.remove_btn = QPushButton("Remove")
        self.remove_btn.setToolTip("Take the figure off the selected spot")
        self.remove_btn.clicked.connect(self._remove)
        self.remove_all = QPushButton("Remove all")
        self.remove_all.clicked.connect(self._remove_all)

        left = QVBoxLayout()
        left.addWidget(self.game)
        left.addWidget(self.mode)
        left.addWidget(self.xenia)
        left.addWidget(self.plate, 1)
        row = QHBoxLayout()
        row.addWidget(self.remove_btn, 1)
        row.addWidget(self.remove_all, 1)
        left.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(self.connect_btn, 1)
        row.addWidget(keys_btn)
        row.addWidget(about_btn)
        left.addLayout(row)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Find a figure")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        cfg = self.ctl.config
        self.filters = FilterPanel(cfg.elements, cfg.versions)
        self.filters.changed.connect(self._filters_changed)
        if not cfg.filters_open:
            self.filters.hide()  # showing it before it has a parent opens a window
        self.filter_btn = QPushButton("Filters")
        self.filter_btn.setCheckable(True)
        self.filter_btn.setChecked(cfg.filters_open)
        self.filter_btn.toggled.connect(self._filters_opened)
        self.tabs = QTabWidget()
        self.tabs.currentChanged.connect(lambda _i: self._update_buttons())
        self.swap_btn = QPushButton("Swap")
        self.swap_btn.setObjectName("swap")
        self.swap_btn.clicked.connect(self._swap)
        self.pick = QLabel()
        self.pick.setWordWrap(True)
        right = QVBoxLayout()
        row = QHBoxLayout()
        row.addWidget(self.search, 1)
        row.addWidget(self.filter_btn)
        right.addLayout(row)
        right.addWidget(self.filters)
        right.addWidget(self.tabs, 1)
        row = QHBoxLayout()
        row.addWidget(self.pick, 1)
        row.addWidget(self.swap_btn)
        right.addLayout(row)

        body = QHBoxLayout()
        body.setSpacing(18)
        body.addLayout(left, 4)
        body.addLayout(right, 7)
        root = QWidget()
        outer = QVBoxLayout(root)
        outer.setContentsMargins(14, 12, 14, 8)
        outer.setSpacing(14)
        outer.addLayout(seat_row)
        outer.addLayout(body, 1)
        self.setCentralWidget(root)
        self.statusBar()

    def _grid(self, entries) -> IconGrid:
        grid = IconGrid(self.icons)
        grid.set_entries(entries)
        grid.itemSelectionChanged.connect(self._update_buttons)
        grid.menu_wanted.connect(self._picture_menu)
        grid.itemDoubleClicked.connect(lambda item: self._place(
            [item.data(Qt.ItemDataRole.UserRole)]))
        return grid

    # ---- game and pickers ----------------------------------------------------
    def _game_changed(self, _index: int = 0) -> None:
        key = self.game.currentData()
        if key != self.ctl.profile.key:
            self.ctl.set_profile(key)
        self._fill_pickers()
        self.plate.set_slots(self.ctl.profile.slots)
        self._view = None
        self._filter(self.search.text())
        self._refresh_seats()

    def _fill_pickers(self) -> None:
        elements, versions = self.filters.elements(), self.filters.versions()
        self.filters.set_available(self.ctl.catalog.for_profile(self.ctl.profile))
        entries = self.ctl.catalog.for_profile(self.ctl.profile, elements, versions)
        active = len(elements) + (0 if versions == ["regular"] else len(versions) or 1)
        self.filter_btn.setText(f"Filters ({active})" if active else "Filters")
        figures = sum(e.kind in G.FIGURES | {G.BOTTOM} and e.kind != G.CRYSTAL for e in entries)
        self.filters.summary.setText(f"{figures} figures match" if figures else
                                     "No figures match. Untick something or reset.")
        self.pickers: list[list[IconGrid]] = []
        self.tabs.blockSignals(True)
        while self.tabs.count():
            page = self.tabs.widget(0)
            self.tabs.removeTab(0)
            page.deleteLater()
        for title, kinds in TABS:
            if not kinds & self.ctl.profile.kinds:
                continue
            if G.TOP in kinds:
                page, grids = QWidget(), []
                box = QHBoxLayout(page)
                box.setContentsMargins(0, 8, 0, 0)
                for label, kind in (("Swapper top", G.TOP), ("Swapper bottom", G.BOTTOM)):
                    column = QVBoxLayout()
                    column.addWidget(QLabel(label))
                    grids.append(self._grid([e for e in entries if e.kind == kind]))
                    column.addWidget(grids[-1])
                    box.addLayout(column)
            else:
                page = self._grid([e for e in entries if e.kind in kinds])
                grids = [page]
            self.pickers.append(grids)
            self.tabs.addTab(page, title)
        self.tabs.blockSignals(False)

    def _redraw(self) -> None:
        """Rebuild the lists without touching what is on the portal."""
        tab = self.tabs.currentIndex()
        self._fill_pickers()
        self.tabs.setCurrentIndex(tab)
        self._view = None
        self._filter(self.search.text())
        self._refresh_seats()

    def _filters_changed(self) -> None:
        self.ctl.config.elements = self.filters.elements()
        self.ctl.config.versions = self.filters.versions()
        self.ctl.save()
        self._redraw()

    def _filters_opened(self, on: bool) -> None:
        self.filters.setVisible(on)
        self.ctl.config.filters_open = on
        self.ctl.save()

    # ---- pictures --------------------------------------------------------------
    def _picture_menu(self, entry, where) -> None:
        menu = QMenu(self)
        choose = menu.addAction("Choose picture")
        remove = menu.addAction("Remove picture")
        remove.setEnabled(self.icons.has_own_picture(entry))
        menu.addSeparator()
        folder = menu.addAction("Open pictures folder")
        refresh = menu.addAction("Reload pictures")
        action = menu.exec(where)
        if action is None:
            return
        if action == choose:
            path, _ = QFileDialog.getOpenFileName(
                self, f"Picture for {entry.name}", "", "Pictures (*.png *.jpg *.jpeg *.webp *.bmp)")
            if not path:
                return
            if not self.icons.set_picture(entry, path):
                self._show_message("That file could not be used as a picture.")
                return
        elif action == remove:
            self.icons.clear_picture(entry)
        elif action == folder:
            target = self.ctl.home / "icons"
            target.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
            return
        elif action == refresh:
            self.icons.reload()
        # The menu belongs to a list that _redraw replaces, so let it close first.
        QTimer.singleShot(0, self._redraw)

    def _filter(self, text: str) -> None:
        for grids in self.pickers:
            for grid in grids:
                grid.filter(text)
        self._update_buttons()

    def _picked(self) -> list:
        index = self.tabs.currentIndex()
        if not 0 <= index < len(self.pickers):
            return []
        return [e for e in (g.current_entry() for g in self.pickers[index]) if e]

    # ---- actions ---------------------------------------------------------------
    def _place(self, entries) -> None:
        if self.ctl.place_combo(entries, self.plate.selected):
            self._show_message(f"{self._names(entries)} placed.")
        self._update_buttons()

    def _swap(self) -> None:
        self._place(self._picked())

    def _remove(self) -> None:
        self.ctl.remove(self.plate.selected)
        self._update_buttons()

    def _remove_all(self) -> None:
        self.ctl.clear()
        self._update_buttons()

    def _use_seat(self, seat: int) -> None:
        entries = self.ctl.seat_entries(seat)
        if self.ctl.use_seat(seat, self.plate.selected):
            self._show_message(f"{self._names(entries)} placed.")
        self._update_buttons()

    def _assign_seat(self, seat: int) -> None:
        picked = self._picked()
        if picked:
            self._store_seat(seat, picked)
        else:
            self._show_message("Select a figure below first, then press Set.")

    def _store_seat(self, seat: int, entries) -> None:
        self.ctl.assign_seat(seat, entries)
        self._refresh_seats()

    def _hotkey(self, index: int) -> None:
        if index < SEATS:
            self._use_seat(index)
        else:
            self._remove()

    def _edit_hotkeys(self) -> None:
        dialog = HotkeyDialog(self.ctl.config, self)
        while dialog.exec() == QDialog.DialogCode.Accepted:
            keys, everywhere = dialog.keys(), dialog.everywhere.isChecked()
            try:
                self.hotkeys.configure(keys, everywhere)
            except ValueError as e:
                QMessageBox.warning(self, "Hotkeys", f"Not saved: {e}.")
                continue
            cfg = self.ctl.config
            cfg.seat_hotkeys, cfg.remove_hotkey = keys[:SEATS], keys[SEATS]
            cfg.hotkeys_everywhere = everywhere
            self.ctl.save()
            self._refresh_seats()
            return

    def _about(self) -> None:
        link = f'<p><a href="{PROJECT_URL}">{PROJECT_URL}</a></p>' if PROJECT_URL else ""
        QMessageBox.about(
            self, "About SkyPortal",
            f"<h3>SkyPortal {__version__}</h3>"
            f"<p>Created by {AUTHOR}. Most of the code was written by Claude, "
            f"Anthropic's AI model, under {AUTHOR}'s direction.</p>{link}"
            "<p>Free under the MIT license. An unofficial fan project, not affiliated with "
            "Activision, Microsoft or the Xenia team.</p>")

    def _apply_hotkeys(self) -> None:
        cfg = self.ctl.config
        try:
            self.hotkeys.configure([*cfg.seat_hotkeys, cfg.remove_hotkey], cfg.hotkeys_everywhere)
        except ValueError as e:
            self._show_message(f"Hotkeys are off: {e}.")

    def _toggle_devmode(self) -> None:
        self.packet_dock.setVisible(not self.packet_dock.isVisible())

    # ---- driver ------------------------------------------------------------------
    def offer_driver(self, first_run: bool = False) -> None:
        """Ask before installing the USB driver. Quiet if it is there already."""
        cfg = self.ctl.config
        if find_usbip() or not driver_setup.supported() or (first_run and cfg.driver_offered):
            return
        cfg.driver_offered = True
        self.ctl.save()
        answer = QMessageBox.question(
            self, "Install the USB driver?",
            "Xenia only sees real USB devices, so SkyPortal needs the free usbip-win2 driver "
            f"(version {driver_setup.VERSION}) to show it a virtual portal.\n\n"
            "SkyPortal can download it from GitHub and install it. Windows will ask for "
            "permission. USB devices drop out for a moment, so finish any file copies first. "
            "The driver's author also suggests creating a restore point before installing.\n\n"
            "Install it now?")
        if answer != QMessageBox.StandardButton.Yes:
            self._show_message("Not installed. Press Connect to Xenia when you want it.")
            return
        self.connect_btn.setEnabled(False)
        self._show_message("Downloading the USB driver")

        def work() -> None:
            shown = [-10]

            def progress(pct: int) -> None:
                if pct >= shown[0] + 10:
                    shown[0] = pct
                    self.events.message.emit(f"Downloading the USB driver: {pct}%"
                                             if pct < 100 else "Installing the USB driver")
            try:
                driver_setup.install(progress)
                self.events.driver.emit(True, "")
            except Exception as e:  # shown to the user, whatever it is
                self.events.driver.emit(False, str(e))
        threading.Thread(target=work, name="driver-setup", daemon=True).start()

    def _driver_done(self, ok: bool, text: str) -> None:
        self.connect_btn.setEnabled(True)
        if not ok:
            QMessageBox.warning(self, "USB driver", text)
        elif find_usbip():
            self._show_message("USB driver installed.")
            self._toggle_bridge()
        else:
            self._show_message("USB driver installed. Restart Windows, then press Connect to Xenia.")

    def _toggle_bridge(self) -> None:
        if self.ctl.bridge.state != "on" and not find_usbip() and driver_setup.supported():
            self.offer_driver()
            return
        on = self.ctl.bridge.state == "on"
        self.connect_btn.setEnabled(False)
        self.ctl.config.auto_connect = not on
        self.ctl.save()
        (self.ctl.bridge.disconnect if on else self.ctl.bridge.connect)()

    # ---- display -----------------------------------------------------------------
    @staticmethod
    def _names(entries) -> str:
        return " + ".join(e.name for e in entries)

    def _show_message(self, text: str) -> None:
        self.statusBar().showMessage(text, 12000 if text else 0)

    def _bridge_changed(self, state: str, text: str) -> None:
        self.connect_btn.setEnabled(state != "starting")
        self.connect_btn.setText({"on": "Disconnect from Xenia", "starting": "Connecting"}.get(
            state, "Connect to Xenia"))
        if text:
            self._show_message(text)

    def _refresh_seats(self) -> None:
        cfg = self.ctl.config
        for i, seat in enumerate(self.seats):
            entries = self.ctl.seat_entries(i)
            seat.button.setIcon(self.icons.icon(entries[0]) if entries else QIcon())
            name = self._names(entries) or "Empty seat"
            seat.button.setText(seat.button.fontMetrics().elidedText(
                name, Qt.TextElideMode.ElideRight, 150))
            usable = bool(entries) and all(self.ctl.profile.allows(e) for e in entries)
            seat.button.setEnabled(usable)
            seat.button.setToolTip(name if usable or not entries
                                   else f"{name} does not work in {self.ctl.profile.name}")
            key = cfg.seat_hotkeys[i]
            seat.hotkey.setText(f"Key {key}" if key else "No hotkey")
        key = cfg.remove_hotkey
        self.remove_btn.setText(f"Remove (key {key})" if key else "Remove")

    def _update_buttons(self) -> None:
        virtual = self.ctl.worker.view.mode != PASSTHROUGH
        picked = self._picked()
        self.swap_btn.setEnabled(virtual and bool(picked))
        self.remove_btn.setEnabled(virtual and self.plate.selected in self.ctl.placed)
        self.remove_all.setEnabled(virtual and bool(self.ctl.placed))
        if not virtual:
            self.pick.setText("Figures come from the physical portal.")
        elif picked:
            self.pick.setText(self._names(picked))
        else:
            self.pick.setText("Select a figure, then Swap. Double-click swaps at once.")

    def _poll(self) -> None:
        view = self.ctl.worker.view
        if view is self._view:
            return
        self._view = view
        physical = view.mode == PASSTHROUGH
        self.mode.setText("Pass-through: physical portal" if physical else "Virtual portal")
        self.xenia.setText("Xenia is reading the portal" if view.xenia_polling
                           else "Waiting for a game in Xenia")
        self.plate.set_rgb(view.rgb)
        # A physical portal numbers figures by arrival, so list the occupied ones.
        occupied = [i for i, sv in enumerate(view.slots) if sv.state != P.EMPTY]
        for n, slot in enumerate(self.ctl.profile.slots):
            source = (occupied[n] if n < len(occupied) else None) if physical else n
            sv = view.slots[source] if source is not None else SlotView()
            label = f"Spot {n + 1}" if physical else slot.label
            entry = None
            if sv.key:
                entry = self.ctl.catalog.by_key.get(sv.key)
            elif sv.char_id is not None:
                entry = self.ctl.catalog.identify(sv.char_id, sv.variant)
            if entry:
                text = entry.name
            elif physical and sv.state != P.EMPTY:
                text = "Unreadable" if sv.unreadable else "Reading"
            else:
                text = label
            self.plate.set_slot(n, self.icons.icon(entry) if entry else QIcon(),
                                text, f"{label}: {text}" if text != label else f"{label}: empty")
        self._update_buttons()

    def closeEvent(self, event) -> None:
        self._timer.stop()
        self.hotkeys.stop()
        if not self.ctl.shutdown():
            QMessageBox.warning(self, "SkyPortal", "Some figures could not be saved. "
                                f"Check that this folder is writable:\n{self.ctl.store.folder}")
        event.accept()
