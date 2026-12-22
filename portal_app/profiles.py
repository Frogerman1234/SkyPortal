"""The six Xbox 360 games: reset ID, allowed figures and slot layout.

A slot's position in the list is its number on the wire. The layout is how this
app organises its own portal; the games accept any figure in any slot.
"""
from __future__ import annotations

from dataclasses import dataclass

# Catalog kinds
CORE, TOP, BOTTOM, MINI = "core", "swap_top", "swap_bottom", "mini"
ITEM, LOCATION, TRAP = "item", "location", "trap"
VEHICLE, TROPHY, SENSEI, CRYSTAL = "vehicle", "trophy", "sensei", "crystal"

FIGURES = frozenset({CORE, TOP, MINI, SENSEI, CRYSTAL})
ITEMS = frozenset({ITEM, LOCATION, TROPHY})


@dataclass(frozen=True)
class SlotDef:
    index: int
    label: str
    accepts: frozenset
    pair: int | None = None  # figure slot <-> its Swapper-bottom slot


@dataclass(frozen=True)
class GameProfile:
    key: str
    name: str
    portal_id: bytes
    games: frozenset  # catalog "game" values this title understands
    kinds: frozenset
    slots: tuple

    @property
    def has_swappers(self) -> bool:
        return TOP in self.kinds

    def allows(self, entry) -> bool:
        return entry.game in self.games and entry.kind in self.kinds

    def slot(self, index: int) -> SlotDef:
        return self.slots[index]

    def slot_for(self, kind: str, preferred: int | None = None) -> int | None:
        """The preferred slot if it takes this kind, else its paired slot, else
        the first slot that does."""
        if preferred is not None and 0 <= preferred < len(self.slots):
            sd = self.slots[preferred]
            if kind in sd.accepts:
                return preferred
            if sd.pair is not None and kind in self.slots[sd.pair].accepts:
                return sd.pair
        return next((s.index for s in self.slots if kind in s.accepts), None)


def _slots(*spec) -> tuple:
    return tuple(SlotDef(i, label, frozenset(acc), pair)
                 for i, (label, acc, pair) in enumerate(spec))


_SIMPLE = _slots(("Player 1", FIGURES, None), ("Player 2", FIGURES, None),
                 ("Item / Location", ITEMS, None), ("Item 2", ITEMS, None))
_SWAP = (("Player 1", FIGURES, 1), ("P1 Swapper bottom", {BOTTOM}, 0),
         ("Player 2", FIGURES, 3), ("P2 Swapper bottom", {BOTTOM}, 2))
_ITEM = ("Item / Location", ITEMS, None)

_ORDER = ("ssa", "giants", "swap", "trap", "super", "imag")
_BASE = frozenset({CORE, MINI, ITEM, LOCATION})
_SF = _BASE | {TOP, BOTTOM}


def _through(key: str) -> frozenset:
    return frozenset(_ORDER[: _ORDER.index(key) + 1])


PROFILES = {
    p.key: p
    for p in (
        GameProfile("ssa", "Spyro's Adventure", b"\x01\x28", _through("ssa"), _BASE, _SIMPLE),
        GameProfile("giants", "Giants", b"\x01\x48", _through("giants"), _BASE, _SIMPLE),
        GameProfile("swap", "SWAP Force", b"\x02\x03", _through("swap"), _SF,
                    _slots(*_SWAP, _ITEM, ("Item 2", ITEMS, None))),
        GameProfile("trap", "Trap Team", b"\x02\x1b", _through("trap"), _SF | {TRAP},
                    _slots(*_SWAP, ("Trap", {TRAP}, None), _ITEM)),
        GameProfile("super", "SuperChargers", b"\x02\x0a\x03\x02", _through("super"),
                    _SF | {VEHICLE, TROPHY},
                    _slots(*_SWAP, ("Vehicle", {VEHICLE}, None), _ITEM)),
        GameProfile("imag", "Imaginators", b"\x02\x0a\x05\x08", _through("imag"),
                    _SF | {SENSEI, CRYSTAL},
                    _slots(*_SWAP, ("Creation Crystal", {CRYSTAL}, None), _ITEM)),
    )
}
