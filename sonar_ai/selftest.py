"""Self-test helpers: hear-yourself monitoring and WAV recording."""

from __future__ import annotations

import re
import subprocess
import threading
import time
import wave
from pathlib import Path

import numpy as np

from . import devices

SAMPLE_RATE = 48_000
MAX_RECORD_SECONDS = 10 * 60
MONITOR_VOLUME = int(0.7 * 65536)

_NAME_RE = re.compile(r"[A-Za-z0-9._-]+\.wav\Z")


def recordings_dir() -> Path:
    import os

    base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / "sonar-ai" / "recordings"


def _recordings() -> list[dict[str, object]]:
    directory = recordings_dir()
    if not directory.is_dir():
        return []
    entries = []
    for path in directory.glob("*.wav"):
        try:
            stat = path.stat()
        except OSError:
            continue
        entries.append((stat.st_mtime, path.name, stat.st_size))
    entries.sort(key=lambda item: item[0], reverse=True)
    return [
        {"name": name, "size": size, "modified": int(modified)}
        for modified, name, size in entries[:30]
    ]


def recording_path(name: str) -> Path | None:
    if not _NAME_RE.fullmatch(name):
        return None
    path = recordings_dir() / name
    return path if path.is_file() else None


def delete_recording(name: str) -> bool:
    path = recording_path(name)
    if path is None:
        return False
    try:
        path.unlink()
        return True
    except OSError:
        return False


def _monitor_sink() -> str:
    real = devices.get_real_sink()
    if real:
        return real
    raise RuntimeError("No output device is available for monitoring.")


def _write_all(stream, data) -> None:
    view = memoryview(data)
    while view:
        written = stream.write(view)
        if written is None:  # pragma: no cover - defensive
            raise BrokenPipeError
        view = view[written:]


class SelfTest:
    def __init__(self, engine) -> None:
        self.engine = engine
        self._lock = threading.RLock()

        self._mon_in = None
        self._mon_out = None
        self._mon_thread = None
        self._mon_stop = threading.Event()
        self._mon_error: str | None = None

        self._rec_proc = None
        self._rec_file = None
        self._rec_raw: Path | None = None
        self._rec_wav: Path | None = None
        self._rec_started: float | None = None
        self._rec_source: str | None = None
        self._rec_error: str | None = None
        self._rec_timer: threading.Timer | None = None

    # ------------------------------------------------------------- monitoring

    @property
    def monitoring(self) -> bool:
        return self._mon_thread is not None and self._mon_thread.is_alive()

    def start_monitor(self) -> None:
        with self._lock:
            if self.monitoring:
                return
            if not self.engine.running:
                raise RuntimeError("The audio engine is not running.")
            if not devices.source_exists():
                raise RuntimeError("The SonarAI virtual microphone is not available.")

            sink = _monitor_sink()
            self._mon_error = None
            self._mon_stop = threading.Event()

            try:
                self._mon_in = subprocess.Popen(
                    [
                        "parec",
                        f"--device={devices.SOURCE_NAME}",
                        "--format=float32le",
                        "--rate=48000",
                        "--channels=1",
                        "--raw",
                        "--latency-msec=30",
                        *devices.PIN_STREAM_ARGS,
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    bufsize=0,
                )
                self._mon_out = subprocess.Popen(
                    [
                        "pacat",
                        f"--device={sink}",
                        "--format=float32le",
                        "--rate=48000",
                        "--channels=1",
                        "--raw",
                        "--latency-msec=30",
                        f"--volume={MONITOR_VOLUME}",
                    ],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    bufsize=0,
                )
            except OSError as exc:
                for proc in (self._mon_in, self._mon_out):
                    if proc is not None:
                        try:
                            proc.kill()
                            proc.wait(timeout=2)
                        except (OSError, subprocess.TimeoutExpired):
                            pass
                self._mon_in = None
                self._mon_out = None
                raise RuntimeError(f"Could not start monitoring: {exc}") from exc
            self._mon_thread = threading.Thread(
                target=self._monitor_loop,
                args=(self._mon_in, self._mon_out),
                name="sonar-monitor",
                daemon=True,
            )
            self._mon_thread.start()

    def _monitor_loop(self, source: subprocess.Popen, sink: subprocess.Popen) -> None:
        try:
            while not self._mon_stop.is_set():
                data = source.stdout.read(8192)
                if not data:
                    break
                _write_all(sink.stdin, data)
        except (BrokenPipeError, OSError, ValueError) as exc:
            if not self._mon_stop.is_set():
                self._mon_error = f"Monitoring stopped: {exc}"

    def stop_monitor(self) -> None:
        with self._lock:
            self._mon_stop.set()
            for proc in (self._mon_in, self._mon_out):
                if proc is not None and proc.poll() is None:
                    try:
                        proc.terminate()
                    except OSError:
                        pass
            if self._mon_thread is not None:
                self._mon_thread.join(timeout=1.5)
            for proc in (self._mon_in, self._mon_out):
                if proc is None:
                    continue
                if proc.poll() is None:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                for stream in (proc.stdin, proc.stdout):
                    try:
                        if stream is not None:
                            stream.close()
                    except OSError:
                        pass
            self._mon_in = None
            self._mon_out = None
            self._mon_thread = None

    def monitor_snapshot(self) -> dict[str, object]:
        return {"enabled": self.monitoring, "error": self._mon_error}

    # -------------------------------------------------------------- recording

    @property
    def recording(self) -> bool:
        return self._rec_proc is not None

    def start_recording(self, source: str = "clean") -> None:
        with self._lock:
            if self.recording:
                return
            if source not in ("clean", "raw"):
                raise RuntimeError("Unknown recording source.")

            if source == "raw":
                device = self.engine.device
                if not device:
                    raise RuntimeError("No input microphone is selected.")
                device = device.partition(":")[0]
            else:
                device = devices.SOURCE_NAME
                if not self.engine.running:
                    raise RuntimeError("The audio engine is not running.")

            directory = recordings_dir()
            directory.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y-%m-%d_%H-%M-%S")
            self._rec_wav = directory / f"sonar-{stamp}-{source}.wav"
            self._rec_raw = directory / f".{stamp}-{source}.f32"
            self._rec_error = None
            self._rec_source = source

            try:
                handle = self._rec_raw.open("wb")
                self._rec_file = handle
                self._rec_proc = subprocess.Popen(
                    [
                        "parec",
                        f"--device={device}",
                        "--format=float32le",
                        "--rate=48000",
                        "--channels=1",
                        "--raw",
                        "--latency-msec=20",
                        *devices.PIN_STREAM_ARGS,
                    ],
                    stdout=handle,
                    stderr=subprocess.DEVNULL,
                )
            except OSError as exc:
                if self._rec_file is not None:
                    try:
                        self._rec_file.close()
                    except OSError:
                        pass
                    self._rec_file = None
                self._rec_proc = None
                try:
                    self._rec_raw.unlink()
                except OSError:
                    pass
                self._rec_raw = None
                self._rec_wav = None
                raise RuntimeError(f"Could not start recording: {exc}") from exc
            self._rec_started = time.monotonic()
            self._rec_timer = threading.Timer(MAX_RECORD_SECONDS, self.stop_recording)
            self._rec_timer.daemon = True
            self._rec_timer.start()

    def stop_recording(self) -> str | None:
        with self._lock:
            proc = self._rec_proc
            if proc is None:
                return None
            self._rec_proc = None

            if self._rec_timer is not None:
                self._rec_timer.cancel()
                self._rec_timer = None

            if proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()

            if self._rec_file is not None:
                try:
                    self._rec_file.close()
                except OSError:
                    pass
                self._rec_file = None

            raw = self._rec_raw
            wav = self._rec_wav
            self._rec_raw = None
            self._rec_wav = None
            self._rec_started = None

            if raw is None or wav is None:
                return None

            try:
                samples = np.fromfile(raw, dtype="<f4")
                pcm = np.clip(samples, -1.0, 1.0)
                data = (pcm * 32767.0).astype("<i2")
                with wave.open(str(wav), "wb") as handle:
                    handle.setnchannels(1)
                    handle.setsampwidth(2)
                    handle.setframerate(SAMPLE_RATE)
                    handle.writeframes(data.tobytes())
                return wav.name
            except (OSError, ValueError, wave.Error) as exc:
                self._rec_error = f"Could not save recording: {exc}"
                return None
            finally:
                try:
                    raw.unlink()
                except OSError:
                    pass

    def recording_snapshot(self) -> dict[str, object]:
        elapsed = 0.0
        if self._rec_started is not None:
            elapsed = time.monotonic() - self._rec_started
        return {
            "active": self.recording,
            "elapsed": round(elapsed, 1),
            "source": self._rec_source if self.recording else None,
            "error": self._rec_error,
        }

    # ------------------------------------------------------------------ state

    def snapshot(self) -> dict[str, object]:
        return {
            "monitor": self.monitor_snapshot(),
            "recording": self.recording_snapshot(),
            "recordings": _recordings(),
        }

    def close(self) -> None:
        self.stop_monitor()
        self.stop_recording()
