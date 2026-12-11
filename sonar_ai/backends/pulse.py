"""PipeWire / PulseAudio backend (Linux).

Virtual audio is created with ``module-null-sink`` plus
``module-remap-source``. Capture and playback go through ``parec``/``pacat``,
which keeps the engine's blocking pipe model unchanged.
"""

from __future__ import annotations

import subprocess

from .base import AudioBackend, AudioError, StreamCommand

SINK_NAME = "SonarAI"
SOURCE_NAME = "SonarAI_Mic"
# module-null-sink / module-remap-source truncate unquoted property values at
# the first space (and quoting does not survive the argument parser), so the
# user-visible names must not contain spaces.
SINK_DESCRIPTION = "SonarAI-Output"
SOURCE_DESCRIPTION = "SonarAI-Microphone"

# WirePlumber's "linking.follow-default-target" (enabled by default for
# PulseAudio compatibility) moves a stream when the default source/sink changes
# if the stream was started on the node that used to be the default. Without
# this property, pressing "Set as default" would move the engine's own capture
# stream from the physical microphone to SonarAI_Mic, creating a self-capture
# loop and silence. node.dont-reconnect pins the stream to its target; if the
# target disappears the stream ends and the engine reports it.
PIN_STREAM_ARGS = ("--property=node.dont-reconnect=true",)


def _pactl(*args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            ["pactl", *args],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except FileNotFoundError as exc:  # pragma: no cover - environment dependent
        raise AudioError("pactl was not found. Is PipeWire/PulseAudio installed?") from exc


def _check(result: subprocess.CompletedProcess, what: str) -> str:
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise AudioError(f"{what} failed: {detail or 'unknown error'}")
    return result.stdout.strip()


def get_real_sink() -> str | None:
    """Find a real physical playback sink (excluding SonarAI and virtual null sinks)."""
    # 1. Check current default sink
    try:
        cur = _check(_pactl("get-default-sink"), "Reading default sink")
        if cur and cur != SINK_NAME and not cur.startswith("null") and not cur.endswith(".monitor"):
            return cur
    except Exception:
        pass

    # 2. Find any non-virtual sink in sink list
    try:
        out = _check(_pactl("list", "short", "sinks"), "Listing audio sinks")
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                name = parts[1]
                if name != SINK_NAME and not name.startswith("null") and not name.endswith(".monitor"):
                    return name
    except Exception:
        pass
    return None


def get_real_source() -> str | None:
    """Find a real physical recording source (excluding SonarAI_Mic and monitors)."""
    try:
        cur = _check(_pactl("get-default-source"), "Reading default source")
        if cur and cur != SOURCE_NAME and not cur.endswith(".monitor"):
            return cur
    except Exception:
        pass
    try:
        out = _check(_pactl("list", "short", "sources"), "Listing audio sources")
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                name = parts[1]
                if name != SOURCE_NAME and not name.endswith(".monitor"):
                    return name
    except Exception:
        pass
    return None


def set_default_sink(name: str) -> None:
    _check(_pactl("set-default-sink", name), "Setting the default sink")


def restore_default_sink(target_sink: str | None = None) -> None:
    """Ensure the system default sink is pointing to real physical output, never SonarAI."""
    sink = target_sink or get_real_sink()
    if not sink:
        return
    try:
        cur = _check(_pactl("get-default-sink"), "Reading default sink")
    except Exception:
        cur = None
    if cur == SINK_NAME or cur is None:
        try:
            _pactl("set-default-sink", sink)
        except Exception:
            pass


def restore_default_source(target_source: str | None = None) -> None:
    """Ensure default source is restored if currently set to SonarAI_Mic."""
    source = target_source or get_real_source()
    if not source:
        return
    try:
        cur = _check(_pactl("get-default-source"), "Reading default source")
    except Exception:
        cur = None
    if cur == SOURCE_NAME or cur is None:
        try:
            _pactl("set-default-source", source)
        except Exception:
            pass


def set_source_port(name: str, port: str) -> None:
    _pactl("set-source-port", name, port)


def unmute_source(name: str) -> None:
    _pactl("set-source-mute", name, "0")


def _modules() -> list[tuple[str, str, str]]:
    out = _check(_pactl("list", "short", "modules"), "Listing audio modules")
    modules = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) >= 3:
            modules.append((parts[0], parts[1], parts[2]))
    return modules


def remove_virtual_devices() -> None:
    real_sink = get_real_sink()
    real_source = get_real_source()
    for module_id, name, args in _modules():
        if name == "module-null-sink" and f"sink_name={SINK_NAME}" in args:
            _pactl("unload-module", module_id)
        elif name == "module-remap-source" and f"source_name={SOURCE_NAME}" in args:
            _pactl("unload-module", module_id)
    restore_default_sink(real_sink)
    restore_default_source(real_source)


def create_virtual_devices() -> tuple[str, str]:
    """(Re)create the null sink and its remapped microphone source."""
    orig_sink = get_real_sink()
    remove_virtual_devices()

    # priority.session=0 and priority.driver=0 prevent PipeWire/WirePlumber
    # from switching the user's default output device (headphones/speakers)
    # to this null sink.
    sink_props = (
        f"device.description={SINK_DESCRIPTION} "
        "priority.session=0 "
        "priority.driver=0 "
        "node.passive=true "
        "device.intended-roles=virtual"
    )
    sink_id = _check(
        _pactl(
            "load-module",
            "module-null-sink",
            f"sink_name={SINK_NAME}",
            f"sink_properties={sink_props}",
            "format=float32le",
            "rate=48000",
            "channels=1",
            "channel_map=mono",
        ),
        "Creating the SonarAI virtual sink",
    )

    # This string is parsed by pipewire-pulse's module argument parser, which
    # ends an unquoted value at the first space, so only one space-free entry
    # can live here. node.virtual=false is passed as its own module argument
    # below instead; module-remap-source forwards unknown arguments to the
    # loopback module, which copies node.virtual to the created source node.
    #
    # pipewire-pulse only reports the PulseAudio HARDWARE flag for nodes whose
    # node.virtual property is false/absent. KDE (plasma-pa / PulseAudioQt)
    # treats sources without that flag as virtual filters and hides them from
    # the Input tab, which is why the virtual microphone also needs
    # node.virtual=false.
    source_props = f"device.description={SOURCE_DESCRIPTION}"
    source_id = _check(
        _pactl(
            "load-module",
            "module-remap-source",
            f"master={SINK_NAME}.monitor",
            f"source_name={SOURCE_NAME}",
            f"source_properties={source_props}",
            "node.virtual=false",
            "channels=1",
            "channel_map=mono",
            "master_channel_map=mono",
        ),
        "Creating the SonarAI virtual microphone",
    )

    # A previously restored volume/mute state must not leave the virtual
    # microphone silent.
    _pactl("set-sink-mute", SINK_NAME, "0")
    _pactl("set-sink-volume", SINK_NAME, "100%")
    _pactl("set-source-mute", SOURCE_NAME, "0")
    _pactl("set-source-volume", SOURCE_NAME, "100%")

    # If the system auto-switched default sink to SonarAI, immediately
    # restore it to the physical headphones/speakers.
    restore_default_sink(orig_sink)
    return sink_id, source_id


def list_sources() -> list[dict[str, object]]:
    """Return capture devices (and ports, e.g. Headset Mic) suitable for the denoiser."""
    out = _check(_pactl("list", "sources"), "Listing audio sources")
    default = _check(_pactl("get-default-source"), "Reading default source")

    sources: list[dict[str, object]] = []
    current: dict[str, object] | None = None
    in_ports = False

    for raw in out.splitlines():
        line = raw.strip()
        if line.startswith("Source #"):
            if current and "name" in current:
                sources.append(current)
            current = {"ports": []}
            in_ports = False
        elif current is not None:
            if line.startswith("Name:"):
                current["name"] = line.split(":", 1)[1].strip()
            elif line.startswith("Description:"):
                current["description"] = line.split(":", 1)[1].strip()
            elif line.startswith("Active Port:"):
                current["active_port"] = line.split(":", 1)[1].strip()
                in_ports = False
            elif line.startswith("Ports:"):
                in_ports = True
            elif in_ports:
                if ":" in line:
                    port_id, port_desc = line.split(":", 1)
                    port_id = port_id.strip()
                    desc = port_desc.split("(", 1)[0].strip() if "(" in port_desc else port_desc.strip()
                    ports_list = current.get("ports")
                    if isinstance(ports_list, list):
                        ports_list.append({"id": port_id, "description": desc})
                else:
                    in_ports = False

    if current and "name" in current:
        sources.append(current)

    result = []
    for source in sources:
        name = str(source.get("name", ""))
        if not name or name == SOURCE_NAME or name.endswith(".monitor"):
            continue
        desc = str(source.get("description", name))
        ports = source.get("ports")
        active_port = source.get("active_port")

        if isinstance(ports, list) and len(ports) > 1:
            for port in ports:
                port_id = port["id"]
                port_desc = port["description"]
                is_active = (port_id == active_port)
                result.append(
                    {
                        "name": f"{name}:{port_id}",
                        "base_device": name,
                        "port": port_id,
                        "description": f"{desc} ({port_desc})",
                        "default": (name == default and is_active),
                    }
                )
        else:
            result.append(
                {
                    "name": name,
                    "base_device": name,
                    "port": None,
                    "description": desc,
                    "default": name == default,
                }
            )
    return result


def default_source() -> str:
    return _check(_pactl("get-default-source"), "Reading default source")


def default_sink() -> str:
    return _check(_pactl("get-default-sink"), "Reading default sink")


def set_default_source(name: str) -> None:
    _check(_pactl("set-default-source", name), "Setting the default source")


def source_exists(name: str = SOURCE_NAME) -> bool:
    target = name.partition(":")[0]
    out = _check(_pactl("list", "short", "sources"), "Listing audio sources")
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[1] == target:
            return True
    return False


class PulseBackend(AudioBackend):
    name = "pulse"
    label = "PipeWire / PulseAudio"
    can_set_default_source = True
    can_create_virtual_output = True
    setup_hint = ""

    # ------------------------------------------------------------------ info

    def list_sources(self) -> list[dict[str, object]]:
        return list_sources()

    def virtual_output(self) -> str:
        return SINK_NAME

    def virtual_source(self) -> str:
        return SOURCE_NAME

    def virtual_source_label(self) -> str:
        return SOURCE_NAME

    def source_exists(self, name: str | None = None) -> bool:
        return source_exists(name or SOURCE_NAME)

    def default_source(self) -> str | None:
        try:
            return default_source()
        except AudioError:
            return None

    def default_sink(self) -> str | None:
        try:
            return default_sink()
        except AudioError:
            return None

    def set_default_source(self, name: str) -> None:
        set_default_source(name)

    def monitor_target(self) -> str | None:
        sink = get_real_sink()
        if not sink:
            raise AudioError("No output device is available for monitoring.")
        return sink

    def prepare_source(self, device: str) -> None:
        base_device, _, port = device.partition(":")
        if port:
            set_source_port(base_device, port)
        unmute_source(base_device)

    # --------------------------------------------------------- virtual audio

    def ensure_virtual_output(self) -> None:
        create_virtual_devices()

    def remove_virtual_output(self) -> None:
        remove_virtual_devices()

    # ------------------------------------------------------------- streaming

    def capture_command(self, device: str, latency_ms: int) -> StreamCommand:
        base_device, _, _ = device.partition(":")
        return StreamCommand(
            [
                "parec",
                f"--device={base_device}",
                "--format=float32le",
                "--rate=48000",
                "--channels=1",
                "--raw",
                f"--latency-msec={latency_ms}",
                *PIN_STREAM_ARGS,
            ]
        )

    def playback_command(
        self,
        target: str | None,
        latency_ms: int,
        gain: float = 1.0,
    ) -> StreamCommand:
        volume = max(0, min(65536, int(round(gain * 65536))))
        return StreamCommand(
            [
                "pacat",
                f"--device={target or SINK_NAME}",
                "--format=float32le",
                "--rate=48000",
                "--channels=1",
                "--raw",
                f"--latency-msec={latency_ms}",
                f"--volume={volume}",
                *PIN_STREAM_ARGS,
            ]
        )


def backend() -> PulseBackend:
    return PulseBackend()
