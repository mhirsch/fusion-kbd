# fusion-kbd for Windows

Windows port of the fusion-kbd RGB keyboard controller for Gigabyte
AERO / AORUS laptops with the `1044:7a3f` (Chu Yuen / Gigabyte Fusion)
keyboard controller.

**No driver replacement required.** Unlike most tools for this hardware,
this uses Windows' native HID stack — no Zadig, no WinUSB, no kernel
driver swapping. If Gigabyte Control Center doesn't work on your machine,
this is a lightweight alternative.

## Tested on

- Gigabyte AERO 15 OLED XB — Windows 11 x64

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

## Saving a default (`--save`)

The keyboard returns to its firmware default on every reboot. To make
your preferred setting stick, save it once:

```powershell
fusionkbd.exe gradient FF0000 0000FF --save
```

`--save` can be added to any command, and only stores it if the command
succeeded. From then on, running with **no arguments** reapplies it:

```powershell
fusionkbd.exe
Applying saved configuration
OK
```

The saved setting lives in `%APPDATA%\fusion-kbd\config.json` — it's
plain JSON if you ever want to check or edit what's stored.

### Apply automatically at logon

1. Press `Win+R`, type `shell:startup`, press Enter
2. Drop a shortcut to `fusionkbd.exe` into the folder that opens

That's it — the exe runs with no arguments at every logon and applies
your saved configuration. (A console window flashes briefly; harmless.)

## Building the exe yourself

```powershell
pip install hidapi pyinstaller
pyinstaller --onefile --name fusionkbd --icon fusion-kbd.ico windows/fusionkbd.py
```

The exe lands in `dist\fusionkbd.exe`. If it fails at runtime with a
hidapi import error, rebuild with `--collect-all hid`.

## How it works

The Fusion keyboard exposes a vendor HID collection (usage page
`0xFF01`). Preset modes are two 8-byte **feature reports** (an init
handshake, then the mode/colour/brightness/speed header with a
checksum). Custom per-key colour is a feature-report config header,
followed by a 512-byte payload sent as 8 × 64-byte **output reports**
on the same interface, then a commit header. Payload format is 128 key
slots × 4 bytes, ordered `0x00, R, G, B`.

The protocol was worked out on Linux (see the main README) by adapting
[martin31821/fusion-kbd-controller](https://github.com/martin31821/fusion-kbd-controller)
and verifying against the device's HID report descriptors.
