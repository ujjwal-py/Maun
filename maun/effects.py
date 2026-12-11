"""Lightweight voice effects applied after noise cancellation.

Pitch shifting happens in the time domain with a two-tap granular shifter.
Doing it in the STFT domain only moves energy to whole FFT bins (46.9 Hz at
this frame size), which is far too coarse for a musical-sounding pitch change.
Filter-type effects run on the 513-bin complex frames the engine already
computes, so they cost only a few vector operations per hop.
"""

from __future__ import annotations

import numpy as np

from . import dsp

FREQS = np.fft.rfftfreq(dsp.FRAME_SIZE, 1.0 / dsp.SAMPLE_RATE)

# id -> label shown in the UI
MODES: dict[str, str] = {
    "none": "Off",
    "deep": "Deep voice",
    "warm": "Warm",
    "radio": "Radio",
    "bright": "Bright",
}

DEFAULT_AMOUNT = 0.6

# Granular pitch shifter: grain size and the resulting average latency.
PITCH_GRAIN = 1024
PITCH_LATENCY_MS = 1000.0 * 1.5 * PITCH_GRAIN / dsp.SAMPLE_RATE


def _low_shelf(freqs: np.ndarray, cutoff: float, gain_db: float) -> np.ndarray:
    """Smooth low shelf: full gain below ``cutoff``, unity well above it."""
    weight = 1.0 / (1.0 + (freqs / cutoff) ** 2)
    return 10.0 ** (gain_db * weight / 20.0)


def _high_shelf(freqs: np.ndarray, cutoff: float, gain_db: float) -> np.ndarray:
    weight = 1.0 / (1.0 + (cutoff / np.maximum(freqs, 1e-6)) ** 2)
    return 10.0 ** (gain_db * weight / 20.0)


def _band(freqs: np.ndarray, low: float, high: float, steepness: float = 2.0) -> np.ndarray:
    """Soft band-pass mask with 1.0 inside the band and ~0 outside."""
    low_roll = 1.0 / (1.0 + (low / np.maximum(freqs, 1e-6)) ** (2 * steepness))
    high_roll = 1.0 / (1.0 + (freqs / high) ** (2 * steepness))
    return low_roll * high_roll


class PitchShifter:
    """Two-tap granular pitch shifter.

    The read pointer advances at ``ratio`` input samples per output sample,
    which lowers the pitch for ``ratio < 1`` without changing the duration.
    Two taps half a grain apart, each windowed with a Hann curve, cross-fade
    whenever the delay ramp wraps, keeping the gain constant.
    """

    def __init__(self, grain: int = PITCH_GRAIN) -> None:
        self.grain = max(64, int(grain))
        self.reset()

    def reset(self) -> None:
        # Priming zeros let the first hop read a full grain behind the write
        # position instead of wrapping around to the end of the buffer.
        self._history = np.zeros(self.grain * 2, dtype=np.float32)
        self._offset = -self.grain * 2  # absolute index of _history[0]
        self._written = 0  # absolute number of input samples consumed
        self._phase = 0.0  # position on the delay ramp, 0..grain

    def process(self, hop: np.ndarray, ratio: float) -> np.ndarray:
        hop = np.asarray(hop, dtype=np.float32)
        n = np.arange(len(hop), dtype=np.float64)
        step = 1.0 - ratio

        self._history = np.concatenate((self._history, hop))
        self._written += len(hop)
        keep = self.grain * 2 + len(hop)
        if len(self._history) > keep:
            trim = len(self._history) - keep
            self._history = self._history[trim:]
            self._offset += trim

        phase = np.mod(self._phase + step * n, self.grain)
        phase2 = np.mod(phase + self.grain / 2.0, self.grain)

        # Absolute sample index read for each tap; always at least one grain
        # behind the newest sample so the history is complete.
        base = self._written - len(hop) + n
        idx1 = base - (self.grain + phase)
        idx2 = base - (self.grain + phase2)

        def read(idx: np.ndarray) -> np.ndarray:
            local = idx - self._offset
            lower = np.floor(local).astype(np.intp)
            frac = (local - lower).astype(np.float32)
            return (
                (1.0 - frac) * self._history[lower]
                + frac * self._history[lower + 1]
            )

        gain1 = 0.5 - 0.5 * np.cos(2.0 * np.pi * phase / self.grain)
        gain2 = 0.5 - 0.5 * np.cos(2.0 * np.pi * phase2 / self.grain)
        out = gain1.astype(np.float32) * read(idx1) + gain2.astype(np.float32) * read(idx2)

        self._phase = float(np.mod(self._phase + step * len(hop), self.grain))
        return out.astype(np.float32, copy=False)


class Processor:
    """Stateful effect chain used by the engine."""

    def __init__(self) -> None:
        self._pitch = PitchShifter()
        self._last_mode = "none"

    def reset(self) -> None:
        self._pitch.reset()
        self._last_mode = "none"

    # ----------------------------------------------------------------- api

    def process(self, spectrum: np.ndarray, mode: str, amount: float) -> np.ndarray:
        """Apply the filter part of an effect to a complex spectrum."""
        amount = min(1.0, max(0.0, float(amount)))
        if mode != self._last_mode:
            if mode != "deep":
                self._pitch.reset()
            self._last_mode = mode

        if mode == "deep" and amount > 0.0:
            eq = _low_shelf(FREQS, 220.0, 4.0 * amount)
            eq *= _high_shelf(FREQS, 3200.0, -6.0 * amount)
            return spectrum * eq.astype(np.float32)

        if mode == "warm" and amount > 0.0:
            eq = _low_shelf(FREQS, 250.0, 7.0 * amount)
            eq *= _high_shelf(FREQS, 4500.0, -4.0 * amount)
            return spectrum * eq.astype(np.float32)

        if mode == "bright" and amount > 0.0:
            eq = _high_shelf(FREQS, 2600.0, 6.0 * amount)
            eq *= _low_shelf(FREQS, 160.0, -4.0 * amount)
            return spectrum * eq.astype(np.float32)

        if mode == "radio" and amount > 0.0:
            mask = _band(FREQS, 350.0, 3000.0, steepness=2.0)
            mask = (1.0 - amount) + amount * mask
            return spectrum * mask.astype(np.float32)

        return spectrum

    def post_process(self, hop: np.ndarray, mode: str, amount: float) -> np.ndarray:
        """Time-domain stage: pitch shift and non-linear shaping."""
        amount = min(1.0, max(0.0, float(amount)))
        if amount <= 0.0:
            return hop

        if mode == "deep":
            ratio = 1.0 - 0.22 * amount
            return self._pitch.process(hop, ratio)

        if mode == "radio":
            drive = 1.0 + 5.0 * amount
            shaped = np.tanh(hop.astype(np.float32) * drive)
            # tanh reduces level; compensate so toggling the effect does not
            # change loudness much.
            return (shaped / np.float32(np.tanh(drive))).astype(np.float32)

        return hop
