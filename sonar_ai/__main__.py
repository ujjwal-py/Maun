"""Entry point: ``python -m sonar_ai``."""

from __future__ import annotations

import argparse
import signal
import sys
import threading
import time
import webbrowser
from pathlib import Path

from . import __version__, config as config_module, devices, effects
from .engine import Engine
from .selftest import SelfTest
from . import web

MODEL_PATH = Path(__file__).resolve().parent.parent / "models" / "rvox_clean.onnx"


def _pick_device(saved: object, sources: list[dict[str, object]]) -> str | None:
    names = [str(item["name"]) for item in sources]
    if isinstance(saved, str):
        if saved in names:
            return saved
        matches = [n for n in names if n.startswith(f"{saved}:")]
        if matches:
            headsets = [m for m in matches if "headset" in m.lower()]
            return headsets[0] if headsets else matches[0]
    try:
        system_default = devices.default_source()
    except devices.AudioError:
        system_default = None
    if system_default:
        if system_default in names:
            return system_default
        matches = [n for n in names if n.startswith(f"{system_default}:")]
        if matches:
            headsets = [m for m in matches if "headset" in m.lower()]
            return headsets[0] if headsets else matches[0]
    headsets = [n for n in names if "headset" in n.lower()]
    if headsets:
        return headsets[0]
    return names[0] if names else None


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(line_buffering=True)
        except Exception:
            pass

    parser = argparse.ArgumentParser(
        prog="sonar-ai",
        description="Local ClearCast-style noise cancellation for your microphone.",
    )
    parser.add_argument("--port", type=int, default=None, help="web UI port (default 8765)")
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser")
    parser.add_argument("--model", type=Path, default=MODEL_PATH, help="path to the ONNX model")
    args = parser.parse_args(argv)

    settings = config_module.load()
    port = args.port or int(settings.get("port") or 8765)

    if not args.model.exists():
        print(f"error: model not found at {args.model}", file=sys.stderr)
        return 1

    saved_output = settings.get("virtual_output")
    if isinstance(saved_output, str) and saved_output:
        try:
            devices.select_virtual_output(saved_output)
        except devices.AudioError:
            pass

    engine = Engine(args.model)
    tools = SelfTest(engine)

    try:
        server = web.make_server(port, engine, settings, tools)
    except OSError as exc:
        print(f"error: could not start the web UI on port {port}: {exc}", file=sys.stderr)
        return 1

    device_ready = True
    try:
        devices.ensure_virtual_output()
    except devices.AudioError as exc:
        device_ready = False
        engine.fail(str(exc))
        print(f"error: {exc}", file=sys.stderr)

    device = None
    if device_ready:
        try:
            sources = devices.list_sources()
        except devices.AudioError as exc:
            engine.fail(str(exc))
            print(f"error: {exc}", file=sys.stderr)
            sources = []
        device = _pick_device(settings.get("device"), sources)
        if device is None:
            engine.fail("No microphone was found. Connect one and press Restart.")
        else:
            engine.configure(enabled=bool(settings.get("enabled", True)))
            engine.configure(wet=float(settings.get("wet", 1.0)))
            engine.configure(effect=str(settings.get("effect", "none")))
            engine.configure(
                effect_amount=float(
                    settings.get("effect_amount", effects.DEFAULT_AMOUNT)
                )
            )
            engine.start(device)
            settings["device"] = device

    url = f"http://127.0.0.1:{port}"
    print()
    print(f"  Sonar AI {__version__}  —  local ClearCast-style noise cancellation")
    print(f"  UI           {url}")
    print(f"  Audio        {devices.platform_label()}")
    print(f"  Input mic    {device or 'none'}")
    print(f"  Virtual mic  {devices.virtual_source_label()}")
    print(f"  Model        {args.model.name}")
    print()

    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    thread = threading.Thread(target=web.serve, args=(server,), name="sonar-web", daemon=True)
    thread.start()

    stop = threading.Event()

    def _handle_signal(signum, frame):  # noqa: ARG001
        stop.set()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    try:
        while not stop.is_set():
            time.sleep(0.4)
    except KeyboardInterrupt:  # pragma: no cover - interactive use
        pass
    finally:
        try:
            server.shutdown()
        except Exception:
            pass
        tools.close()
        engine.stop()
        if device_ready:
            devices.remove_virtual_output()
        print("Stopped." if devices.needs_virtual_cable() else "Stopped. Virtual microphone removed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
