# ZorTune – Real-time voice changer (Windows)

Processes your microphone with an effect and sends it to the **VB-Cable** virtual microphone.
In your game / Discord you select **CABLE Output** as the microphone.
ZorTune **never touches** Windows sound settings or default devices.

## 1. Installing VB-Cable

1. Download **VBCABLE_Driver_Pack** from https://vb-audio.com/Cable/ and extract the zip.
2. Right-click `VBCABLE_Setup_x64.exe` → **Run as administrator** → *Install Driver*.
3. Restart your PC.
4. You now have two new devices:
   - **CABLE Input** (playback device) → ZorTune sends the processed voice here.
   - **CABLE Output** (recording device) → games / Discord use this as the microphone.

> You do not need to change your Windows default devices.

## 2. Setup and running

Requires Python 3.10+ (from python.org, with "Add to PATH" checked).

```bat
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe zortune.py
```

On first launch the console asks for three devices and saves them to `config.json`:

1. **Input**: your real microphone
2. **Output**: `CABLE Input (VB-Audio Virtual Cable)` (suggested automatically, just press Enter)
3. **Monitor**: the headphones you want to hear yourself on (Enter = Windows default output)

To change devices later: `.venv\Scripts\python.exe zortune.py --setup`

## 3. Selecting the microphone in Discord / games

- **Discord**: User Settings → Voice & Video → *Input Device* = **CABLE Output (VB-Audio Virtual Cable)**.
  On the same page, turning off *Noise Suppression (Krisp)* and *Echo Cancellation* is recommended so
  they don't mangle the effects.
- **Games**: In the game's audio / voice chat settings, select **CABLE Output** as the microphone.
  If the game has no device selection it uses the Windows default microphone; in that case you have to
  change the default yourself (ZorTune deliberately doesn't).

## 4. Hotkeys (global, work while a game is focused)

Effects are **toggles** and can be combined (e.g. deep voice + echo, robot + deep voice):

| Key | Action |
|-----|--------|
| F1 | All effects off (clean voice) |
| F2 | Toggle deep voice (pitch down) |
| F3 | Toggle high voice (pitch up) |
| F4 | Toggle robot |
| F5 | Toggle echo |
| F6 / F7 | Decrease / increase the level of the most recently enabled effect |
| F8 | Toggle monitor (hear yourself in your headphones) |

Deep and high voice cancel each other out, so enabling one turns the other off. Active effects are
applied in a fixed order: pitch → robot → echo (so the echo repeats the already-processed voice).

What F6/F7 change: semitones for deep/high voice, modulation frequency for robot, delay time for echo.
The effect F6/F7 currently controls is marked with `<- F6/F7` and its value is shown next to the F6/F7 row.

The console shows a fixed status panel instead of scrolling log lines: active effects and the monitor are
highlighted in green. Every change also plays a short beep; the tray icon shows the active effect's
color/letter (or the number of active effects when several are on), and its tooltip lists them.
Right-click the tray icon → **Çıkış** (Exit) to quit.

Keys are passed through to the game (not blocked). If F1–F8 are bound to something in your game,
change the hotkeys.

### Changing hotkeys / settings

`config.json` (created next to the app):

```json
{
  "hotkeys": {
    "clean": "f1", "deep": "f2", "high": "f3", "robot": "f4", "echo": "f5",
    "level_down": "f6", "level_up": "f7", "monitor": "f8"
  },
  "levels": { "deep": -4, "high": 4, "robot": 60, "echo": 0.25 },
  "beep": true,
  "samplerate": 48000,
  "blocksize": 256
}
```

- Combinations work too: `"ctrl+alt+1"`, `"shift+f2"`, etc. Use `""` to disable a hotkey.
- `levels`: the starting level of each effect.
- `beep: false` disables the beep (the beep plays on the Windows default output, it does not go to Discord).
- `blocksize`: smaller means lower latency; if the audio crackles, set it to 512.

## 5. Hotkeys don't work in a game?

If the game runs **as administrator**, Windows does not let non-elevated programs listen to keys in its
window. Run ZorTune as administrator as well: right-click the command prompt (or `ZorTune.exe`) →
**Run as administrator**.

> Note: some anti-cheat systems may dislike global keyboard hooks; use at your own risk in competitive
> online games.

## 6. About latency

- Audio is processed through WASAPI in 256-sample (≈5 ms) blocks; the estimated latency is printed at startup.
- WASAPI shared mode has a floor of about 22 ms per device, so the total is roughly 55 ms
  (about 70 ms with the pitch effects), plus VB-Cable's own buffer.
- Pitch shifting uses a lightweight delay-line pitch shifter instead of `pedalboard.PitchShift`
  (Rubber Band): Rubber Band sounds cleaner but adds more than 50 ms of latency on its own.
  The echo effect uses `pedalboard.Delay`.
- The audio streams run on their own threads; if the hotkeys or tray hang, the audio keeps going.
  On buffer overflow or underrun the buffer recovers by itself and the app does not crash.

## 7. Building a single .exe (optional)

```bat
.venv\Scripts\python.exe -m pip install pyinstaller
.venv\Scripts\pyinstaller.exe --onefile --name ZorTune --collect-all pedalboard --hidden-import pystray._win32 zortune.py
```

Output: `dist\ZorTune.exe`. `config.json` is created next to the exe. Don't use `--noconsole`, since
the first-run device selection happens in the console.
