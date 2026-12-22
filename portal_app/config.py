"""Settings and folders. Everything lives in %LOCALAPPDATA%\\SkyPortal
(override with the SKYPORTAL_HOME environment variable)."""
from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)
SEATS = 5


def home_dir() -> Path:
    override = os.environ.get("SKYPORTAL_HOME")
    if override:
        return Path(override)
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "SkyPortal"


@dataclass
class Config:
    profile: str = "ssa"
    seats: list = field(default_factory=lambda: [[] for _ in range(SEATS)])  # catalog keys
    seat_hotkeys: list = field(default_factory=lambda: ["1", "2", "3", "4", "5"])
    remove_hotkey: str = "0"
    hotkeys_everywhere: bool = False  # False: only while Xenia is in front
    auto_connect: bool = False
    status_ms: float = 4.0  # least time between idle status frames
    driver_offered: bool = False

    @classmethod
    def load(cls, path: Path) -> "Config":
        cfg = cls()
        if not path.exists():
            return cfg
        try:
            data = json.loads(path.read_text("utf-8"))
            for name, default in asdict(cfg).items():
                value = data.get(name, default)
                if type(value) is type(default):
                    setattr(cfg, name, value)
        except (OSError, ValueError, AttributeError) as e:
            log.warning("settings unreadable, using defaults: %s", e)
            path.replace(path.with_suffix(".bad.json"))
            return cls()
        cfg.status_ms = min(max(cfg.status_ms, 1.0), 50.0)
        cfg.seats = [s if isinstance(s, list) else [] for s in cfg.seats]
        cfg.seats = (cfg.seats + [[] for _ in range(SEATS)])[:SEATS]
        cfg.seat_hotkeys = ([str(k) for k in cfg.seat_hotkeys] + [""] * SEATS)[:SEATS]
        return cfg

    def save(self, path: Path) -> None:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=1), "utf-8")
        os.replace(tmp, path)
