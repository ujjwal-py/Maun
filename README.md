# Maun

Local, real-time microphone noise cancellation for **Linux and Windows**.

Maun captures your microphone, runs a compact neural network **on your own
CPU**, and publishes the cleaned signal as a virtual microphone. Pick that
device in Discord, Zoom, OBS, Steam, or any other application.

On Linux the virtual microphone is **`Maun_Mic`**, created automatically
through PipeWire/PulseAudio. On Windows Maun feeds a virtual audio cable such
as **VB-CABLE**, and applications record from that cable's microphone endpoint.

Nothing is sent to a cloud service.

![pipeline](docs/pipeline.svg)

## Requirements

**Linux**

- PipeWire (with the PulseAudio compatibility layer) or PulseAudio.
  Tested on EndeavourOS / PipeWire 1.6.10.
- `pactl`, `parec`, `pacat` (package `libpulse` / `pipewire-pulse`).
- Python 3.10+ and a working C/C++ runtime for `onnxruntime`.

**Windows**

- Windows 10 or 11 and 64-bit Python 3.10+.
- A virtual audio cable. [VB-CABLE](https://vb-audio.com/Cable/) is free and
  the recommended option; VoiceMeeter, Scream, and Virtual Audio Cable are
  also detected.
- Windows requires a signed kernel-mode driver to create a system-wide
  microphone. This project cannot install one as a Python app, so the cable
  provides it.

Both platforms need a microphone. Audio is processed at 48 kHz mono; the
operating system resamples other rates automatically.

> Linux is the reference platform. Windows support is implemented against
> PortAudio/WASAPI and the virtual cables listed above; audio hardware varies,
> so please report any Windows-specific quirks.

## Install

**Linux**

```bash
./setup.sh
```

**Windows**

Double-click `setup.bat`, or run it from a terminal:

```bat
setup.bat
```

Both scripts create `.venv` and install `numpy`, `onnxruntime`, and (on
Windows) `sounddevice`. The neural network model is already in
`models/rvox_clean.onnx`.

## Run

**Linux**

```bash
./run.sh
```

**Windows**

Double-click `run.bat`, or:

```bat
run.bat
```

The UI opens at <http://127.0.0.1:8765>.

1. Choose your physical microphone in the **Microphone** list.
2. Leave **Noise cancellation** enabled and adjust **Strength** to taste.
3. Choose the cleaned microphone in the app you use for calls:
   - **Linux:** select **`Maun_Mic`**, or press **Set as default**.
   - **Windows:** select **`CABLE Output (VB-Audio Virtual Cable)`**, or
     whichever output endpoint the **Virtual microphone** card shows.
4. Keep Maun running while you talk. The selected microphone is captured
   continuously while the app is running.

### Set as default (Linux)

**Set as default** is remembered by WirePlumber. After you press it once,
later starts of Maun normally re-select `Maun_Mic` automatically as soon as the
virtual device appears. When the app exits it switches the live default back to
your physical microphone (because the virtual one disappears), but the
remembered preference remains for the next start. To opt out, choose your
physical microphone as the default source in your desktop sound settings while
Maun is running.

Windows does not let an application change the system default input, so the
button is hidden there. Select the cable's output endpoint in each app instead.

Options (use `./run.sh` on Linux, `run.bat` on Windows):

```bash
./run.sh --port 9000      # different UI port
./run.sh --no-browser     # do not open a browser
./run.sh --model path.onnx
```

Settings (selected microphone, noise-cancellation strength, voice effect,
on/off, chosen virtual cable) are stored in:

- **Linux:** `~/.config/maun/config.json`
- **Windows:** `%APPDATA%\maun\config.json`

Upgrading from an earlier install? Settings and recordings under the old
`sonar-ai` directories are migrated automatically on first launch.

### Voice effects

The **Voice effect** card adds a character filter after noise cancellation:

- **Deep voice** — lowers the pitch and adds low-end weight. Around 40–70%
  sounds like a naturally deeper voice; 100% is deliberately exaggerated.
- **Warm** — boosts body and softens harsh highs.
- **Radio** — telephone/radio band with light saturation.
- **Bright** — adds presence and clarity.

The amount slider blends the effect in. The deep-voice pitch shifter adds about
32 ms of latency and is shown in the latency stat. Effects also work with
noise cancellation switched off (bypass), so you can use them on the raw
microphone.

### CPU use

The model runs once per 10.7 ms hop on a single ONNX Runtime thread with worker
spinning disabled, which keeps the engine around 15–20% of one CPU core on a
modern laptop. The **CPU** stat in the UI shows the live figure for the whole
app. Switching **Noise cancellation** off drops the model out of the path when
no voice effect is active, which is the quickest way to reclaim the CPU while
keeping `Maun_Mic` available.

### Test your microphone

The **Test your microphone** card lets you check the result without opening
another app:

- **Hear myself** plays the cleaned virtual-microphone signal through your
  default output device. Use **headphones** — monitoring through speakers
  causes feedback.
- **Record a sample** saves a mono 16-bit WAV. Choose **Clean** to record the
  signal apps will receive, or **Raw** to record the selected physical
  microphone for comparison. Recordings are capped at 10 minutes and stored in
  `~/.local/share/maun/recordings/` on Linux or
  `%LOCALAPPDATA%\maun\recordings\` on Windows. Play, download, or delete them
  from the same card.

Note that the model is a voice isolator: steady tones, fans, and pure noise are
pushed towards silence, so test with speech rather than a test tone.

### Autostart

Copy `packaging/maun.service` to `~/.config/systemd/user/`, adjust the paths if
the project is not in `~/Projects/sonar`, then:

```bash
systemctl --user daemon-reload
systemctl --user enable --now maun.service
```

The virtual microphone disappears when the service stops.

## How it works

Linux:

```
mic ──parec──▶ 1024-sample frames (512 hop) ──▶ R-Vox ONNX (streaming) ──▶ ISTFT
                                                                          │
                                           Maun sink ◀──pacat────────────┘
                                                │
                                         Maun.monitor
                                                │
                                     module-remap-source
                                                │
                                          Maun_Mic  ◀── any app
```

Windows:

```
mic ──PortAudio──▶ 1024-sample frames (512 hop) ──▶ R-Vox ONNX ──▶ ISTFT
                                                                     │
                                    VB-CABLE Input ◀──PortAudio──────┘
                                           │
                                    VB-CABLE Output  ◀── any app
```

- **Backends**: `maun/devices.py` picks a platform backend.
  `backends/pulse.py` owns PipeWire/PulseAudio; `backends/windows.py` owns
  PortAudio/WASAPI. On Windows, `maun/audio_bridge.py` is a small subprocess
  that exposes PortAudio as raw float32le 48 kHz mono pipes, so the engine, DSP,
  and effects are identical on both platforms.
- **Model**: R-Vox `DNZxDRV` 4.0.0 (DeepVQE-S). 539 k parameters, 939 nodes,
  opset 15.
- **DSP**: 48 kHz, square-root periodic Hann window, FFT size 1024, hop 512,
  513 bins. The model consumes the complex spectrum as `[channel, frame, bin,
  2]` and returns the enhanced complex spectrum. The recurrent memory tensors
  (`in_gru_hidden_state`, `in_conv2D_memory_*`, `in_residualBlock_memory_*`,
  `in_subpixelBlock_memory_*`, `in_deepFiltering_memory`) are carried from
  call to call, which is what makes streaming inference possible.
- **Streaming**: one frame per call (`sequenceSize = 1`), ~1.5–2 ms per frame on
  a single modern CPU thread. The 1024-sample analysis window means the output
  is inherently ~21 ms behind the input; the playback buffer adds ~25 ms. Total
  latency is roughly 45–55 ms plus the audio driver's own device latency, plus
  ~32 ms when the deep-voice effect is enabled.
- **Virtual device (Linux)**: `module-null-sink` + `module-remap-source` create
  the sink and the microphone. Both are removed when the app exits. The source
  is created with `node.virtual=false` so pipewire-pulse reports the PulseAudio
  `HARDWARE` flag; without it KDE treats the microphone as a filter and hides
  it from the Input tab. Device descriptions use hyphens because these modules
  truncate property values at the first space.
- **Virtual device (Windows)**: the app detects a known cable and writes into
  its playback endpoint. Applications record from the cable's microphone
  endpoint. The cable stays installed after Maun exits; it simply receives no
  signal until the app runs again.
- **Device pinning (Linux)**: the capture and playback streams pass
  `node.dont-reconnect=true`. Without it, WirePlumber's PulseAudio-compatible
  "follow the default device" behaviour moves the engine's own capture stream
  to `Maun_Mic` when you press **Set as default**, which would make the engine
  capture its own output and go silent.
- **Bypass**: when noise cancellation is off (or Strength is 0), audio is
  passed through untouched, so the virtual microphone keeps working.

## Troubleshooting

### Windows

**No virtual cable detected**

The **Virtual microphone** card and the error banner show the same hint.
Install [VB-CABLE](https://vb-audio.com/Cable/), reboot, then confirm that
Windows Sound settings list **CABLE Input** under playback and **CABLE Output**
under recording. Start Maun again. If several cables are installed, pick the
one you want in the card; the choice is saved.

**Apps still hear the raw microphone**

Maun cannot change the Windows default input. In the application's audio
settings choose **CABLE Output (VB-Audio Virtual Cable)** (or the recording
endpoint shown in the card). Some apps cache their device list; restart them
after installing the cable.

**Crackles, dropouts, or high latency**

The Windows backend uses WASAPI shared mode, which is normally the lowest
latency path. Close CPU-heavy applications, and make sure the cable and your
microphone both run at 48 kHz in Windows Sound settings. A larger
`PLAYBACK_LATENCY_MS` in `maun/engine.py` also helps on slow machines.

**`sounddevice` fails to install**

Use 64-bit Python 3.10 or newer from python.org, then run `setup.bat` again.
Upgrade with `.venv\Scripts\python.exe -m pip install --upgrade sounddevice`.

### Linux

**No sound / silent virtual mic**

- Make sure the virtual microphone is not muted and its volume is up:
  `pactl list sources | grep -A8 Maun_Mic`
- Check that the engine is running: the UI header should say **Live**.
- Some applications cache the device list; restart the app after creating
  `Maun_Mic` for the first time.
- If the input device disappeared (USB mic unplugged), connect it and press
  **Restart engine** in the error banner.

**`Maun_Mic` is not listed under Input (KDE Plasma)**

The microphone is named **`Maun-Microphone`** (hyphens, no spaces) in KDE.
KDE hides PulseAudio devices that do not carry the `HARDWARE` flag, so the
remap source is created with `node.virtual=false`. Restart Maun after upgrading
so the property is applied, then confirm:

```bash
pactl list sources | grep -A4 Maun_Mic
```

The `Flags:` line must contain `HARDWARE`, and the description should read
`Maun-Microphone`. The virtual *output* is named `Maun-Output`; it is an
internal sink and is only needed while the app runs.

**`Maun_Mic` is missing**

The app was probably killed without cleanup. Start it again — stale `Maun`
modules are removed automatically. To remove them manually:

```bash
for id in $(pactl list short modules | awk '/sink_name=Maun|source_name=Maun_Mic/{print $1}'); do
  pactl unload-module "$id"
done
```

If you are upgrading from the old name, also clean up any devices left behind
by the previous version:

```bash
for id in $(pactl list short modules | awk '/sink_name=SonarAI|source_name=SonarAI_Mic/{print $1}'); do
  pactl unload-module "$id"
done
```

**Crackles / dropouts (Linux)**

Close CPU-heavy applications or lower the model thread count in
`maun/model.py` (one thread by default). A larger `PLAYBACK_LATENCY_MS` in
`maun/engine.py` also helps on slow machines.

**The virtual mic is at 0 % volume**

The app explicitly sets its playback stream to 100 %. If you previously
lowered a `pacat` stream to 0 %, remove the saved value with:

```bash
id=$(pactl list short modules | awk '/module-stream-restore/{print $1; exit}')
pactl unload-module "$id"
pactl load-module module-stream-restore
```

## Notes on the model

The ONNX model is proprietary SteelSeries / A-Volute content, distributed as
part of the publicly available SteelSeries GG software. It is included here for
interoperability and personal use. It is **not** covered by this project's
license; do not redistribute it or use it commercially without permission.
This project is not affiliated with or endorsed by SteelSeries.

## Project layout

```
maun/
  __main__.py        entry point, device selection, cleanup
  engine.py          capture → model → playback pipeline
  model.py           ONNX Runtime wrapper + recurrent state
  dsp.py             STFT / overlap-add
  devices.py         platform-neutral audio API
  backends/
    base.py          backend interface + stream command types
    pulse.py         PipeWire / PulseAudio (Linux)
    windows.py       PortAudio / WASAPI cable detection (Windows)
  audio_bridge.py    PortAudio capture/playback subprocess (Windows)
  paths.py           config and recording locations per OS
  selftest.py        monitoring + WAV recording helpers
  web.py             local HTTP API
  static/index.html  UI
models/rvox_clean.onnx
setup.sh, run.sh     Linux
setup.bat, run.bat   Windows
packaging/maun.service
```
