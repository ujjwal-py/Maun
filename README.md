# Sonar AI

Local, real-time microphone noise cancellation for Linux — a small
reimplementation of SteelSeries Sonar's **ClearCast AI** microphone path.

It captures your microphone, runs the extracted SteelSeries / A-Volute R-Vox
neural network **on your own CPU**, and publishes the cleaned signal as a
virtual microphone called **`SonarAI_Mic`**. Pick that device in Discord,
Zoom, OBS, Steam, or any other application.

Nothing is sent to a cloud service.

![pipeline](docs/pipeline.svg)

## Requirements

- Linux with PipeWire (with the PulseAudio compatibility layer) or PulseAudio.
  Tested on EndeavourOS / PipeWire 1.6.10.
- `pactl`, `parec`, `pacat` (package `libpulse` / `pipewire-pulse`).
- Python 3.10+ and a working C/C++ runtime for `onnxruntime`.
- A microphone. 48 kHz is requested from the audio server; PipeWire resamples
  other rates automatically.

## Install

```bash
./setup.sh
```

This creates `.venv` and installs `numpy` + `onnxruntime`. The ONNX model is
already in `models/rvox_clean.onnx`.

## Run

```bash
./run.sh
```

The UI opens at <http://127.0.0.1:8765>.

1. Choose your physical microphone in the **Microphone** list.
2. Leave **ClearCast AI** enabled and adjust **Strength** to taste.
3. In the app you use for calls, select **`SonarAI_Mic`** as the microphone
   (or press **Set as default**).
4. Keep the Sonar AI window/service running while you talk. The selected
   microphone is captured continuously while the app is running.

**Set as default** is remembered by WirePlumber. After you press it once,
later starts of Sonar AI normally re-select `SonarAI_Mic` automatically as soon
as the virtual device appears. When the app exits it switches the live default
back to your physical microphone (because the virtual one disappears), but the
remembered preference remains for the next start. To opt out, choose your
physical microphone as the default source in your desktop sound settings while
Sonar AI is running.

Options:

```bash
./run.sh --port 9000      # different UI port
./run.sh --no-browser     # do not open a browser
./run.sh --model path.onnx
```

Settings (selected microphone, noise-cancellation strength, voice effect,
on/off) are stored in `~/.config/sonar-ai/config.json`.

### Voice effects

The **Voice effect** card adds a character filter after noise cancellation:

- **Deep voice** — lowers the pitch and adds low-end weight. Around 40–70%
  sounds like a naturally deeper voice; 100% is deliberately exaggerated.
- **Warm** — boosts body and softens harsh highs.
- **Radio** — telephone/radio band with light saturation.
- **Bright** — adds presence and clarity.

The amount slider blends the effect in. The deep-voice pitch shifter adds about
32 ms of latency and is shown in the latency stat. Effects also work with
ClearCast AI switched off (bypass), so you can use them on the raw microphone.

### CPU use

The model runs once per 10.7 ms hop on a single ONNX Runtime thread with worker
spinning disabled, which keeps the engine around 15–20% of one CPU core on a
modern laptop. The **CPU** stat in the UI shows the live figure for the whole
app. Switching **ClearCast AI** off drops the model out of the path when no
voice effect is active, which is the quickest way to reclaim the CPU while
keeping `SonarAI_Mic` available.

### Test your microphone

The **Test your microphone** card lets you check the result without opening
another app:

- **Hear myself** plays the cleaned `SonarAI_Mic` signal through your default
  output device. Use **headphones** — monitoring through speakers causes
  feedback.
- **Record a sample** saves a mono 16-bit WAV. Choose **Clean** to record the
  signal apps will receive, or **Raw** to record the selected physical
  microphone for comparison. Recordings are capped at 10 minutes and stored in
  `~/.local/share/sonar-ai/recordings/`. Play, download, or delete them from
  the same card.

Note that the model is a voice isolator: steady tones, fans, and pure noise are
pushed towards silence, so test with speech rather than a test tone.

### Autostart

Copy `packaging/sonar-ai.service` to `~/.config/systemd/user/`, adjust the
paths if the project is not in `~/Projects/sonar`, then:

```bash
systemctl --user daemon-reload
systemctl --user enable --now sonar-ai.service
```

The virtual microphone disappears when the service stops.

## How it works

```
mic ──parec──▶ 1024-sample frames (512 hop) ──▶ R-Vox ONNX (streaming) ──▶ ISTFT
                                                                          │
                                          SonarAI sink ◀──pacat───────────┘
                                                │
                                        SonarAI.monitor
                                                │
                                     module-remap-source
                                                │
                                          SonarAI_Mic  ◀── any app
```

- **Model**: `R-Vox_DnzDrvMultiChannel_4.0.0` (DeepVQE-S / DNZxDRV), extracted
  from `Sonar.APO.dll`. 539 k parameters, 939 nodes, opset 15.
- **DSP**: 48 kHz, square-root periodic Hann window, FFT size 1024, hop 512, 513 bins.
  The model consumes the complex spectrum as `[channel, frame, bin, 2]` and
  returns the enhanced complex spectrum. The recurrent memory tensors
  (`in_gru_hidden_state`, `in_conv2D_memory_*`, `in_residualBlock_memory_*`,
  `in_subpixelBlock_memory_*`, `in_deepFiltering_memory`) are carried from
  call to call, which is what makes streaming inference possible.
- **Streaming**: one frame per call (`sequenceSize = 1`), ~1.5–2 ms per frame on
  a single modern CPU thread. The 1024-sample analysis window means the output
  is inherently ~21 ms behind the input; the playback buffer adds ~25 ms. Total
  latency is roughly 45–55 ms plus the audio server's own device latency, plus
  ~32 ms when the deep-voice effect is enabled.
- **Virtual device**: `module-null-sink` + `module-remap-source` create the
  sink and the microphone. Both are removed when the app exits. The source is
  created with `node.virtual=false` so pipewire-pulse reports the PulseAudio
  `HARDWARE` flag; without it KDE treats the microphone as a filter and hides
  it from the Input tab. Device descriptions use hyphens because these modules
  truncate property values at the first space.
- **Device pinning**: the capture and playback streams pass
  `node.dont-reconnect=true`. Without it, WirePlumber's PulseAudio-compatible
  "follow the default device" behaviour moves the engine's own capture stream
  to `SonarAI_Mic` when you press **Set as default**, which would make the
  engine capture its own output and go silent.
- **Bypass**: when ClearCast AI is off (or Strength is 0), audio is passed
  through untouched, so the virtual microphone keeps working.

## Troubleshooting

**No sound / silent virtual mic**

- Make sure the virtual microphone is not muted and its volume is up:
  `pactl list sources | grep -A8 SonarAI_Mic`
- Check that the engine is running: the UI header should say **Live**.
- Some applications cache the device list; restart the app after creating
  `SonarAI_Mic` for the first time.
- If the input device disappeared (USB mic unplugged), connect it and press
  **Restart engine** in the error banner.

**`SonarAI_Mic` is not listed under Input (KDE Plasma)**

The microphone is named **`SonarAI-Microphone`** (hyphens, no spaces) in KDE.
KDE hides PulseAudio devices that do not carry the `HARDWARE` flag, so the
remap source is created with `node.virtual=false`. Restart Sonar AI after
upgrading so the property is applied, then confirm:

```bash
pactl list sources | grep -A4 SonarAI_Mic
```

The `Flags:` line must contain `HARDWARE`, and the description should read
`SonarAI-Microphone`. The virtual *output* is named `SonarAI-Output`; it is an
internal sink and is only needed while the app runs.

**`SonarAI_Mic` is missing**

The app was probably killed without cleanup. Start it again — stale `SonarAI`
modules are removed automatically. To remove them manually:

```bash
for id in $(pactl list short modules | awk '/sink_name=SonarAI|source_name=SonarAI_Mic/{print $1}'); do
  pactl unload-module "$id"
done
```

**Crackles / dropouts**

Close CPU-heavy applications or lower the model thread count in
`sonar_ai/model.py` (default 2). A larger `PLAYBACK_LATENCY_MS` in
`sonar_ai/engine.py` also helps on slow machines.

**The virtual mic is at 0 % volume**

The app explicitly sets its playback stream to 100 %. If you previously
lowered a `pacat` stream to 0 %, remove the saved value with:

```bash
id=$(pactl list short modules | awk '/module-stream-restore/{print $1; exit}')
pactl unload-module "$id"
pactl load-module module-stream-restore
```

## Notes on the model

The ONNX model is proprietary SteelSeries / A-Volute content. It was extracted
from the publicly distributed SteelSeries GG / Sonar package for
interoperability and personal use. It is **not** covered by this project's
license; do not redistribute it or use it commercially without permission.
This project is not affiliated with or endorsed by SteelSeries.

## Project layout

```
sonar_ai/
  __main__.py      entry point, device selection, cleanup
  engine.py        capture → model → playback pipeline
  model.py         ONNX Runtime wrapper + recurrent state
  dsp.py           STFT / overlap-add
  devices.py       PipeWire null sink + remap source management
  selftest.py      monitoring + WAV recording helpers
  web.py           local HTTP API
  static/index.html  UI
models/rvox_clean.onnx
setup.sh, run.sh
packaging/sonar-ai.service
```
