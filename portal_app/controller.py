"""Everything the window can do, without any Qt. Methods are called from one
thread (the UI thread); callbacks may arrive on any thread."""
from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import __version__
from . import profiles as G
from .bridge_manager import BridgeManager
from .catalog import DEFAULT_PATH, Catalog, CatalogEntry
from .config import Config, home_dir
from .figures import FigureStore
from .guard import XeniaGuard
from .packetlog import ErrorsToPacketLog, PacketLog, choose_folder
from .physical import HotplugMonitor
from .shared_portal import SharedPortal
from .winutil import app_dir
from .worker import PASSTHROUGH, PortalWorker

log = logging.getLogger(__name__)


class Controller:
    def __init__(self, home: Path | None = None, on_message=lambda text: None,
                 on_bridge=lambda state, text: None, monitor: bool = True,
                 log_folder: Path | None = None) -> None:
        self.home = home or home_dir()
        self.home.mkdir(parents=True, exist_ok=True)
        self._config_path = self.home / "settings.json"
        self.config = Config.load(self._config_path)
        self.catalog = Catalog(DEFAULT_PATH, self.home / "catalog.json")
        self.profile = G.PROFILES.get(self.config.profile, G.PROFILES["ssa"])
        self.placed: dict[int, CatalogEntry] = {}  # what the user asked for
        self.packets = PacketLog(log_folder or choose_folder(app_dir(), self.home), on_message)
        self.packets.start()
        self._handler = ErrorsToPacketLog(self.packets)
        logging.getLogger().addHandler(self._handler)

        def message(text: str) -> None:  # whatever the user is told is recorded too
            if text:
                self.packets.note(f"Message: {text}")
            on_message(text)

        def bridge_changed(state: str, text: str) -> None:
            self.packets.note(f"Xenia connection: {state}" + (f", {text}" if text else ""))
            on_bridge(state, text)
        self.message = message
        self.store = FigureStore(self.home / "figures", on_error=message)
        self.store.start()
        self._note(f"SkyPortal {__version__} started, game {self.profile.name}")
        self.worker = PortalWorker(SharedPortal(), self.profile.portal_id, self.packets)
        self.worker.start()
        self._io = ThreadPoolExecutor(1, "figure-io")  # one thread keeps the order
        self.bridge = BridgeManager(bridge_changed, self.config.status_ms)
        self.monitor = HotplugMonitor(self._linked, self._unlinked, message) if monitor else None
        if self.monitor:
            self.monitor.start()
        self.guard = XeniaGuard(SharedPortal(), self.bridge, self.packets.note)
        self.guard.start()
        if self.config.auto_connect:
            self.bridge.connect()

    def shutdown(self) -> bool:
        """Stop everything and save. False if a figure could not be written."""
        self.guard.stop()
        if self.monitor:
            self.monitor.stop()
        self.bridge.shutdown()
        self._io.shutdown(wait=True)
        self.worker.stop()
        self.save()
        saved = self.store.stop()
        logging.getLogger().removeHandler(self._handler)
        self.packets.stop()  # last, so it can record trouble from all of the above
        return saved

    def _note(self, text: str) -> None:
        """App events for the packet log; only before the worker starts or on it."""
        self.packets.event(time.perf_counter(), "VIRTUAL", text)

    def save(self) -> None:
        try:
            self.config.save(self._config_path)
        except OSError as e:
            self.message(f"Could not save settings: {e}")

    # ---- physical portal (monitor thread) ---------------------------------
    def _linked(self, link) -> None:
        self.worker.attach_link(link)
        self.bridge.avoid(link.ids)

    def _unlinked(self, _ids) -> None:
        self.bridge.reattach()

    # ---- game --------------------------------------------------------------
    def set_profile(self, key: str) -> None:
        self.clear()
        self.profile = G.PROFILES[key]
        self.config.profile = key
        self.worker.set_portal_id(self.profile.portal_id)
        self.worker.post(self._note, f"Game changed to {self.profile.name}")
        self.save()

    # ---- figures -----------------------------------------------------------
    def place(self, entry: CatalogEntry, preferred: int | None = None) -> int | None:
        """Swap a figure in. Returns the slot used, or None with a message."""
        if self.worker.view.mode == PASSTHROUGH:
            self.message("A physical portal is connected. Unplug it to use virtual figures.")
            return None
        if not self.profile.allows(entry):
            self.message(f"{entry.name} does not work in {self.profile.name}.")
            return None
        index = self.profile.slot_for(entry.kind, preferred)
        for i in [i for i, e in self.placed.items() if e == entry and i != index]:
            del self.placed[i]  # the portal moves it for us
        pair = self.profile.slot(index).pair
        if pair is not None and pair in self.placed:
            # A top belongs with a bottom; any other figure stands alone.
            if {entry.kind, self.placed[pair].kind} != {G.TOP, G.BOTTOM}:
                self.remove(pair)
        self.placed[index] = entry
        self._io.submit(self._load, index, entry)
        return index

    def _load(self, index: int, entry: CatalogEntry) -> None:
        try:
            figure = self.store.load(entry)
        except (OSError, ValueError) as e:
            self.message(f"Could not load {entry.name}: {e}")
            if self.placed.get(index) == entry:
                self.placed.pop(index, None)
                self.worker.remove(index)
            return
        self.worker.place(index, figure)

    def place_combo(self, entries: list[CatalogEntry], preferred: int | None = None) -> bool:
        """A single figure, or a Swapper top plus bottom, for the same player."""
        for entry in entries:  # check all first, so half a combo never loads
            if not self.profile.allows(entry):
                self.message(f"{entry.name} does not work in {self.profile.name}.")
                return False
        slot = preferred
        for entry in sorted(entries, key=lambda e: e.kind == G.BOTTOM):
            slot = self.place(entry, slot)
            if slot is None:
                return False
        return bool(entries)

    def remove(self, index: int) -> None:
        self.placed.pop(index, None)
        self._io.submit(self.worker.remove, index)

    def clear(self) -> None:
        for slot in self.profile.slots:
            self.remove(slot.index)

    # ---- hot seats -----------------------------------------------------------
    def seat_entries(self, seat: int) -> list[CatalogEntry]:
        found = [self.catalog.by_key.get(k) for k in self.config.seats[seat]]
        return [] if None in found else found

    def assign_seat(self, seat: int, entries: list[CatalogEntry]) -> None:
        self.config.seats[seat] = [e.key for e in entries]
        self.save()

    def use_seat(self, seat: int, preferred: int | None = None) -> bool:
        entries = self.seat_entries(seat)
        if not entries:
            self.message(f"Hot seat {seat + 1} is empty.")
            return False
        return self.place_combo(entries, preferred)
