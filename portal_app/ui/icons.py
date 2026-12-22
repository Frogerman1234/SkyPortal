"""Figure pictures. Without one, a token is drawn: an element-coloured shape with
initials. No artwork is shipped; users add their own."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPixmap

ELEMENTS = {
    "air": "#9CC9DD", "earth": "#B98A54", "fire": "#E0633A", "water": "#3F86D1",
    "magic": "#9A63C9", "tech": "#DB9A35", "life": "#5FA854", "undead": "#7C8198",
    "light": "#EFE3A6", "dark": "#54496E", "": "#8792AB",
}
SIZE = 72
_SMALL_WORDS = {"of", "the", "and"}


def initials(name: str) -> str:
    words = [w for w in name.replace("-", " ").replace("(", " ").split()
             if w[0].isalnum() and w.lower() not in _SMALL_WORDS]
    if len(words) > 1:
        return (words[0][0] + words[1][0]).upper()
    return (words[0] if words else name)[:2].title()


def _shape(kind: str, r: QRectF) -> QPainterPath:
    path = QPainterPath()
    if kind == "swap_top":  # upper half
        path.moveTo(r.left(), r.center().y() + 8)
        path.arcTo(r, 180, -180)
        path.lineTo(r.right(), r.center().y() + 8)
        path.closeSubpath()
    elif kind == "swap_bottom":  # lower half
        path.moveTo(r.left(), r.center().y() - 8)
        path.arcTo(r, 180, 180)
        path.lineTo(r.right(), r.center().y() - 8)
        path.closeSubpath()
    elif kind in ("trap", "crystal"):  # crystal
        path.moveTo(r.center().x(), r.top())
        path.lineTo(r.right() - 9, r.top() + 20)
        path.lineTo(r.right() - 16, r.bottom())
        path.lineTo(r.left() + 16, r.bottom())
        path.lineTo(r.left() + 9, r.top() + 20)
        path.closeSubpath()
    elif kind in ("vehicle", "item", "location", "trophy"):
        path.addRoundedRect(r.adjusted(3, 3, -3, -3), 9, 9)
    else:
        path.addEllipse(r)
    return path


PICTURE_TYPES = (".png", ".jpg", ".jpeg", ".webp", ".bmp")


def picture_key(name: str) -> str:
    """"Tree Rex" and "tree_rex" are the same picture name."""
    return "".join(c for c in name.lower() if c.isalnum())


class IconFactory:
    """Pictures come from the given folders, first match wins. A file may be named
    after the figure (Tree Rex.png), <id>_<variant>.png or <id>.png."""

    def __init__(self, *folders: Path) -> None:
        self._folders = folders
        self.reload()

    def reload(self) -> None:
        self._cache: dict[str, QIcon] = {}
        self._files: dict[str, Path] = {}
        for folder in self._folders:
            if not folder.is_dir():
                continue
            for path in sorted(folder.iterdir()):
                if path.suffix.lower() in PICTURE_TYPES:
                    # Keep the underscore in 112_4614, so it cannot match 1124614.
                    stem = path.stem.strip().lower()
                    key = stem if stem.replace("_", "").isdigit() else picture_key(stem)
                    self._files.setdefault(key, path)

    def picture(self, entry) -> Path | None:
        for key in (f"{entry.id}_{entry.variant}", picture_key(entry.name), str(entry.id)):
            if key in self._files:
                return self._files[key]
        return None

    def set_picture(self, entry, source: str) -> bool:
        """Store a copy for this figure. False if the file is not a usable image."""
        image = QPixmap(source)
        if image.isNull():
            return False
        folder = self._folders[0]
        folder.mkdir(parents=True, exist_ok=True)
        small = image.scaled(256, 256, Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
        ok = small.save(str(folder / f"{entry.id}_{entry.variant}.png"))
        self.reload()
        return ok

    def clear_picture(self, entry) -> None:
        (self._folders[0] / f"{entry.id}_{entry.variant}.png").unlink(missing_ok=True)
        self.reload()

    def has_own_picture(self, entry) -> bool:
        return (self._folders[0] / f"{entry.id}_{entry.variant}.png").exists()

    def icon(self, entry) -> QIcon:
        icon = self._cache.get(entry.key)
        if icon is None:
            icon = self._cache[entry.key] = QIcon(self._pixmap(entry))
        return icon

    def _pixmap(self, entry) -> QPixmap:
        path = self.picture(entry)
        if path:
            custom = QPixmap(str(path))
            if not custom.isNull():
                return custom.scaled(SIZE, SIZE, Qt.AspectRatioMode.KeepAspectRatio,
                                     Qt.TransformationMode.SmoothTransformation)
        pix = QPixmap(SIZE, SIZE)
        pix.fill(Qt.GlobalColor.transparent)
        base = QColor(ELEMENTS.get(entry.element, ELEMENTS[""]))
        rect = QRectF(4, 4, SIZE - 8, SIZE - 8)
        path = _shape(entry.kind, rect)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillPath(path, base)
        p.strokePath(path, base.darker(150))
        font = QFont("Segoe UI")
        font.setPixelSize(22)
        font.setWeight(QFont.Weight.Bold)
        p.setFont(font)
        dark_text = base.lightness() > 135
        p.setPen(QColor("#1B2133") if dark_text else QColor("#FFFFFF"))
        shift = {"swap_top": -8, "swap_bottom": 8, "trap": 4, "crystal": 4}.get(entry.kind, 0)
        p.drawText(rect.translated(0, shift), Qt.AlignmentFlag.AlignCenter, initials(entry.name))
        p.end()
        return pix
