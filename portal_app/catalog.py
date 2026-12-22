"""Loads data/catalog.json (and an optional user catalog with the same shape)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PATH = Path(__file__).parent / "data" / "catalog.json"

ELEMENTS = {
    "magic": "Magic", "water": "Water", "tech": "Tech", "fire": "Fire", "earth": "Earth",
    "life": "Life", "air": "Air", "undead": "Undead", "light": "Light", "dark": "Dark",
    "": "No element",
}
VERSIONS = {
    "regular": "Regular", "series2": "Series 2", "series3": "Series 3", "series4": "Series 4",
    "lightcore": "LightCore", "elite": "Eon's Elite", "legendary": "Legendary",
    "dark": "Dark edition", "nitro": "Nitro", "instant": "Instant", "sidekick": "Sidekicks",
    "holiday": "Holiday", "finish": "Rare finish", "other": "Other", "unreleased": "Unreleased",
    "villain": "Racing villains", "custom": "Create your own", "test": "Test",
}
# Filters narrow down characters. These helpers stay in reach whatever is ticked.
_HELPERS = {"item", "location", "trophy", "trap", "vehicle", "crystal"}


@dataclass(frozen=True)
class CatalogEntry:
    id: int
    variant: int
    name: str
    game: str
    kind: str
    element: str = ""
    version: str = "regular"  # a key of VERSIONS

    @property
    def key(self) -> str:
        return f"{self.id:05d}_{self.variant:05d}"


def _matches(entry, elements, versions) -> bool:
    helper = entry.kind in _HELPERS
    return ((not elements or entry.element in elements or (helper and not entry.element))
            and (not versions or entry.version in versions
                 or (helper and entry.version == "regular")))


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
                                     row["game"], row["kind"], row.get("element", ""),
                                     row.get("version", "regular"))
                if entry.version not in VERSIONS:
                    raise ValueError(f"unknown version {entry.version!r}")
                if not (0 <= entry.id <= 0xFFFF and 0 <= entry.variant <= 0xFFFF):
                    raise ValueError("id and variant must fit in 16 bits")
            except (KeyError, TypeError, ValueError) as e:
                raise ValueError(f"{path.name}: figure #{n + 1} is invalid: {e}") from e
            if entry.key in self.by_key:
                self.entries.remove(self.by_key[entry.key])
            self.entries.append(entry)
            self.by_key[entry.key] = entry
            self._by_id.setdefault(entry.id, entry)

    def for_profile(self, profile, elements=(), versions=()) -> list[CatalogEntry]:
        """Figures for one game. An empty filter lets everything through. Other
        versions follow their regular figure."""
        order = {}
        for n, e in enumerate(self.entries):
            order.setdefault(e.id, n)
        found = [e for e in self.entries
                 if profile.allows(e) and _matches(e, elements, versions)]
        return sorted(found, key=lambda e: order[e.id])

    def identify(self, char_id: int, variant: int) -> CatalogEntry:
        """Best match for a physical figure: exact, then same character."""
        exact = self.by_key.get(f"{char_id:05d}_{variant:05d}")
        if exact:
            return exact
        base = self._by_id.get(char_id)
        if base:
            return CatalogEntry(char_id, variant, base.name, base.game, base.kind, base.element)
        return CatalogEntry(char_id, variant, f"Unknown #{char_id}", "", "core")
