"""Platform audio backend interface.

The rest of the app talks to one of these objects through ``sonar_ai.devices``.
A backend owns four things:

* listing capture devices,
* providing the virtual microphone that other applications record from,
* turning a device name into a capture/playback subprocess command, and
* platform-specific default-device handling.

The engine keeps its blocking ``read()`` / ``write()`` model for both
platforms: Linux uses ``parec``/``pacat`` pipes, Windows uses a small
PortAudio bridge subprocess with the same raw float32le 48 kHz mono format.
"""

from __future__ import annotations

from dataclasses import dataclass


class AudioError(RuntimeError):
    """Raised when the platform audio layer cannot do what was asked."""


@dataclass(frozen=True)
class StreamCommand:
    """A subprocess that speaks raw float32le 48 kHz mono on stdin/stdout."""

    argv: list[str]
    cwd: str | None = None


@dataclass(frozen=True)
class VirtualOutput:
    """A playback endpoint that feeds a virtual recording endpoint."""

    name: str
    description: str
    source: str | None = None


class AudioBackend:
    #: short identifier used in the UI and logs
    name = "unknown"
    #: human readable platform name
    label = "Unknown"
    #: whether the OS lets an app choose the system default input
    can_set_default_source = False
    #: whether this backend creates the virtual device itself
    can_create_virtual_output = False
    #: whether a third-party virtual cable is required
    needs_virtual_cable = False
    #: shown in the UI when the virtual microphone is unavailable
    setup_hint = ""

    # ---------------------------------------------------------------- devices

    def list_sources(self) -> list[dict[str, object]]:
        raise NotImplementedError

    def list_virtual_outputs(self) -> list[VirtualOutput]:
        return []

    def select_virtual_output(self, name: str | None = None) -> None:
        """Choose (and persist in memory) the virtual output to use."""

    def virtual_output(self) -> str | None:
        """Playback target the engine writes cleaned audio to."""
        return None

    def virtual_source(self) -> str | None:
        """Capture device other applications should record from."""
        return None

    def virtual_source_label(self) -> str:
        return self.virtual_source() or "not detected"

    def virtual_source_present(self) -> bool:
        source = self.virtual_source()
        return bool(source) and self.source_exists(source)

    def source_exists(self, name: str | None = None) -> bool:
        raise NotImplementedError

    def default_source(self) -> str | None:
        return None

    def default_sink(self) -> str | None:
        return None

    def set_default_source(self, name: str) -> None:
        raise AudioError("This platform does not let Sonar AI change the default input.")

    def monitor_target(self) -> str | None:
        """Playback target for self-test monitoring (None means OS default)."""
        return self.default_sink()

    def prepare_source(self, device: str) -> None:
        """Apply per-device settings before capturing (ports, mute state, ...)."""

    def refresh(self) -> None:
        """Drop cached device lists so hot-plugged hardware is visible."""

    # ----------------------------------------------------------- virtual audio

    def ensure_virtual_output(self) -> None:
        """Create or locate the virtual microphone before the engine starts."""

    def remove_virtual_output(self) -> None:
        """Undo :meth:`ensure_virtual_output`; safe to call more than once."""

    # -------------------------------------------------------------- streaming

    def capture_command(self, device: str, latency_ms: int) -> StreamCommand:
        raise NotImplementedError

    def playback_command(
        self,
        target: str | None,
        latency_ms: int,
        gain: float = 1.0,
    ) -> StreamCommand:
        raise NotImplementedError

    # ----------------------------------------------------------------- status

    def describe(self) -> dict[str, object]:
        return {
            "backend": self.name,
            "platform": self.label,
            "can_set_default_source": self.can_set_default_source,
            "needs_virtual_cable": self.needs_virtual_cable,
            "setup_hint": self.setup_hint,
        }
