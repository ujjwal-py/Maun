"""Per-user locations for settings and recordings.

Linux keeps the existing XDG paths so upgrades do not move anything. Windows
uses the native roaming/local AppData directories.
"""

from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "sonar-ai"


def _home() -> Path:
    return Path.home()


def config_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("APPDATA")
        return (Path(base) if base else _home() / "AppData" / "Roaming") / APP_NAME
    base = os.environ.get("XDG_CONFIG_HOME")
    return (Path(base) if base else _home() / ".config") / APP_NAME


def data_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA")
        return (Path(base) if base else _home() / "AppData" / "Local") / APP_NAME
    base = os.environ.get("XDG_DATA_HOME")
    return (Path(base) if base else _home() / ".local" / "share") / APP_NAME
