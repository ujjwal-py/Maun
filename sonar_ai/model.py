"""Thin wrapper around the extracted SteelSeries / A-Volute R-Vox model."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import onnxruntime as ort

from . import dsp


class Denoiser:
    """Streaming voice isolator.

    The exported graph keeps a set of recurrent memory tensors between
    calls.  ``process()`` feeds one STFT frame at a time and returns the
    enhanced complex spectrum for that frame.
    """

    def __init__(
        self,
        model_path: str | Path,
        threads: int = 1,
        allow_spinning: bool = False,
    ) -> None:
        options = ort.SessionOptions()
        # The engine processes one 10.7 ms hop at a time, so extra threads buy
        # little throughput while keeping CPU cores busy. One thread is enough
        # to stay well inside the real-time budget and keeps idle CPU low.
        options.intra_op_num_threads = max(1, int(threads))
        options.inter_op_num_threads = 1
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        options.log_severity_level = 3
        # By default onnxruntime worker threads spin for a while after each
        # call. With ~94 tiny inferences per second that shows up as constant
        # CPU use even while you are silent. Disable spinning so the threads
        # sleep between hops.
        if not allow_spinning:
            options.add_session_config_entry("session.intra_op.allow_spinning", "0")

        self.session = ort.InferenceSession(
            str(model_path),
            sess_options=options,
            providers=["CPUExecutionProvider"],
        )

        self._state_shapes: dict[str, tuple[int, ...]] = {}
        for item in self.session.get_inputs()[1:]:
            shape = []
            for dim in item.shape:
                if isinstance(dim, int):
                    shape.append(dim)
                elif dim == "sequenceSize":
                    shape.append(1)
                else:  # audioChannel / symbolic
                    shape.append(1)
            self._state_shapes[item.name] = tuple(shape)

        self._output_names = [o.name for o in self.session.get_outputs()]
        self._recurrent = [
            o.name for o in self.session.get_outputs() if o.name.startswith("out_")
        ]
        self._states: dict[str, np.ndarray] = {}
        self.reset()

    def reset(self) -> None:
        self._states = {
            name: np.zeros(shape, dtype=np.float32)
            for name, shape in self._state_shapes.items()
        }

    def process(self, spectrum: np.ndarray) -> np.ndarray:
        """Enhance a single ``[513]`` complex spectrum."""
        packed = np.stack((spectrum.real, spectrum.imag), axis=-1)
        tensor = packed.astype(np.float32)[None, None, :, :]

        feeds = {"input": tensor}
        feeds.update(self._states)
        outputs = self.session.run(None, feeds)

        result = outputs[0][0, 0, 0]
        self._states = {
            name.replace("out_", "in_"): value
            for name, value in zip(self._output_names, outputs)
            if name.startswith("out_")
        }
        return result[..., 0] + 1j * result[..., 1]

    @property
    def bins(self) -> int:
        return dsp.NUM_BINS
