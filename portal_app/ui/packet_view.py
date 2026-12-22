"""Firewall-style live view of the packet log. Dockable, or drag it out."""
from __future__ import annotations

import csv
from collections import deque
from datetime import datetime

from PySide6.QtCore import (
    QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt, QTimer, QUrl, Signal,
)
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDockWidget, QFileDialog, QHBoxLayout, QLabel, QPushButton,
    QTableView, QVBoxLayout, QWidget,
)

from ..packetlog import HEADER, format_line

MAX_ROWS = 5000
COLUMNS = ("Time", "Dir", "Path", "Cmd", "Slot", "Seq", "Summary", "Hex (32B)")
WIDTHS = (90, 45, 85, 50, 45, 45, 330, 640)
FIELDS = ("t_ms", "dir", "path", "cmd", "slot", "seq", "summary", "hex")
COMMANDS = ("R", "A", "C", "Q", "W", "Other")
_DIR_COLORS = {"TX": "#8FC1F0", "RX": "#9AD49A", "INT": "#E3B341"}


class PacketModel(QAbstractTableModel):
    def __init__(self) -> None:
        super().__init__()
        self.rows: deque = deque()

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return COLUMNS[section]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        row, column = self.rows[index.row()], index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            return self.text(row, column)
        if role == Qt.ItemDataRole.ForegroundRole and column == 1:
            return QColor(_DIR_COLORS.get(row["dir"], "#EEF1F7"))
        if role == Qt.ItemDataRole.DecorationRole and column == 6 and row["cmd"] == "C":
            return QColor(row["summary"])  # the colour itself, as a swatch
        return None

    @staticmethod
    def text(row: dict, column: int) -> str:
        value = row[FIELDS[column]]
        if column == 0:
            return f"{value:.1f}"
        if column == 6 and row.get("repeat_count", 1) > 1:
            return f"{value} (x{row['repeat_count']})"
        if column == 7:
            return " ".join(value[i:i + 2] for i in range(0, len(value), 2)).upper()
        return "" if value is None else str(value)

    def append(self, rows: list) -> None:
        rows = rows[-MAX_ROWS:]
        extra = len(self.rows) + len(rows) - MAX_ROWS
        if extra > 0:
            self.beginRemoveRows(QModelIndex(), 0, extra - 1)
            for _ in range(extra):
                self.rows.popleft()
            self.endRemoveRows()
        if rows:
            first = len(self.rows)
            self.beginInsertRows(QModelIndex(), first, first + len(rows) - 1)
            self.rows.extend(rows)
            self.endInsertRows()

    def clear(self) -> None:
        self.beginResetModel()
        self.rows.clear()
        self.endResetModel()


class PacketFilter(QSortFilterProxyModel):
    def __init__(self) -> None:
        super().__init__()
        self.dirs = {"TX", "RX", "INT"}
        self.cmds = set(COMMANDS)
        self.show_s = False

    def accepts(self, row: dict) -> bool:
        if row["dir"] not in self.dirs:
            return False
        if row["cmd"] == "S":
            return self.show_s
        return (row["cmd"] if row["cmd"] in COMMANDS else "Other") in self.cmds

    def filterAcceptsRow(self, source_row, _parent) -> bool:
        return self.accepts(self.sourceModel().rows[source_row])


class PacketDock(QDockWidget):
    message = Signal(str)

    def __init__(self, packets, parent=None) -> None:
        super().__init__("Live packet log", parent)
        self.setObjectName("packetLog")
        self._packets = packets
        self._polls = 0
        self.model = PacketModel()
        self.proxy = PacketFilter()
        self.proxy.setSourceModel(self.model)
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setWordWrap(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(22)
        for i, width in enumerate(WIDTHS):
            self.table.setColumnWidth(i, width)

        filters = QHBoxLayout()
        self.dir_boxes = {d: self._box(filters, d) for d in ("TX", "RX", "INT")}
        filters.addSpacing(18)
        self.cmd_boxes = {c: self._box(filters, c) for c in COMMANDS}
        filters.addSpacing(18)
        self.show_s = self._box(filters, "S polls", False)
        self.counter = QLabel()
        self.counter.setObjectName("muted")
        filters.addWidget(self.counter)
        filters.addStretch(1)

        actions = QHBoxLayout()
        self.pause = QPushButton("Pause scrolling")
        self.pause.setCheckable(True)
        self.pause.toggled.connect(self._paused)
        clear = QPushButton("Clear")
        clear.clicked.connect(self._clear)
        export = QPushButton("Export visible rows")
        export.clicked.connect(self._export)
        folder = QPushButton("Open Logs Folder")
        folder.clicked.connect(self._open_folder)
        for button in (self.pause, clear, export, folder):
            actions.addWidget(button)
        actions.addStretch(1)

        body = QWidget()
        box = QVBoxLayout(body)
        box.addLayout(filters)
        box.addWidget(self.table, 1)
        box.addLayout(actions)
        self.setWidget(body)
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self.drain)
        self.visibilityChanged.connect(self._visible)
        self._count()

    def _box(self, layout, text: str, checked: bool = True) -> QCheckBox:
        box = QCheckBox(text)
        box.setChecked(checked)
        box.toggled.connect(self._filters_changed)
        layout.addWidget(box)
        return box

    def _visible(self, visible: bool) -> None:
        if visible:
            self._timer.start()
        else:
            self._timer.stop()  # recording to disk goes on without us

    def _filters_changed(self, _on: bool = False) -> None:
        self.proxy.dirs = {d for d, b in self.dir_boxes.items() if b.isChecked()}
        self.proxy.cmds = {c for c, b in self.cmd_boxes.items() if b.isChecked()}
        self.proxy.show_s = self.show_s.isChecked()
        self.proxy.invalidateFilter()
        self._count()

    def _count(self) -> None:
        self.counter.setText(f"{self._polls:,} polls " + (
            "seen" if self.proxy.show_s else "hidden"))

    def drain(self) -> None:
        rows = []
        while len(rows) < 1000:
            try:
                rows.append(self._packets.live.popleft())
            except IndexError:
                break
        if not rows:
            return
        polls = sum(r.get("repeat_count", 1) for r in rows if r["cmd"] == "S")
        self.model.append(rows)
        if polls:
            self._polls += polls
            self._count()
        if not self.pause.isChecked():
            self.table.scrollToBottom()

    def _paused(self, on: bool) -> None:
        self.pause.setText("Resume scrolling" if on else "Pause scrolling")
        if not on:
            self.table.scrollToBottom()

    def _clear(self) -> None:
        self.model.clear()
        self._polls = 0
        self._count()

    def visible_rows(self) -> list[dict]:
        return [r for r in self.model.rows if self.proxy.accepts(r)]

    def _export(self) -> None:
        rows = self.visible_rows()
        path, chosen = QFileDialog.getSaveFileName(
            self, "Export visible rows", "packets.log", "Text log (*.log);;CSV (*.csv)")
        if not path:
            return
        if not path.lower().endswith((".log", ".csv")):
            path += ".csv" if "csv" in chosen else ".log"
        try:
            export_rows(path, rows, self._packets.start_time)
        except OSError as e:
            self.message.emit(f"Export failed: {e}")
            return
        self.message.emit(f"Exported {len(rows)} rows to {path}")

    def _open_folder(self) -> None:
        self._packets.folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._packets.folder)))


def export_rows(path: str, rows: list[dict], start: datetime) -> None:
    if path.lower().endswith(".csv"):
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            out = csv.DictWriter(f, [*FIELDS, "repeat_count", "last_t_ms"])
            out.writeheader()
            out.writerows(rows)
    else:
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(HEADER)
            f.writelines(format_line(row, start) + "\n" for row in rows)
