#!/usr/bin/env python3
r"""
fusionkbd_brightness.py - step the keyboard backlight in 10% increments.

Why not Fn+Up/Fn+Down: the probe showed those emit plain VK_UP / VK_DOWN with
the same scancode and flags as the bare arrow keys. The EC eats the Fn and
passes an ordinary arrow through, so nothing in the event says Fn was held.
A hook could block them, but it would block the arrow keys too. That approach
is closed - the information is not there to act on.

Two that do work:

  1. A real modifier combination (default Ctrl+Alt+Up / Ctrl+Alt+Down) via
     RegisterHotKey. Windows delivers it to us and no one else, so there is
     nothing to block and no risk to the arrow keys.

  2. Fn+Space, which the EC handles itself but which *is* visible: it moves the
     brightness byte in feature report 0x01. We can watch for its coarse
     off/half/full cycle and immediately replace it with our own 10% ladder.

Brightness scale: observed values are 0x32 (50), 0x19 (25) and 0x00 (0), i.e.
full / half / off on a 0..50 range. So 10% is 5 units. Override with --max if
your other machine differs.

    pip install hidapi
    python fusionkbd_brightness.py
    python fusionkbd_brightness.py --watch-fn-space
    python fusionkbd_brightness.py --apply "fusionkbd.exe brightness {n}"

NOTE ON WRITES: by default this writes the state back over feature report 0x08,
mirroring the exact bytes the device reported with the read-marker cleared and
the brightness byte changed. That format is inferred, not documented. If it
misbehaves, use --apply to delegate the write to your own tool instead.
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import shlex
import subprocess
import sys
import threading
import time

try:
    import hid
except ImportError:
    sys.exit("Missing dependency. Run:  pip install hidapi")

VENDOR_ID = 0x1044
PRODUCT_ID = 0x7A3F
FUSION_USAGE_PAGE = 0xFF01

READ_REPORT = 0x01       # returns 01 88 00 mode speed bright colour 01
WRITE_REPORT = 0x08      # same payload, read marker cleared
STATE_LENGTH = 8
IDX_MARKER, IDX_MODE, IDX_SPEED, IDX_BRIGHT, IDX_COLOUR = 1, 3, 4, 5, 6

DEFAULT_MAX = 50         # 0x32 observed as the ceiling

user32 = ctypes.WinDLL("user32", use_last_error=True)
WM_HOTKEY = 0x0312
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 1, 2, 4, 8, 0x4000
VK_UP, VK_DOWN = 0x26, 0x28

MODIFIERS = {"ctrl": MOD_CONTROL, "alt": MOD_ALT,
             "shift": MOD_SHIFT, "win": MOD_WIN}

stop = threading.Event()


def parse_mods(text: str) -> int:
    value = MOD_NOREPEAT
    for part in text.lower().split("+"):
        part = part.strip()
        if part and part in MODIFIERS:
            value |= MODIFIERS[part]
        elif part:
            raise SystemExit(f"unknown modifier: {part}")
    return value


class Controller:
    def __init__(self, apply_template: str = ""):
        info = next((i for i in hid.enumerate(VENDOR_ID, PRODUCT_ID)
                     if i.get("usage_page") == FUSION_USAGE_PAGE), None)
        if info is None:
            raise SystemExit(
                f"No 0x{FUSION_USAGE_PAGE:04X} interface on "
                f"{VENDOR_ID:04x}:{PRODUCT_ID:04x}."
            )
        self.dev = hid.device()
        self.dev.open_path(info["path"])
        self.apply_template = apply_template
        self.lock = threading.Lock()
        self.expected: bytes | None = None   # suppress our own echo

    def read(self) -> bytes | None:
        try:
            data = bytes(self.dev.get_feature_report(READ_REPORT,
                                                     STATE_LENGTH + 1))
        except Exception:
            return None
        return data if len(data) >= STATE_LENGTH else None

    def brightness(self) -> int | None:
        state = self.read()
        return state[IDX_BRIGHT] if state else None

    def set_brightness(self, value: int) -> bool:
        with self.lock:
            if self.apply_template:
                command = self.apply_template.replace("{n}", str(value))
                try:
                    subprocess.run(shlex.split(command), check=False, timeout=10)
                    return True
                except Exception as exc:
                    print(f"    apply failed: {exc}")
                    return False

            state = self.read()
            if state is None:
                return False
            payload = bytearray(state[:STATE_LENGTH])
            payload[0] = WRITE_REPORT
            payload[IDX_MARKER] &= 0x7F      # 0x88 -> 0x08, clear read flag
            payload[IDX_BRIGHT] = value
            try:
                self.dev.send_feature_report(bytes(payload))
            except Exception as exc:
                print(f"    write failed: {exc}")
                return False
            # Remember what we just caused, so the watcher ignores it.
            echo = bytearray(state[:STATE_LENGTH])
            echo[IDX_BRIGHT] = value
            self.expected = bytes(echo)
            return True

    def close(self):
        try:
            self.dev.close()
        except Exception:
            pass


class Stepper:
    def __init__(self, ctrl: Controller, maximum: int, percent: int):
        self.ctrl = ctrl
        self.maximum = maximum
        self.step = max(1, round(maximum * percent / 100))
        current = ctrl.brightness()
        self.level = current if current is not None else maximum
        print(f"  brightness now {self.level} of {maximum} "
              f"({round(100 * self.level / maximum)}%), "
              f"step = {self.step} unit(s)")

    def nudge(self, direction: int) -> None:
        target = max(0, min(self.maximum, self.level + direction * self.step))
        if target == self.level:
            edge = "maximum" if direction > 0 else "minimum"
            print(f"  already at {edge} ({self.level})")
            return
        if self.ctrl.set_brightness(target):
            self.level = target
            print(f"  brightness -> {target} of {self.maximum} "
                  f"({round(100 * target / self.maximum)}%)")

    def set_absolute(self, value: int) -> None:
        if self.ctrl.set_brightness(value):
            self.level = value


def fn_space_watcher(stepper: Stepper, interval: float = 0.08) -> None:
    """Fn+Space cycles the EC's own coarse levels. Replace it with ours."""
    ctrl = stepper.ctrl
    previous = ctrl.read()
    while not stop.is_set():
        time.sleep(interval)
        current = ctrl.read()
        if current is None or previous is None or current == previous:
            previous = current or previous
            continue

        # Ignore the change we caused ourselves.
        if ctrl.expected and current[:STATE_LENGTH] == ctrl.expected:
            ctrl.expected = None
            previous = current
            continue

        if current[IDX_BRIGHT] != previous[IDX_BRIGHT]:
            was, now = previous[IDX_BRIGHT], current[IDX_BRIGHT]
            print(f"  Fn+Space: EC set {was} -> {now}; ", end="")
            # Off stays off; otherwise take one step up our own ladder,
            # wrapping back to the bottom at the top.
            if now == 0:
                stepper.level = 0
                print("treating as off")
            else:
                target = stepper.level + stepper.step
                if target > stepper.maximum:
                    target = stepper.step
                stepper.set_absolute(target)
                print(f"overriding to {target}")
        previous = ctrl.read() or current


def main() -> int:
    if sys.platform != "win32":
        return print("Windows only.") or 1

    parser = argparse.ArgumentParser()
    parser.add_argument("--modifiers", default="ctrl+alt",
                        help="modifier combo for the hotkeys (default ctrl+alt)")
    parser.add_argument("--step", type=int, default=10, help="percent per press")
    parser.add_argument("--max", type=int, default=DEFAULT_MAX,
                        help=f"raw value for 100%% (default {DEFAULT_MAX})")
    parser.add_argument("--apply", default="",
                        help="delegate writes, e.g. 'fusionkbd.exe brightness {n}'")
    parser.add_argument("--watch-fn-space", action="store_true",
                        help="also remap Fn+Space onto the same ladder")
    args = parser.parse_args()

    mods = parse_mods(args.modifiers)
    ctrl = Controller(args.apply)
    stepper = Stepper(ctrl, args.max, args.step)

    if not user32.RegisterHotKey(None, 1, mods, VK_UP):
        return print(f"could not register {args.modifiers}+Up: "
                     f"{ctypes.get_last_error()}") or 1
    if not user32.RegisterHotKey(None, 2, mods, VK_DOWN):
        user32.UnregisterHotKey(None, 1)
        return print(f"could not register {args.modifiers}+Down: "
                     f"{ctypes.get_last_error()}") or 1

    print(f"\n  {args.modifiers}+Up   brighter by {args.step}%")
    print(f"  {args.modifiers}+Down  dimmer by {args.step}%")

    watcher = None
    if args.watch_fn_space:
        watcher = threading.Thread(target=fn_space_watcher,
                                   args=(stepper,), daemon=True)
        watcher.start()
        print("  Fn+Space           remapped onto the same ladder")

    print("\n  Ctrl+C to stop.\n")

    msg = wt.MSG()
    try:
        while not stop.is_set():
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                if msg.message == WM_HOTKEY:
                    stepper.nudge(1 if msg.wParam == 1 else -1)
            time.sleep(0.01)
    except KeyboardInterrupt:
        pass

    stop.set()
    user32.UnregisterHotKey(None, 1)
    user32.UnregisterHotKey(None, 2)
    if watcher:
        watcher.join(timeout=2.0)
    ctrl.close()
    print("\nstopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
