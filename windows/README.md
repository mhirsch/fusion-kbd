# fusion-kbd for Windows

Windows port of the fusion-kbd RGB keyboard controller for Gigabyte
AERO / AORUS laptops with the `1044:7a3f` (Chu Yuen / Gigabyte Fusion)
keyboard controller. For the Linux implementation and the repository
layout, see the [main README](../README.md).

**No driver replacement required.** Unlike most tools for this hardware,
this uses Windows' native HID stack — no Zadig, no WinUSB, no kernel
driver swapping. If Gigabyte Control Center doesn't work on your machine,
this is a lightweight alternative.

## Tested on

- Gigabyte AERO 15 OLED XB — Windows 11 x64

## What's in this folder

| File | What it does |
|---|---|
| `fusionkbd.py` | The CLI. Sets modes and colours. This is the one you want first. |
| `fusionkbd_daemon.py` | Optional background daemon: hotkeys + on-screen display. |
| `fusionkbd_hotkeys.py` | Console-only subset of the daemon (no OSD, no style keys). |
| `fusionkbd_watch.py` | Reacts to the EC's own Fn+Left / Fn+Right style changes. |
| `install-hotkeys-task.ps1` | Registers the daemon as a logon task. |
| `tools/` | HID probes and superseded scripts, kept for reference. |

The build files — `fusionkbd.spec` and `fusion-kbd.ico` — live at the
repository root.

---

# 1. The CLI

## Option 1: standalone exe (no Python needed)

Download `fusionkbd.exe` from the [Releases page](../../releases) and run
it from a terminal (PowerShell or cmd):

```powershell
fusionkbd.exe neon
```

> **Note:** Windows Defender / SmartScreen may warn about the exe the
> first time — this is a common false positive with PyInstaller-built
> binaries. The source it's built from is `fusionkbd.py` in this folder;
> you can always run the script directly instead (Option 2).

## Option 2: run the Python script

Requires Python 3.8+ ([python.org](https://python.org)).

```powershell
pip install hidapi
python fusionkbd.py neon
```

## Usage

```powershell
# Named static colours
fusionkbd.exe red
fusionkbd.exe white

# Preset modes (optionally: colour, brightness 0-50, speed 1-10)
fusionkbd.exe breathing blue
fusionkbd.exe neon
fusionkbd.exe rainbow
fusionkbd.exe marquee green 40 8

# Custom hex colours (per-key RGB)
fusionkbd.exe solid FF6600
fusionkbd.exe alternate FF0000 0000FF
fusionkbd.exe gradient FF0000 0000FF

# Backlight off
fusionkbd.exe off
```

**Modes:** `static` `breathing` `fade` `marquee` `ripple` `flash`
`neon` `rainbow` `raindrop` `circle` `hedge` `rotate`

**Named colours:** `red` `green` `yellow` `blue` `purple` `aqua` `white`

Notes:

- `fade`, `flash`, and `ripple` are **keypress-reactive** — they light up
  when you type.
- `wave` (mode 3) is not supported by this controller's firmware.

## Persistence

The controller forgets its settings across a reboot, so persistence is
done host-side. Add `--save` to any command to store it, then run with no
arguments to replay it:

```powershell
fusionkbd.exe gradient FF0000 0000FF --save
fusionkbd.exe                          # applies the saved default
```

The saved command lives in `%APPDATA%\fusion-kbd\config.json`.

To apply it automatically at logon, either add a Task Scheduler task that
runs `fusionkbd.exe` with no arguments, or install the hotkey daemon below
with `--restore`, which does the same thing on startup.

*(On Linux this is handled by the `fusion-kbd` systemd service instead —
see the main README.)*

---

# 2. Optional: the hotkey daemon

`fusionkbd_daemon.py` runs in the background and puts the things the Fn
keys should have done onto real shortcuts, with an on-screen display:

```
ctrl+alt+Up / Down      keyboard backlight   +/- 10%
ctrl+alt+F4 / F3        screen brightness    +/- 10%
ctrl+alt+Right / Left   keyboard style       next / previous
ctrl+alt+F12            enable / disable every other hotkey
ctrl+alt+shift+F12      quit the daemon
Fn+Left / Fn+Right      EC-driven style change — detected and announced
Fn+Space                remapped onto the keyboard ladder (--watch-fn-space)
```

```powershell
pip install hidapi pywin32
pythonw fusionkbd_daemon.py --watch-fn-space --restore
```

Useful flags: `--step N` (percent per press), `--no-osd`, `--screen-backend
wmi|gamma|auto`, `--grab-f-keys`, `--modifiers ctrl+shift`. Run with
`--help` for the full list.

## Run it at logon

```powershell
.\install-hotkeys-task.ps1
.\install-hotkeys-task.ps1 -Arguments "--watch-fn-space --grab-f-keys"
.\install-hotkeys-task.ps1 -Uninstall
```

This registers a Scheduled Task, not a Windows service. Services run in
session 0, isolated from the interactive desktop: `RegisterHotKey` there
binds to session 0's input queue and never sees your keystrokes, and an OSD
drawn from session 0 is invisible. It has to be a per-user process in your
own session.

If it doesn't appear to start, run the daemon once from a normal console
first — `pythonw` discards stderr.

## Lighter alternatives

- `fusionkbd_hotkeys.py` — the same brightness ladders without the OSD,
  the style keys or the tray behaviour. Console output only.
- `fusionkbd_watch.py` — doesn't add hotkeys at all; it watches the
  controller's feature report and reacts when the EC changes the style
  behind your back (`--policy follow` / `reassert` / `remap`).

## Screen brightness on OLED

`WmiMonitorBrightnessMethods` covers most laptop panels, but some OLED
machines dim in the panel or the graphics driver where that provider can't
reach. The scripts report which backend they got. `--screen-backend gamma`
applies a software gamma ramp instead: it always works, but it isn't real
dimming — black stays lit and colour accuracy suffers. Fine for late-night
use, not for colour work.

## A note on Fn+Up / Fn+Down

Those emit plain `VK_UP` / `VK_DOWN` with the same scancode and flags as the
bare arrow keys — the EC eats the Fn and passes an ordinary arrow through, so
nothing in the event says Fn was held. That's why the default shortcuts use
`ctrl+alt` instead: a low-level hook could catch Fn+Up, but only by breaking
the arrow keys for everything else. `tools/fn_probe.py` is what established
this; re-run it if your model behaves differently.

---

# 3. Building the exe yourself

From the **root** of this repository:

```powershell
pip install hidapi pyinstaller
pyinstaller fusionkbd.spec
```

The exe lands in `dist\fusionkbd.exe`. `build/` and `dist/` are gitignored.

Equivalent one-liner without the spec file:

```powershell
pyinstaller --onefile --name fusionkbd --icon fusion-kbd.ico windows/fusionkbd.py
```

If it fails at runtime with a hidapi import error, rebuild with
`--collect-all hid`.

---

# 4. How it works

The Fusion keyboard exposes a vendor HID collection (usage page
`0xFF01`). Preset modes are two 8-byte **feature reports** (an init
handshake, then the mode/colour/brightness/speed header with a
checksum). Custom per-key colour is a feature-report config header,
followed by a 512-byte payload sent as 8 × 64-byte **output reports**
on the same interface, then a commit header. Payload format is 128 key
slots × 4 bytes, ordered `0x00, R, G, B`.

Current state is readable from feature report `0x01`:

```
01 88 00 03 05 32 07 01
|  |  |  |  |  |  |  +- trailer
|  |  |  |  |  |  +---- colour
|  |  |  |  |  +------- brightness (0x32 = 50)
|  |  |  |  +---------- speed
|  |  |  +------------- mode index 1..13, wraps   <- the EC moves this
|  |  +---------------- reserved
|  +------------------- 0x88, read-back marker (0x08 | 0x80)
+---------------------- report id
```

The header checksum is `0xFF` minus the low byte of the sum of the first
seven bytes; the firmware silently drops headers whose checksum doesn't
match.

The protocol was worked out on Linux (see the main README) by adapting
[martin31821/fusion-kbd-controller](https://github.com/martin31821/fusion-kbd-controller),
then confirmed against the Windows HID stack — the two implementations put
the same bytes on the wire.
