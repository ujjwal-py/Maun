"""Real-time capture -> model -> virtual microphone pipeline."""

from __future__ import annotations

import math
import subprocess
import threading
import time
from pathlib import Path

import numpy as np

from . import devices, dsp, effects
from .model import Denoiser

CAPTURE_LATENCY_MS = 20
PLAYBACK_LATENCY_MS = 25

# Two hops of algorithmic latency: the 1024-sample analysis window means an
# output hop can only be produced once the following hop has arrived.
ALGORITHMIC_LATENCY_MS = 1000.0 * dsp.FRAME_SIZE / dsp.SAMPLE_RATE


def _read_exact(stream, size: int) -> bytes | None:
    buffer = bytearray()
    while len(buffer) < size:
        chunk = stream.read(size - len(buffer))
        if not chunk:
            return None
        buffer.extend(chunk)
    return bytes(buffer)


def _write_all(stream, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = stream.write(view)
        if written is None:  # pragma: no cover - defensive
            raise BrokenPipeError
        view = view[written:]


def _db(level: float) -> float:
    return 20.0 * math.log10(max(level, 1e-7))


class Engine:
    def __init__(self, model_path: str | Path) -> None:
        self.model = Denoiser(model_path)
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

        self._proc_in: subprocess.Popen | None = None
        self._proc_out: subprocess.Popen | None = None
        self._device: str | None = None

        self._running = False
        self._enabled = True
        self._wet = 1.0
        self._effect = "none"
        self._effect_amount = effects.DEFAULT_AMOUNT
        self._effects = effects.Processor()
        self._reset_requested = True

        self._in_level = 0.0
        self._out_level = 0.0
        self._inference_ms = 0.0
        self._error: str | None = None
        self._cpu_percent = 0.0
        self._cpu_sample = (time.process_time(), time.monotonic())

    # ------------------------------------------------------------------ config

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def wet(self) -> float:
        return self._wet

    @property
    def effect(self) -> str:
        return self._effect

    @property
    def effect_amount(self) -> float:
        return self._effect_amount

    @property
    def device(self) -> str | None:
        return self._device

    @property
    def running(self) -> bool:
        return self._running

    def configure(
        self,
        *,
        enabled: bool | None = None,
        wet: float | None = None,
        effect: str | None = None,
        effect_amount: float | None = None,
        device: str | None = None,
    ) -> None:
        with self._lock:
            if enabled is not None:
                if enabled and not self._enabled:
                    self._reset_requested = True
                self._enabled = bool(enabled)
            if wet is not None:
                new_wet = min(1.0, max(0.0, float(wet)))
                if self._wet <= 0.0 < new_wet:
                    self._reset_requested = True
                self._wet = new_wet
            if effect is not None and effect in effects.MODES:
                self._effect = effect
            if effect_amount is not None:
                self._effect_amount = min(1.0, max(0.0, float(effect_amount)))
            if device is not None and device != self._device:
                self._start_locked(device)

    # ------------------------------------------------------------- lifecycle

    def start(self, device: str) -> None:
        with self._lock:
            self._start_locked(device)

    def _start_locked(self, device: str) -> None:
        self._stop_locked()

        self._device = device
        self._error = None
        self._reset_requested = True
        self._in_level = 0.0
        self._out_level = 0.0
        self._stop = threading.Event()

        target = devices.virtual_output()
        if not target:
            self._error = (
                "The virtual microphone is not available. "
                + devices.setup_hint()
            ).strip()
            self._running = False
            return

        devices.prepare_source(device)
        proc_in: subprocess.Popen | None = None
        try:
            capture = devices.capture_command(device, CAPTURE_LATENCY_MS)
            playback = devices.playback_command(target, PLAYBACK_LATENCY_MS)
            proc_in = subprocess.Popen(
                capture.argv,
                cwd=capture.cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
            )
            proc_out = subprocess.Popen(
                playback.argv,
                cwd=playback.cwd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                bufsize=0,
            )
        except devices.AudioError as exc:
            if proc_in is not None and proc_in.poll() is None:
                try:
                    proc_in.kill()
                except OSError:
                    pass
            self._error = str(exc)
            self._running = False
            return
        except OSError as exc:
            if proc_in is not None and proc_in.poll() is None:
                try:
                    proc_in.kill()
                except OSError:
                    pass
            self._error = f"Could not start audio: {exc}"
            self._running = False
            return

        self._proc_in = proc_in
        self._proc_out = proc_out
        self._running = True
        self._thread = threading.Thread(
            target=self._worker,
            args=(proc_in, proc_out),
            name="sonar-audio",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()

    def _stop_locked(self) -> None:
        self._stop.set()
        for proc in (self._proc_in, self._proc_out):
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        for proc in (self._proc_in, self._proc_out):
            if proc is None:
                continue
            if proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except OSError:
                    pass
        self._proc_in = None
        self._proc_out = None
        self._thread = None
        self._running = False
        self._in_level = 0.0
        self._out_level = 0.0

    # ------------------------------------------------------------------ worker

    def _worker(self, proc_in: subprocess.Popen, proc_out: subprocess.Popen) -> None:
        stdout = proc_in.stdout
        stdin = proc_out.stdin
        if stdout is None or stdin is None:  # pragma: no cover - defensive
            self._running = False
            return

        hop_bytes = dsp.HOP_SIZE * 4
        frame = np.zeros(dsp.FRAME_SIZE, dtype=np.float32)
        ola = dsp.OverlapAdd()
        dc_filter = dsp.DCBlocker()
        skip_hops = 0
        infer_ms = 0.0
        error: str | None = None
        effect_was_active = False

        try:
            while not self._stop.is_set():
                payload = _read_exact(stdout, hop_bytes)
                if payload is None:
                    break
                hop = np.frombuffer(payload, dtype="<f4")
                if hop.size != dsp.HOP_SIZE:
                    break

                if self._reset_requested:
                    self._reset_requested = False
                    self.model.reset()
                    ola.reset()
                    dc_filter.reset()
                    self._effects.reset()
                    # The first output produced after a reset duplicates the
                    # last hop the bypass path already wrote.
                    skip_hops = 1

                clean_hop = dc_filter.process(hop)
                frame[:-dsp.HOP_SIZE] = frame[dsp.HOP_SIZE:]
                frame[-dsp.HOP_SIZE:] = clean_hop

                enabled = self._enabled
                wet = self._wet
                effect = self._effect
                effect_amount = self._effect_amount
                effect_active = effect != "none" and effect_amount > 0.0
                if effect_active != effect_was_active:
                    effect_was_active = effect_active
                    if not effect_active:
                        # Drop stale pitch-shifter history/phase.
                        self._effects.reset()

                if (enabled and wet > 0.0) or effect_active:
                    spectrum = dsp.analyze(frame)
                    if enabled and wet > 0.0:
                        started = time.perf_counter()
                        try:
                            enhanced = self.model.process(spectrum)
                        except Exception as exc:  # keep audio flowing on failure
                            error = f"Model failure: {exc}"
                            self._enabled = False
                            enhanced = spectrum
                        elapsed = (time.perf_counter() - started) * 1000.0
                        infer_ms = 0.85 * infer_ms + 0.15 * elapsed if infer_ms else elapsed

                        if wet >= 0.999:
                            mixed = enhanced
                        else:
                            mixed = wet * enhanced + (1.0 - wet) * spectrum
                    else:
                        mixed = spectrum

                    if effect_active:
                        mixed = self._effects.process(mixed, effect, effect_amount)

                    out_hop = ola.push(mixed)
                    if skip_hops:
                        skip_hops -= 1
                        continue
                else:
                    out_hop = clean_hop

                if effect_active:
                    out_hop = self._effects.post_process(out_hop, effect, effect_amount)

                _write_all(stdin, out_hop.astype("<f4", copy=False).tobytes())

                in_rms = float(np.sqrt(np.mean(clean_hop * clean_hop)))
                out_rms = float(np.sqrt(np.mean(out_hop * out_hop)))
                self._in_level = max(in_rms, self._in_level * 0.82)
                self._out_level = max(out_rms, self._out_level * 0.82)
                self._inference_ms = infer_ms
        except (BrokenPipeError, ValueError, OSError) as exc:
            error = f"Audio stream stopped: {exc}"
        finally:
            if error is None and not self._stop.is_set():
                error = f'Capture from "{self._device}" stopped. Is the device available?'
                if proc_in.stderr is not None and proc_in.poll() is not None:
                    try:
                        detail = proc_in.stderr.read().decode("utf-8", "replace").strip()
                    except (OSError, ValueError):
                        detail = ""
                    if detail:
                        error = f"{error} {detail.splitlines()[-1]}"
            if error:
                self._error = error
            self._running = False
            self._in_level = 0.0
            self._out_level = 0.0

    def fail(self, message: str) -> None:
        self._error = message
        self._running = False

    # ------------------------------------------------------------------ status

    def snapshot(self) -> dict[str, object]:
        now_cpu = time.process_time()
        now_wall = time.monotonic()
        last_cpu, last_wall = self._cpu_sample
        if now_wall - last_wall >= 0.25:
            self._cpu_percent = max(0.0, (now_cpu - last_cpu) / (now_wall - last_wall) * 100.0)
            self._cpu_sample = (now_cpu, now_wall)
        return {
            "running": self._running,
            "enabled": self._enabled,
            "wet": round(self._wet, 3),
            "effect": self._effect,
            "effect_amount": round(self._effect_amount, 3),
            "device": self._device,
            "levels": {
                "input_db": round(_db(self._in_level), 1) if self._running else -120.0,
                "output_db": round(_db(self._out_level), 1) if self._running else -120.0,
            },
            "inference_ms": round(self._inference_ms, 2),
            "cpu_percent": round(self._cpu_percent, 1),
            "latency_ms": round(
                ALGORITHMIC_LATENCY_MS
                + PLAYBACK_LATENCY_MS
                + (
                    effects.PITCH_LATENCY_MS
                    if self._effect == "deep" and self._effect_amount > 0.0
                    else 0.0
                ),
                0,
            ),
            "error": self._error,
        }
