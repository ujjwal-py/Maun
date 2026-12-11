"""STFT helpers matching the model's expected representation.

The SteelSeries model was trained on 48 kHz audio with a 1024-sample
window, a 512-sample hop and 513 frequency bins.  The analysis/synthesis
window is a periodic square-root Hann window, which measured ~2.3 dB
better than a plain Hann window on the extracted model.  The model
consumes the complex spectrum as a tensor of shape ``[channels, frames,
bins, 2]`` (real, imaginary) and returns the enhanced complex spectrum in
the same domain.
"""

from __future__ import annotations

import numpy as np

SAMPLE_RATE = 48_000
FRAME_SIZE = 1024
HOP_SIZE = 512
NUM_BINS = FRAME_SIZE // 2 + 1  # 513


def _periodic_hann(n: int) -> np.ndarray:
    return 0.5 - 0.5 * np.cos(2.0 * np.pi * np.arange(n) / n)


WINDOW = np.sqrt(_periodic_hann(FRAME_SIZE)).astype(np.float32)
WINDOW_SQ = WINDOW * WINDOW


class DCBlocker:
    """Single-pole DC blocking filter with ~38 Hz cutoff at 48 kHz.

    The recurrence ``y[n] = x[n] - x[n-1] + r*y[n-1]`` is evaluated in closed
    form with a cumulative sum, keeping the whole block in numpy instead of a
    per-sample Python loop (which cost several percent of a CPU core at
    48 kHz).
    """

    def __init__(self, r: float = 0.995) -> None:
        self.r = r
        self.reset()

    def reset(self) -> None:
        self.x_prev = 0.0
        self.y_prev = 0.0

    def process(self, x: np.ndarray) -> np.ndarray:
        n = len(x)
        if n == 0:
            return x
        r = self.r
        data = np.asarray(x, dtype=np.float64)
        delta = np.empty(n, dtype=np.float64)
        delta[0] = data[0] - self.x_prev
        delta[1:] = data[1:] - data[:-1]
        powers = r ** np.arange(n, dtype=np.float64)
        # y[n] = r**(n+1) * y_prev + sum(delta[k] * r**(n-k), k=0..n)
        accumulated = np.cumsum(delta / powers)
        out = powers * (r * self.y_prev + accumulated)
        self.x_prev = float(data[-1])
        self.y_prev = float(out[-1])
        return out.astype(np.float32, copy=False)


def analyze(frame: np.ndarray) -> np.ndarray:
    """Time domain frame (1024 samples) -> complex spectrum (513 bins)."""
    spec = np.fft.rfft(frame * WINDOW)
    spec[0] = 0.0  # Zero out DC bin to eliminate DC offset / subsonic rumble
    return spec


class OverlapAdd:
    """Synthesis side of the STFT: complex spectra -> time domain hops."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._buf = np.zeros(FRAME_SIZE, dtype=np.float32)
        self._wsum = np.zeros(FRAME_SIZE, dtype=np.float32)

    def push(self, spectrum: np.ndarray) -> np.ndarray:
        """Add one spectrum and return the completed 512-sample hop."""
        segment = np.fft.irfft(spectrum, n=FRAME_SIZE).astype(np.float32) * WINDOW
        self._buf += segment
        self._wsum += WINDOW_SQ

        hop = self._buf[:HOP_SIZE] / np.maximum(self._wsum[:HOP_SIZE], 1e-8)

        self._buf = np.concatenate(
            (self._buf[HOP_SIZE:], np.zeros(HOP_SIZE, dtype=np.float32))
        )
        self._wsum = np.concatenate(
            (self._wsum[HOP_SIZE:], np.zeros(HOP_SIZE, dtype=np.float32))
        )
        return hop
