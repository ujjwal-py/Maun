"""Audio backend selection and the app-wide convenience API."""

from __future__ import annotations

import sys

from .base import AudioBackend, AudioError, StreamCommand, VirtualOutput
from .pulse import PulseBackend
from .windows import WindowsBackend

__all__ = [
    "AudioBackend",
    "AudioError",
    "StreamCommand",
    "VirtualOutput",
    "create_backend",
]


def create_backend(platform: str | None = None) -> AudioBackend:
    if (platform or sys.platform) == "win32":
        return WindowsBackend()
    return PulseBackend()
