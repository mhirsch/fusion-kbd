# fusion-kbd

RGB keyboard backlight controller for Gigabyte AERO / AORUS laptops,
targeting the `1044:7a3f` Chu Yuen Enterprise / Gigabyte Fusion controller.

**Linux and Windows implementations live in this one repo.** They speak the
same protocol but are separate programs: the Linux side is C + libusb with a
`kb` shell command and systemd restore; the Windows side is Python on the
native HID stack — no Zadig, no WinUSB, no driver replacement.

| | Linux | Windows |
|---|---|---|
| Implementation | C (libusb) + shell | Python (hidapi) |
| Entry point | `kb` | `fusionkbd.exe` / `fusionkbd.py` |
| Install | `sudo ./install.sh` | download the exe, or `pip install hidapi` |
| Persistence | systemd service, `/var/lib/fusion-kbd/state` | `--save` to `%APPDATA%\fusion-kbd\config.json` |
| Extras | GNOME Shell extension, GUI settings | hotkey daemon with on-screen display |
| Full docs | this file, below | [`windows/README.md`](windows/README.md) |

Reverse-engineered from [martin31821/fusion-kbd-controller](https://github.com/martin31821/fusion-kbd-controller),
extended with a user-friendly command, persistent state and boot restore.

## Tested on

- Gigabyte AERO 15 Studio XB — Ubuntu 24.04
- Gigabyte AERO 15 OLED XB — Windows 11 x64

## Known compatible device IDs

- `1044:7a3f` — Gigabyte AERO 15 SA, AERO 15 Studio XB, AERO 17 XD

## Repository layout

```
src/            Linux: C sources (fusion-setmode, fusion-setcustom)
scripts/        Linux: the kb command and payload builder
systemd/        Linux: boot-restore service
gui/            Linux: GTK4 settings app, privileged helper, launcher, seed profiles
extension/      Linux: GNOME Shell Quick Settings extension
polkit/         Linux: polkit rule scoping passwordless root to the helper
install.sh      Linux installer (CLI)
install-gui.sh  Linux installer (GUI + extension), run after install.sh
uninstall.sh    Linux uninstaller (removes both)

windows/        Windows: fusionkbd.py CLI, hotkey daemon, Task Scheduler installer
windows/tools/  Windows: HID probes and superseded scripts, kept for reference
fusionkbd.spec  PyInstaller spec for building windows/fusionkbd.py into an exe
fusion-kbd.ico  Icon embedded in the exe
fusion-kbd.svg  Source artwork for the icon
```

Nothing is shared between the two trees at build time, so you only need the
toolchain for the platform you are building.

---

# Linux

## Requirements

- Ubuntu / Debian (or any distro with `apt`)
- `libusb-1.0`
- `gcc`
- Root access (libusb requires detaching the kernel HID driver)

## Install

```bash
git clone https://github.com/magoomby/fusion-kbd.git
cd fusion-kbd
sudo ./install.sh
```

That gives you the `kb` command and the boot-restore service. For the
graphical side — a GTK4 settings app and a GNOME Quick Settings tile — run
the second installer afterwards:

```bash
sudo ./install-gui.sh
```

It installs the app, a privileged helper, a polkit rule scoped to that one
helper (so profile switching doesn't prompt for a password), and the Shell
extension. Enable the tile after logging out and back in:

```bash
gnome-extensions enable fusion-kbd@fusionkbd.local
```

Requires GNOME 45–47 for the extension; the settings app itself works on any
desktop with GTK4 and libadwaita.

## Usage

```bash
kb red                       # static red
kb white                     # static white
kb breathing blue            # breathing blue
kb neon                      # rainbow neon cycle
kb rainbow                   # rainbow marquee
kb rotate                    # rotating colors
kb hedge                     # hedge effect
kb raindrop                  # raindrop effect
kb circle                    # circle marquee
kb marquee                   # marquee snake
kb ripple red                # ripple on keypress (red)
kb flash green               # flash on keypress (green)
kb fade blue                 # fade on keypress (blue)
kb breathing red 30 3        # breathing red, brightness 30, speed 3
kb solid RRGGBB              # all keys one hex color: F4BB22
kb alternate '#RGB1' '#RGB2' # alternate two colors: '#4400BB' '#AA55BB'
kb gradient RRGGBB '#RGB'    # gradient across keys: 2299FF '#DD9944'
kb custom-file <file.bin>    # raw 512-byte payload
kb --last                    # reapply last saved setting
kb --help                    # full usage
```

> **NOTE:** If you want to use a hash character you need to wrap the value in quotes.

## Brightness and speed

- Brightness: 0–50 (default 50)
- Speed: 1–10 (default 5)

```bash
kb breathing blue 40 8       # brightness 40, speed 8
```

## Persistence

Your last `kb` command is saved to `/var/lib/fusion-kbd/state` and
automatically reapplied at boot via the `fusion-kbd` systemd service.

## Uninstall

```bash
sudo ./uninstall.sh
```

Removes the CLI, the service, the state directory, and the GUI/extension if
`install-gui.sh` was run.

---

# Windows

Full documentation is in **[`windows/README.md`](windows/README.md)**. In short:

```powershell
# Option 1 - standalone exe, no Python needed (see the Releases page)
fusionkbd.exe neon

# Option 2 - run the script
pip install hidapi
python windows\fusionkbd.py neon
```

`--save` stores a command as the default; running with no arguments replays it,
which is what makes a logon task enough for persistence on Windows.

There is also an optional hotkey daemon (`windows/fusionkbd_daemon.py`) that
puts keyboard backlight, screen brightness and style cycling on `ctrl+alt`
shortcuts with an on-screen display, installable as a logon task via
`windows/install-hotkeys-task.ps1`.

## Building the Windows exe

From the repository root, on Windows:

```powershell
pip install hidapi pyinstaller
pyinstaller fusionkbd.spec
```

The exe lands in `dist\fusionkbd.exe`. `build/` and `dist/` are gitignored.

---

## Modes not supported

- `wave` (mode 3) — produces no output on the `7a3f` controller, on either
  platform. Both implementations reject it with a clear message.

## Contributing

Protocol changes should land on both sides where they apply — the byte layout
is documented in `windows/README.md` ("How it works") and mirrored in
`src/setmode.c` / `src/setcustom.c`. If you get it working on another model,
a PR adding the device ID to the compatibility list above is welcome.

## Credits

- Protocol reverse-engineering: [martin31821/fusion-kbd-controller](https://github.com/martin31821/fusion-kbd-controller)
- Interface identification and `7a3f` adaptation: discovered via HID descriptor analysis

## License

See [LICENSE](LICENSE).
