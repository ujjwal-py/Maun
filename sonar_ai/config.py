"""Persistent settings stored under the XDG config directory."""

from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULTS: dict[str, object] = {
    "device": None,
    "enabled": True,
    "wet": 1.0,
    "effect": "none",
    "effect_amount": 0.6,
    "port": 8765,
}


def config_path() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "sonar-ai" / "config.json"


def load() -> dict[str, object]:
    data = dict(DEFAULTS)
    path = config_path()
    try:
        with path.open("r", encoding="utf-8") as handle:
            stored = json.load(handle)
        if isinstance(stored, dict):
            data.update({key: stored[key] for key in DEFAULTS if key in stored})
    except (OSError, ValueError):
        pass
    return data


def save(data: dict[str, object]) -> None:
    path = config_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
    except OSError:
        pass
