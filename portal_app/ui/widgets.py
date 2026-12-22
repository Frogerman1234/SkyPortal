from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QListWidget,
    QListWidgetItem, QPushButton, QToolButton, QVBoxLayout, QWidget,
)

from ..catalog import ELEMENTS, VERSIONS

STYLE = """
QWidget { background: #252C41; color: #EEF1F7; font-family: "Segoe UI"; font-size: 13px; }
QLabel { background: transparent; }
QLabel#muted { color: #B3BCD0; }
QLabel#title { font-size: 17px; font-weight: 600; }
QLineEdit, QComboBox { background: #1C2234; border: 1px solid #47526F; border-radius: 4px; padding: 6px 8px; }
QComboBox QAbstractItemView { background: #1C2234; selection-background-color: #46547A; }
QPushButton { background: #394463; border: 1px solid #55628A; border-radius: 4px; padding: 7px 14px; }
QPushButton:hover { background: #46547A; }
QPushButton:checked { border-color: #E3B341; }
QCheckBox:disabled { color: #6F7890; }
QPushButton:disabled { color: #8790A6; background: #2D354D; border-color: #3A4461; }
QPushButton#swap { background: #E3B341; border-color: #E3B341; color: #1C2234; font-weight: 600; }
QPushButton#swap:hover { background: #EFC45C; }
QPushButton#swap:disabled { background: #6B6040; border-color: #6B6040; color: #C9C2AC; }
QToolButton { background: transparent; border: 2px solid transparent; border-radius: 8px; padding: 2px; }
QToolButton:hover { background: #3A4564; }
QToolButton:checked { border-color: #E3B341; }
QLineEdit:focus, QComboBox:focus, QPushButton:focus, QToolButton:focus, QListWidget:focus { border-color: #E3B341; }
QListWidget { background: #1C2234; border: 1px solid #3A4461; border-radius: 4px; }
QListWidget::item { border-radius: 6px; padding: 4px; }
QListWidget::item:hover { background: #2D354D; }
QListWidget::item:selected { background: #46547A; color: #FFFFFF; }
QTabWidget::pane { border: 0; }
QTabBar::tab { padding: 7px 14px; color: #B3BCD0; border-bottom: 2px solid transparent; }
QTabBar::tab:selected { color: #FFFFFF; border-bottom-color: #E3B341; }
QFrame#seat { background: #2D354D; border-radius: 6px; }
QStatusBar { color: #EEF1F7; }
QTableView { background: #1C2234; gridline-color: #2D354D; font-family: Consolas; font-size: 12px; }
QTableView::item:selected { background: #46547A; }
QHeaderView::section { background: #2D354D; border: 0; padding: 4px 6px; }
QDockWidget::title { background: #2D354D; padding: 6px; }
"""


class IconGrid(QListWidget):
    """A clickable grid of catalog entries."""

    menu_wanted = Signal(object, object)  # entry, global position

    def __init__(self, icons) -> None:
        super().__init__()
        self._icons = icons
        self.setViewMode(QListWidget.ViewMode.IconMode)
        self.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.setMovement(QListWidget.Movement.Static)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setIconSize(QSize(64, 64))
        self.setGridSize(QSize(108, 112))
        self.setWordWrap(True)
        self.setUniformItemSizes(True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)

    def _menu(self, pos) -> None:
        item = self.itemAt(pos)
        if item:
            self.menu_wanted.emit(item.data(Qt.ItemDataRole.UserRole),
                                  self.viewport().mapToGlobal(pos))

    def set_entries(self, entries) -> None:
        self.clear()
        for entry in entries:
            item = QListWidgetItem(self._icons.icon(entry), entry.name)
            item.setData(Qt.ItemDataRole.UserRole, entry)
            item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
            item.setToolTip(f"{entry.name} (ID {entry.id}, variant {entry.variant})")
            self.addItem(item)

    def filter(self, text: str) -> None:
        text = text.strip().lower()
        for row in range(self.count()):
            item = self.item(row)
            item.setHidden(text not in item.text().lower())

    def current_entry(self):
        items = self.selectedItems()
        if not items or items[0].isHidden():
            return None
        return items[0].data(Qt.ItemDataRole.UserRole)


class PortalPlate(QWidget):
    """The portal seen from above: the rim glows in the live C colour and each
    slot is a spot on the plate."""

    slot_selected = Signal(int)

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumSize(380, 380)
        self._rgb = (0, 0, 0)
        self._buttons: list[QToolButton] = []
        self.selected = 0

    def set_slots(self, slots) -> None:
        for b in self._buttons:
            b.deleteLater()
        self._buttons = []
        for slot in slots:
            b = QToolButton(self)
            b.setCheckable(True)
            b.setAutoExclusive(True)
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            b.setIconSize(QSize(48, 48))
            b.setFixedSize(98, 82)
            b.clicked.connect(lambda _checked=False, i=slot.index: self.select(i))
            b.show()
            self._buttons.append(b)
        self._arrange()
        self.select(0)

    def select(self, index: int) -> None:
        if index < len(self._buttons):
            self.selected = index
            self._buttons[index].setChecked(True)
            self.slot_selected.emit(index)

    def set_slot(self, index: int, icon, text: str, tip: str) -> None:
        b = self._buttons[index]
        b.setIcon(icon)
        b.setText(b.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, 88))
        b.setToolTip(tip)
        b.setAccessibleName(tip)

    def set_rgb(self, rgb: tuple) -> None:
        if rgb != self._rgb:
            self._rgb = rgb
            self.setToolTip("Portal light: #%02X%02X%02X" % rgb)
            self.update()

    def _arrange(self) -> None:
        n = len(self._buttons)
        cx, cy = self.width() / 2, self.height() / 2
        radius = min(self.width(), self.height()) / 2 - 78
        for i, b in enumerate(self._buttons):
            angle = -math.pi / 2 + 2 * math.pi * (i - (0.5 if n % 2 == 0 else 0)) / max(n, 1)
            b.move(int(cx + radius * math.cos(angle) - b.width() / 2),
                   int(cy + radius * math.sin(angle) - b.height() / 2))

    def resizeEvent(self, event) -> None:
        self._arrange()
        super().resizeEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        side = min(self.width(), self.height()) - 12
        rect = QRectF((self.width() - side) / 2, (self.height() - side) / 2, side, side)
        centre = QPointF(rect.center())
        lit = any(self._rgb)
        light = QColor(*self._rgb) if lit else QColor("#47526F")
        if lit:
            glow = QRadialGradient(centre, side / 2)
            edge, clear = QColor(light), QColor(light)
            edge.setAlpha(150)
            clear.setAlpha(0)
            glow.setColorAt(0.80, clear)
            glow.setColorAt(0.93, edge)
            glow.setColorAt(1.0, clear)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(glow))
            p.drawEllipse(rect)
        inner = rect.adjusted(14, 14, -14, -14)
        p.setBrush(QColor("#2F3853"))
        p.setPen(QPen(light, 6))
        p.drawEllipse(inner)
        p.end()


class HotSeat(QFrame):
    load = Signal(int)
    assign = Signal(int)
    empty = Signal(int)

    def __init__(self, index: int) -> None:
        super().__init__()
        self.setObjectName("seat")
        self.button = QToolButton()
        self.button.setIconSize(QSize(44, 44))
        self.button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        self.button.setMinimumSize(128, 84)
        self.button.clicked.connect(lambda: self.load.emit(index))
        self.hotkey = QLabel()
        self.hotkey.setObjectName("muted")
        set_btn, clear_btn = QToolButton(), QToolButton()
        set_btn.setText("Set")
        set_btn.setToolTip("Store the figure selected below in this seat")
        set_btn.clicked.connect(lambda: self.assign.emit(index))
        clear_btn.setText("Clear")
        clear_btn.setToolTip("Empty this seat")
        clear_btn.clicked.connect(lambda: self.empty.emit(index))
        row = QHBoxLayout()
        row.addWidget(self.hotkey, 1)
        row.addWidget(set_btn)
        row.addWidget(clear_btn)
        box = QVBoxLayout(self)
        box.setContentsMargins(8, 6, 8, 6)
        box.addWidget(self.button, 0, Qt.AlignmentFlag.AlignHCenter)
        box.addLayout(row)


class FilterPanel(QFrame):
    """A row of element toggles and a row of version toggles."""

    changed = Signal()
    COLUMNS = 5

    def __init__(self, elements, versions) -> None:
        super().__init__()
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 4)
        self._elements = self._row(box, "Element", ELEMENTS, elements)
        self._versions = self._row(box, "Version", VERSIONS, versions)
        foot = QHBoxLayout()
        self.summary = QLabel()
        self.summary.setObjectName("muted")
        reset = QPushButton("Reset filters")
        reset.clicked.connect(lambda _c=False: self.select((), ("regular",)))
        foot.addWidget(self.summary, 1)
        foot.addWidget(reset)
        box.addLayout(foot)

    def _row(self, box, title, names, ticked) -> dict:
        box.addWidget(QLabel(f"{title} (none ticked shows all)"))
        grid, boxes = QGridLayout(), {}
        for n, (key, label) in enumerate(names.items()):
            check = boxes[key] = QCheckBox(label)
            check.setChecked(key in ticked)
            check.toggled.connect(lambda _on: self.changed.emit())
            grid.addWidget(check, n // self.COLUMNS, n % self.COLUMNS)
        box.addLayout(grid)
        return boxes

    def elements(self) -> list[str]:
        return [k for k, c in self._elements.items() if c.isChecked()]

    def versions(self) -> list[str]:
        return [k for k, c in self._versions.items() if c.isChecked()]

    def select(self, elements, versions) -> None:
        for boxes, ticked in ((self._elements, elements), (self._versions, versions)):
            for key, check in boxes.items():
                check.blockSignals(True)
                check.setChecked(key in ticked)
                check.blockSignals(False)
        self.changed.emit()

    def set_available(self, entries) -> None:
        """Grey out what this game has none of. A ticked box can always be unticked."""
        for boxes, found in ((self._elements, {e.element for e in entries}),
                             (self._versions, {e.version for e in entries})):
            for key, check in boxes.items():
                check.setEnabled(key in found or check.isChecked())
