"""Small local web UI and JSON API."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote

from . import config as config_module
from . import devices, effects
from .engine import Engine
from .selftest import SelfTest, delete_recording, recording_path

STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_BODY = 64 * 1024


class Handler(BaseHTTPRequestHandler):
    engine: Engine
    settings: dict[str, object]
    tools: SelfTest
    server_version = "SonarAI/1.0"

    # ---------------------------------------------------------------- helpers

    def log_message(self, fmt: str, *args) -> None:  # noqa: D401
        return

    def _send(self, body: bytes, content_type: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, payload: dict[str, object], status: int = 200) -> None:
        self._send(
            json.dumps(payload).encode("utf-8"),
            "application/json; charset=utf-8",
            status,
        )

    def _send_file(self, path: Path, content_type: str, download: bool = False) -> None:
        try:
            size = path.stat().st_size
        except OSError:
            self._send(b"Not found", "text/plain; charset=utf-8", 404)
            return

        start, end, status = 0, size - 1, 200
        header = self.headers.get("Range") or ""
        if header.startswith("bytes="):
            spec = header[len("bytes=") :].split(",")[0].strip()
            first, _, last = spec.partition("-")
            try:
                if first:
                    start = int(first)
                    if last:
                        end = min(int(last), size - 1)
                elif last:
                    start = max(size - int(last), 0)
            except ValueError:
                start, end = 0, size - 1
            if start >= size or start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            status = 206

        length = max(0, end - start + 1)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if download:
            self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
        self.end_headers()

        try:
            with path.open("rb") as handle:
                handle.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = handle.read(min(65_536, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _state(self) -> dict[str, object]:
        payload = self.engine.snapshot()
        virtual = devices.virtual_source()
        try:
            sources = devices.list_sources()
            present = devices.virtual_source_present()
            is_default = bool(
                virtual
                and devices.can_set_default_source()
                and devices.default_source() == virtual
            )
        except devices.AudioError as exc:
            sources = []
            present = False
            is_default = False
            payload["error"] = payload.get("error") or str(exc)

        virtual_outputs: list[dict[str, str]] = []
        try:
            virtual_outputs = [
                {"name": item.name, "description": item.description}
                for item in devices.list_virtual_outputs()
            ]
        except devices.AudioError:
            pass

        label = devices.virtual_source_label()
        if not devices.virtual_source():
            hint = devices.setup_hint() or "The virtual microphone is not available."
        elif devices.can_set_default_source():
            hint = (
                f"Pick {label} in Discord, Zoom, OBS, Steam or any other "
                "application."
            )
        else:
            hint = (
                f"In Discord, Zoom, OBS, Steam or any other application choose "
                f"{label} as the microphone. Windows does not let Sonar AI "
                "change the system default input."
            )

        payload.update(
            {
                "devices": sources,
                "virtual_mic": label,
                "virtual_mic_present": present,
                "virtual_mic_hint": hint,
                "is_default_source": is_default,
                "can_set_default_source": devices.can_set_default_source(),
                "needs_virtual_cable": devices.needs_virtual_cable(),
                "setup_hint": devices.setup_hint(),
                "platform": devices.platform_label(),
                "backend": devices.audio_platform(),
                "virtual_outputs": virtual_outputs,
                "virtual_output": devices.virtual_output(),
                "model": "R-Vox DNZxDRV 4.0.0 (DeepVQE-S)",
                "sample_rate": 48000,
                "effects": effects.MODES,
            }
        )
        payload["tools"] = self.tools.snapshot()
        return payload

    def _read_json(self) -> dict[str, object]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    # ------------------------------------------------------------------ routes

    def do_GET(self) -> None:  # noqa: N802
        path, _, query = self.path.partition("?")
        if path in ("/", "/index.html"):
            try:
                html = (STATIC_DIR / "index.html").read_bytes()
            except OSError:
                self._send(b"UI not found", "text/plain; charset=utf-8", 500)
                return
            self._send(html, "text/html; charset=utf-8")
        elif path == "/api/state":
            self._json(self._state())
        elif path.startswith("/recordings/"):
            name = unquote(path[len("/recordings/") :])
            target = recording_path(name)
            if target is None:
                self._send(b"Not found", "text/plain; charset=utf-8", 404)
                return
            download = parse_qs(query).get("download", ["0"])[0] not in ("", "0")
            self._send_file(target, "audio/wav", download)
        elif path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
        else:
            self._send(b"Not found", "text/plain; charset=utf-8", 404)

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        data = self._read_json()

        try:
            if path == "/api/config":
                enabled = data.get("enabled")
                wet = data.get("wet")
                device = data.get("device")
                effect = data.get("effect")
                effect_amount = data.get("effect_amount")
                virtual_output = data.get("virtual_output")

                if isinstance(enabled, bool):
                    self.engine.configure(enabled=enabled)
                    self.settings["enabled"] = enabled
                if isinstance(wet, (int, float)):
                    value = min(1.0, max(0.0, float(wet)))
                    self.engine.configure(wet=value)
                    self.settings["wet"] = value
                if isinstance(effect, str):
                    if effect not in effects.MODES:
                        self._json({"error": f"Unknown effect: {effect}"}, 400)
                        return
                    self.engine.configure(effect=effect)
                    self.settings["effect"] = effect
                if isinstance(effect_amount, (int, float)):
                    value = min(1.0, max(0.0, float(effect_amount)))
                    self.engine.configure(effect_amount=value)
                    self.settings["effect_amount"] = value
                if isinstance(virtual_output, str) and virtual_output:
                    options = {
                        item.name for item in devices.list_virtual_outputs()
                    }
                    if virtual_output not in options:
                        self._json(
                            {"error": f"Unknown virtual output: {virtual_output}"},
                            400,
                        )
                        return
                    devices.select_virtual_output(virtual_output)
                    self.settings["virtual_output"] = virtual_output
                    if self.engine.device:
                        self.engine.start(self.engine.device)
                if isinstance(device, str) and device:
                    names = {item["name"] for item in devices.list_sources()}
                    if device not in names:
                        self._json({"error": f"Unknown input device: {device}"}, 400)
                        return
                    self.engine.configure(device=device)
                    self.settings["device"] = device
                config_module.save(self.settings)
                self._json(self._state())

            elif path == "/api/default-source":
                if not devices.can_set_default_source():
                    self._json(
                        {
                            "error": "This platform does not let Sonar AI change "
                            "the default input. Choose the virtual microphone in "
                            "your application instead."
                        },
                        400,
                    )
                    return
                source = devices.virtual_source()
                if not source:
                    raise devices.AudioError(
                        "The virtual microphone is not available."
                    )
                devices.set_default_source(source)
                self._json(self._state())

            elif path == "/api/restart":
                devices.refresh()
                if not devices.virtual_source_present():
                    devices.ensure_virtual_output()
                sources = devices.list_sources()
                names = [item["name"] for item in sources]
                device = self.engine.device
                if not device or device not in names:
                    try:
                        system_default = devices.default_source()
                    except devices.AudioError:
                        system_default = None
                    if system_default in names:
                        device = system_default
                    elif names:
                        device = names[0]
                    else:
                        device = None
                if device:
                    self.engine.start(device)
                    self.settings["device"] = device
                    config_module.save(self.settings)
                self._json(self._state())

            elif path == "/api/monitor":
                enabled = data.get("enabled")
                if enabled is True:
                    self.tools.start_monitor()
                elif enabled is False:
                    self.tools.stop_monitor()
                self._json(self._state())

            elif path == "/api/record":
                action = data.get("action")
                if action == "start":
                    source = data.get("source", "clean")
                    self.tools.start_recording(source if isinstance(source, str) else "clean")
                elif action == "stop":
                    self.tools.stop_recording()
                else:
                    self._json({"error": "Use action 'start' or 'stop'."}, 400)
                    return
                self._json(self._state())

            elif path == "/api/recordings/delete":
                name = data.get("name")
                if not isinstance(name, str) or not delete_recording(name):
                    self._json({"error": "Recording not found."}, 404)
                    return
                self._json(self._state())

            else:
                self._send(b"Not found", "text/plain; charset=utf-8", 404)
        except devices.AudioError as exc:
            self._json({"error": str(exc)}, 500)
        except RuntimeError as exc:
            self._json({"error": str(exc)}, 409)


def make_server(
    port: int,
    engine: Engine,
    settings: dict[str, object],
    tools: SelfTest,
) -> ThreadingHTTPServer:
    handler = type(
        "BoundHandler",
        (Handler,),
        {"engine": engine, "settings": settings, "tools": tools},
    )
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.daemon_threads = True
    return server


def serve(server: ThreadingHTTPServer) -> None:
    server.serve_forever(poll_interval=0.25)


def shutdown(server: ThreadingHTTPServer) -> None:
    threading.Thread(target=server.shutdown, daemon=True).start()
