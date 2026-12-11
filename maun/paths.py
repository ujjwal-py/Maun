"""Per-user locations for settings and recordings.

Linux uses the XDG directories, Windows the native roaming/local AppData
directories. Settings and recordings from the old ``sonar-ai`` location are
migrated once into the new ``maun`` location so upgrades keep both.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

APP_NAME = "maun"
LEGACY_APP_NAME = "sonar-ai"

_migrated = False


def _home() -> Path:
    return Path.home()


def _base(kind: str, name: str) -> Path:
    if os.name == "nt":
        if kind == "config":
            base = os.environ.get("APPDATA")
            return (Path(base) if base else _home() / "AppData" / "Roaming") / name
        base = os.environ.get("LOCALAPPDATA")
        return (Path(base) if base else _home() / "AppData" / "Local") / name
    if kind == "config":
        base = os.environ.get("XDG_CONFIG_HOME")
        return (Path(base) if base else _home() / ".config") / name
    base = os.environ.get("XDG_DATA_HOME")
    return (Path(base) if base else _home() / ".local" / "share") / name


def _merge(old: Path, new: Path) -> None:
    """Move ``old`` to ``new`` when possible, otherwise copy missing files."""
    if not old.is_dir() or old.resolve() == new.resolve():
        return
    try:
        if not new.exists():
            new.parent.mkdir(parents=True, exist_ok=True)
            try:
                old.rename(new)
                return
            except OSError:
                pass
        new.mkdir(parents=True, exist_ok=True)
        for root, _dirs, files in os.walk(old):
            target = new / Path(root).relative_to(old)
            target.mkdir(parents=True, exist_ok=True)
            for name in files:
                destination = target / name
                if not destination.exists():
                    shutil.copy2(Path(root) / name, destination)
    except OSError:
        pass


def _migrate() -> None:
    global _migrated
    if _migrated:
        return
    _migrated = True
    for kind in ("config", "data"):
        _merge(_base(kind, LEGACY_APP_NAME), _base(kind, APP_NAME))


def config_dir() -> Path:
    _migrate()
    return _base("config", APP_NAME)


def data_dir() -> Path:
    _migrate()
    return _base("data", APP_NAME)
