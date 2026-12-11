"""PortAudio bridge subprocess used by the Windows backend.

The main engine treats audio as two blocking pipes carrying raw float32le
48 kHz mono. Linux gets those pipes from ``parec``/``pacat``; on Windows this
module provides the same shape with ``sounddevice`` (PortAudio):

    python -m sonar_ai.audio_bridge capture  --device 12
    python -m sonar_ai.audio_bridge playback --gain 0.7

Capture writes samples to stdout, playback reads them from stdin. The bridge
is deliberately tiny and stateless; starting or stopping it is the engine's
job.
"""

from __future__ import annotations

import argparse
import sys

import numpy as np
import sounddevice as sd

CHANNELS = 1
DTYPE = "float32"
BYTES_PER_SAMPLE = 4


def _extra_settings(device: int | None, direction: str):
    """Let WASAPI shared mode convert rate/format instead of failing."""
    try:
        if device is None:
            default = sd.default.device[0 if direction == "capture" else 1]
            info = sd.query_devices(default)
        else:
            info = sd.query_devices(device)
        hostapi = sd.query_hostapis(info["hostapi"])["name"]
        if hostapi == "Windows WASAPI":
            return sd.WasapiSettings(auto_convert=True)
    except Exception:
        pass
    return None


def _read_exact(stream, size: int) -> bytes | None:
    buffer = bytearray()
    while len(buffer) < size:
        chunk = stream.read(size - len(buffer))
        if not chunk:
            return None
        buffer.extend(chunk)
    return bytes(buffer)


def _capture(args) -> int:
    block = max(64, int(args.block))
    stream = sd.RawInputStream(
        samplerate=args.rate,
        channels=CHANNELS,
        dtype=DTYPE,
        blocksize=block,
        device=args.device,
        latency="low",
        extra_settings=_extra_settings(args.device, "capture"),
    )
    out = sys.stdout.buffer
    with stream:
        while True:
            data, _overflowed = stream.read(block)
            out.write(bytes(data))
    return 0


def _playback(args) -> int:
    block = max(64, int(args.block))
    stream = sd.RawOutputStream(
        samplerate=args.rate,
        channels=CHANNELS,
        dtype=DTYPE,
        blocksize=block,
        device=args.device,
        latency="low",
        extra_settings=_extra_settings(args.device, "playback"),
    )
    stdin = sys.stdin.buffer
    gain = float(args.gain)
    chunk_bytes = block * BYTES_PER_SAMPLE
    with stream:
        while True:
            chunk = _read_exact(stdin, chunk_bytes)
            if chunk is None:
                break
            if gain != 1.0:
                samples = np.frombuffer(chunk, dtype="<f4") * np.float32(gain)
                chunk = samples.astype("<f4", copy=False).tobytes()
            stream.write(chunk)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sonar-audio-bridge")
    parser.add_argument("mode", choices=("capture", "playback"))
    parser.add_argument("--device", type=int, default=None, help="PortAudio device index")
    parser.add_argument("--rate", type=int, default=48000)
    parser.add_argument("--block", type=int, default=512)
    parser.add_argument("--gain", type=float, default=1.0)
    args = parser.parse_args(argv)

    try:
        if args.mode == "capture":
            return _capture(args)
        return _playback(args)
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        print(f"audio bridge: {exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
