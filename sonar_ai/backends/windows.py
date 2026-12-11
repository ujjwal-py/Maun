"""Windows audio backend (PortAudio / WASAPI).

Windows does not let a normal Python process create a kernel-mode virtual
audio driver, so a third-party virtual cable is required. The backend locates
a known cable, plays the cleaned signal into the cable's *input* endpoint and
tells applications to record from its *output* endpoint.

Capture and playback use ``python -m sonar_ai.audio_bridge`` so the engine can
keep reading and writing raw float32le 48 kHz mono through pipes.
"""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from pathlib import Path

from .base import AudioBackend, AudioError, StreamCommand, VirtualOutput

_PROJECT_ROOT = Path(__file__).resolve().parents[2]

# PortAudio/WASAPI enumeration costs tens of milliseconds. The UI polls the
# state API roughly once a second and asks for sources, the virtual device and
# the cable list, so cache one enumeration briefly instead of repeating it.
_CACHE_TTL = 2.0
_cache: tuple[float, object, list["_Device"]] | None = None

# Host API preference when Windows exposes the same endpoint through several
# APIs (WASAPI, DirectSound, MME). WASAPI shared mode is the lowest latency.
_HOST_RANK = {
    "Windows WASAPI": 0,
    "Windows DirectSound": 1,
    "MME": 2,
}

_MEMME_MAPPERS = (
    "microsoft sound mapper",
    "primary sound capture driver",
    "primary sound driver",
)

SETUP_HINT = (
    "Install a virtual audio cable so other applications can see the cleaned "
    "microphone. VB-CABLE (free) is recommended: https://vb-audio.com/Cable/ . "
    "After installing it, restart Sonar AI."
)


@dataclass(frozen=True)
class _Device:
    index: int
    name: str
    hostapi: str
    inputs: int
    outputs: int


@dataclass(frozen=True)
class _CableFamily:
    brand: str
    outputs: tuple[str, ...]
    inputs: tuple[str, ...]


# Names verified against the virtual cables people commonly install.
_CABLES = (
    _CableFamily(
        "VB-CABLE",
        ("cable input", "vb-audio virtual cable"),
        ("cable output",),
    ),
    _CableFamily(
        "VoiceMeeter",
        ("voicemeeter input", "voicemeeter vaio", "voicemeeter aux"),
        (
            "voicemeeter output",
            "voicemeeter vaio output",
            "voicemeeter aux output",
        ),
    ),
    _CableFamily(
        "Scream",
        ("scream",),
        ("scream",),
    ),
    _CableFamily(
        "Virtual Audio Cable",
        ("virtual audio cable",),
        ("virtual audio cable",),
    ),
)

_VIRTUAL_WORDS = ("cable", "virtual", "scream", "voicemeeter")


def _load_sounddevice():
    try:
        import sounddevice as sd
    except Exception as exc:  # pragma: no cover - Windows only
        raise AudioError(
            "The 'sounddevice' package is not installed. Run setup.bat again, "
            "or install it with: pip install sounddevice"
        ) from exc
    return sd


def _rank(hostapi: str) -> int:
    return _HOST_RANK.get(hostapi, 9)


def _is_mapper(name: str) -> bool:
    lowered = name.lower()
    return any(lowered.startswith(item) for item in _MEMME_MAPPERS)


def _dedupe(devices: list[_Device], direction: str) -> list[_Device]:
    """Keep one entry per endpoint name, preferring WASAPI over MME."""
    channel_attr = "inputs" if direction == "input" else "outputs"
    best: dict[str, _Device] = {}
    order: list[str] = []
    for device in devices:
        if getattr(device, channel_attr) < 1 or _is_mapper(device.name):
            continue
        key = device.name.lower()
        current = best.get(key)
        if current is None:
            best[key] = device
            order.append(key)
        elif _rank(device.hostapi) < _rank(current.hostapi):
            best[key] = device
    return [best[key] for key in order]


def _matches_family(name: str, family: _CableFamily, side: str) -> bool:
    lowered = name.lower()
    patterns = family.outputs if side == "output" else family.inputs
    return any(pattern in lowered for pattern in patterns)


def _brand_for(name: str) -> str | None:
    for family in _CABLES:
        if _matches_family(name, family, "output") or _matches_family(
            name, family, "input"
        ):
            return family.brand
    return None


def _pair_for(output: _Device, inputs: list[_Device]) -> _Device | None:
    """Find the recording endpoint that belongs to a playback endpoint."""
    name = output.name.lower()

    # Virtual Audio Cable exposes the same name in both directions.
    for device in inputs:
        if device.name.lower() == name:
            return device

    # VB-CABLE: "CABLE Input" <-> "CABLE Output".
    swapped = name.replace("input", "output")
    for device in inputs:
        if device.name.lower() == swapped:
            return device

    # Brand matching for VoiceMeeter / Scream / other line-based cables.
    for family in _CABLES:
        if _matches_family(output.name, family, "output"):
            for device in inputs:
                if _matches_family(device.name, family, "input"):
                    return device
    return None


def _is_virtual(output: _Device, source: _Device | None) -> bool:
    if source is None:
        return False
    if _brand_for(output.name) or _brand_for(source.name):
        return True
    lowered = output.name.lower()
    return any(word in lowered for word in _VIRTUAL_WORDS)


def _query() -> tuple[object, list[_Device]]:
    global _cache
    now = time.monotonic()
    if _cache is not None and now - _cache[0] < _CACHE_TTL:
        return _cache[1], _cache[2]

    sd = _load_sounddevice()
    try:
        apis = sd.query_hostapis()
        devices = []
        for index, info in enumerate(sd.query_devices()):
            hostapi = str(apis[info["hostapi"]]["name"])
            devices.append(
                _Device(
                    index=index,
                    name=str(info["name"]).strip(),
                    hostapi=hostapi,
                    inputs=int(info["max_input_channels"]),
                    outputs=int(info["max_output_channels"]),
                )
            )
    except Exception as exc:
        raise AudioError(f"Could not read the Windows audio devices: {exc}") from exc
    _cache = (now, sd, devices)
    return sd, devices


def clear_device_cache() -> None:
    global _cache
    _cache = None


def _default_names(sd, devices: list[_Device]) -> tuple[str | None, str | None]:
    try:
        default_in, default_out = sd.default.device
    except Exception:
        return None, None
    by_index = {device.index: device.name for device in devices}
    return by_index.get(default_in), by_index.get(default_out)


class WindowsBackend(AudioBackend):
    name = "wasapi"
    label = "Windows (WASAPI)"
    can_set_default_source = False
    can_create_virtual_output = False
    needs_virtual_cable = True
    setup_hint = SETUP_HINT

    def __init__(self) -> None:
        self._selected: VirtualOutput | None = None
        self._requested: str | None = None

    # ------------------------------------------------------------------ info

    def list_sources(self) -> list[dict[str, object]]:
        sd, devices = _query()
        inputs = _dedupe(devices, "input")
        default_name, _ = _default_names(sd, devices)

        # Hide the recording side of a cable: capturing it while the engine
        # plays into the same cable would create a feedback loop.
        cable_sources = {
            option.source.lower()
            for option in self.list_virtual_outputs()
            if option.source
        }

        result: list[dict[str, object]] = []
        for device in inputs:
            if device.name.lower() in cable_sources:
                continue
            result.append(
                {
                    "name": device.name,
                    "base_device": device.name,
                    "port": None,
                    "description": f"{device.name} ({device.hostapi})",
                    "default": device.name == default_name,
                }
            )
        return result

    def list_virtual_outputs(self) -> list[VirtualOutput]:
        _, devices = _query()
        outputs = _dedupe(devices, "output")
        inputs = _dedupe(devices, "input")
        result: list[VirtualOutput] = []
        seen: set[str] = set()
        for output in outputs:
            source = _pair_for(output, inputs)
            if not _is_virtual(output, source):
                continue
            brand = _brand_for(output.name) or _brand_for(source.name) or "Virtual cable"
            key = output.name.lower()
            if key in seen:
                continue
            seen.add(key)
            result.append(
                VirtualOutput(
                    name=output.name,
                    description=f"{brand} — {output.name} → {source.name}",
                    source=source.name,
                )
            )
        return result

    def select_virtual_output(self, name: str | None = None) -> None:
        if isinstance(name, str) and name:
            self._requested = name
        options = self.list_virtual_outputs()
        if not options:
            raise AudioError(self.setup_hint)

        chosen = None
        if self._requested:
            wanted = self._requested.lower()
            for option in options:
                if option.name.lower() == wanted:
                    chosen = option
                    break
            if chosen is None:
                for option in options:
                    if wanted in option.name.lower():
                        chosen = option
                        break
        self._selected = chosen or options[0]

    def virtual_output(self) -> str | None:
        if self._selected is None:
            return None
        _, devices = _query()
        names = {device.name.lower() for device in _dedupe(devices, "output")}
        name = self._selected.name
        return name if name.lower() in names else None

    def virtual_source(self) -> str | None:
        if self._selected is None or not self._selected.source:
            return None
        _, devices = _query()
        names = {device.name.lower() for device in _dedupe(devices, "input")}
        source = self._selected.source
        return source if source.lower() in names else None

    def virtual_source_label(self) -> str:
        return self.virtual_source() or "No virtual cable detected"

    def source_exists(self, name: str | None = None) -> bool:
        _, devices = _query()
        inputs = _dedupe(devices, "input")
        if name is None:
            source = self.virtual_source()
            if not source:
                return False
            name = source
        wanted = name.lower()
        return any(device.name.lower() == wanted for device in inputs)

    def default_source(self) -> str | None:
        sd, devices = _query()
        return _default_names(sd, devices)[0]

    def default_sink(self) -> str | None:
        sd, devices = _query()
        return _default_names(sd, devices)[1]

    def monitor_target(self) -> str | None:
        # Prefer a real speaker/headphone endpoint. Falling back to None asks
        # PortAudio for the OS default, which is normally the same thing.
        _, devices = _query()
        for output in _dedupe(devices, "output"):
            if _brand_for(output.name) is None:
                return output.name
        return None

    def prepare_source(self, device: str) -> None:
        return

    def refresh(self) -> None:
        clear_device_cache()

    # --------------------------------------------------------- virtual audio

    def ensure_virtual_output(self) -> None:
        self.select_virtual_output(self._requested)

    def remove_virtual_output(self) -> None:
        # The cable is installed by the user and must stay available.
        return

    # ------------------------------------------------------------- streaming

    def _index_for(self, name: str, direction: str) -> int:
        _, devices = _query()
        candidates = _dedupe(devices, direction)
        wanted = name.lower()
        for device in candidates:
            if device.name.lower() == wanted:
                return device.index
        for device in candidates:
            if wanted in device.name.lower():
                return device.index
        raise AudioError(f"Audio device not found: {name}")

    def _bridge(self, *args: str, device: int | None = None) -> StreamCommand:
        argv = [sys.executable, "-u", "-m", "sonar_ai.audio_bridge", *args]
        if device is not None:
            argv.extend(["--device", str(device)])
        return StreamCommand(argv, cwd=str(_PROJECT_ROOT))

    def capture_command(self, device: str, latency_ms: int) -> StreamCommand:
        index = self._index_for(device, "input")
        return self._bridge(
            "capture",
            "--rate",
            "48000",
            "--block",
            "512",
            device=index,
        )

    def playback_command(
        self,
        target: str | None,
        latency_ms: int,
        gain: float = 1.0,
    ) -> StreamCommand:
        index = self._index_for(target, "output") if target else None
        return self._bridge(
            "playback",
            "--rate",
            "48000",
            "--block",
            "512",
            "--gain",
            f"{max(0.0, min(1.0, gain)):.4f}",
            device=index,
        )


def backend() -> WindowsBackend:
    return WindowsBackend()
