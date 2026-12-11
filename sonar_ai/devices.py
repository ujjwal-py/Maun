"""Platform audio API used by the engine, self-test and web UI.

All PipeWire/PulseAudio specifics live in :mod:`sonar_ai.backends.pulse` and
all Windows/PortAudio specifics live in :mod:`sonar_ai.backends.windows`.
Callers only see this module, so the rest of the app works the same way on
both platforms.
"""

from __future__ import annotations

from . import backends
from .backends import AudioError, StreamCommand, VirtualOutput

_backend: backends.AudioBackend | None = None


def backend() -> backends.AudioBackend:
    global _backend
    if _backend is None:
        _backend = backends.create_backend()
    return _backend


# ------------------------------------------------------------------ platform


def audio_platform() -> str:
    return backend().name


def platform_label() -> str:
    return backend().label


def can_set_default_source() -> bool:
    return backend().can_set_default_source


def needs_virtual_cable() -> bool:
    return backend().needs_virtual_cable


def setup_hint() -> str:
    return backend().setup_hint


def describe() -> dict[str, object]:
    return backend().describe()


# ------------------------------------------------------------------- devices


def list_sources() -> list[dict[str, object]]:
    return backend().list_sources()


def list_virtual_outputs() -> list[VirtualOutput]:
    return backend().list_virtual_outputs()


def select_virtual_output(name: str | None = None) -> None:
    backend().select_virtual_output(name)


def virtual_output() -> str | None:
    return backend().virtual_output()


def virtual_source() -> str | None:
    return backend().virtual_source()


def virtual_source_label() -> str:
    return backend().virtual_source_label()


def virtual_source_present() -> bool:
    return backend().virtual_source_present()


def source_exists(name: str | None = None) -> bool:
    return backend().source_exists(name)


def default_source() -> str | None:
    return backend().default_source()


def default_sink() -> str | None:
    return backend().default_sink()


def set_default_source(name: str) -> None:
    backend().set_default_source(name)


def monitor_target() -> str | None:
    return backend().monitor_target()


def prepare_source(device: str) -> None:
    backend().prepare_source(device)


def refresh() -> None:
    backend().refresh()


# ------------------------------------------------------------- virtual audio


def ensure_virtual_output() -> None:
    backend().ensure_virtual_output()


def remove_virtual_output() -> None:
    backend().remove_virtual_output()


# ----------------------------------------------------------------- streaming


def capture_command(device: str, latency_ms: int) -> StreamCommand:
    return backend().capture_command(device, latency_ms)


def playback_command(
    target: str | None,
    latency_ms: int,
    gain: float = 1.0,
) -> StreamCommand:
    return backend().playback_command(target, latency_ms, gain)
