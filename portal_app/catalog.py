"""Loads data/catalog.json (and an optional user catalog with the same shape)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PATH = Path(__file__).parent / "data" / "catalog.json"


@dataclass(frozen=True)
class CatalogEntry:
    id: int
    variant: int
    name: str
    game: str
    kind: str
    element: str = ""

    @property
    def key(self) -> str:
        return f"{self.id:05d}_{self.variant:05d}"


class Catalog:
    def __init__(self, *paths: Path) -> None:
        self.entries: list[CatalogEntry] = []
        self.by_key: dict[str, CatalogEntry] = {}
        self._by_id: dict[int, CatalogEntry] = {}
        for path in paths or (DEFAULT_PATH,):
            if Path(path).exists():
                self._load(Path(path))

    def _load(self, path: Path) -> None:
        data = json.loads(path.read_text("utf-8"))
        for n, row in enumerate(data["figures"]):
            try:
                entry = CatalogEntry(int(row["id"]), int(row["variant"]), row["name"],
                                     row["game"], row["kind"], row.get("element", ""))
                if not (0 <= entry.id <= 0xFFFF and 0 <= entry.variant <= 0xFFFF):
                    raise ValueError("id and variant must fit in 16 bits")
            except (KeyError, TypeError, ValueError) as e:
                raise ValueError(f"{path.name}: figure #{n + 1} is invalid: {e}") from e
            if entry.key in self.by_key:
                self.entries.remove(self.by_key[entry.key])
            self.entries.append(entry)
            self.by_key[entry.key] = entry
            self._by_id.setdefault(entry.id, entry)

    def for_profile(self, profile) -> list[CatalogEntry]:
        return [e for e in self.entries if profile.allows(e)]

    def identify(self, char_id: int, variant: int) -> CatalogEntry:
        """Best match for a physical figure: exact, then same character."""
        exact = self.by_key.get(f"{char_id:05d}_{variant:05d}")
        if exact:
            return exact
        base = self._by_id.get(char_id)
        if base:
            return CatalogEntry(char_id, variant, base.name, base.game, base.kind, base.element)
        return CatalogEntry(char_id, variant, f"Unknown #{char_id}", "", "core")
