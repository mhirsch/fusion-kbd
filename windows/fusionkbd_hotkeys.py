#!/usr/bin/env python3
r"""
fusionkbd_hotkeys.py - one monitor for keyboard backlight and screen brightness.

Supersedes fusionkbd_brightness.py. Adds screen brightness on top of the
keyboard backlight stepping, both on the same 10% ladder.

What controls what:

  ctrl+alt+Up / Down    keyboard backlight  +/- 10%   (Fusion HID)
  ctrl+alt+F3  / F4     screen brightness   -/+ 10%   (WMI)
  Fn+Space              remapped onto the keyboard ladder (--watch-fn-space)

On Fn+F3 / Fn+F4
----------------
Those may emit plain VK_F3 / VK_F4 with nothing to distinguish the Fn, exactly
as Fn+Up/Down turned out to. Check first with tools/fn_probe.py: press plain F3,
then Fn+F3, and compare scan and flags.

  * different  -> we could match on the difference; tell me what you see.
  * identical  -> --grab-f-keys installs a hook that takes plain F3 and F4
                  globally. That gives you the behaviour you asked for, but
                  F3 and F4 stop reaching every other application. Your call;
                  it is off by default.

Screen brightness on OLED
-------------------------
WmiMonitorBrightnessMethods covers most laptop panels, but some OLED machines
dim in the panel or the graphics driver where that provider cannot reach. The
script reports which backend it got. --fallback gamma applies a software gamma
ramp instead: it always works, but it is not real dimming - black stays lit and
colour accuracy suffers. Fine for late-night use, not for colour work.

    pip install hidapi pywin32
    python fusionkbd_hotkeys.py
    python fusionkbd_hotkeys.py --watch-fn-space
    python fusionkbd_hotkeys.py --grab-f-keys        # after probing
    python fusionkbd_hotkeys.py --screen-only        # skip the keyboard side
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

# ------------------------------------------------------------------ win32 api

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
HHOOK = wt.HANDLE
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)
user32.SetWindowsHookExW.restype = HHOOK
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC,
                                     wt.HINSTANCE, wt.DWORD]
user32.CallNextHookEx.restype = LRESULT
user32.CallNextHookEx.argtypes = [HHOOK, ctypes.c_int, wt.WPARAM, wt.LPARAM]
user32.UnhookWindowsHookEx.argtypes = [HHOOK]
kernel32.GetModuleHandleW.restype = wt.HMODULE
kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]

WH_KEYBOARD_LL = 13
WM_HOTKEY = 0x0312
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 1, 2, 4, 8, 0x4000
VK_UP, VK_DOWN, VK_F3, VK_F4 = 0x26, 0x28, 0x72, 0x73
MODIFIERS = {"ctrl": MOD_CONTROL, "alt": MOD_ALT,
             "shift": MOD_SHIFT, "win": MOD_WIN}

HOTKEY_KBD_UP, HOTKEY_KBD_DOWN, HOTKEY_SCR_UP, HOTKEY_SCR_DOWN = 1, 2, 3, 4

stop = threading.Event()


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wt.DWORD), ("scanCode", wt.DWORD),
                ("flags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.POINTER(wt.ULONG))]


def parse_mods(text: str) -> int:
    value = MOD_NOREPEAT
    for part in (p.strip() for p in text.lower().split("+")):
        if not part:
            continue
        if part not in MODIFIERS:
            raise SystemExit(f"unknown modifier: {part}")
        value |= MODIFIERS[part]
    return value


# ------------------------------------------------------------ screen backend

class ScreenWmi:
    """Real backlight control through the standard WMI brightness provider."""

    name = "WMI (WmiMonitorBrightnessMethods)"

    def __init__(self):
        import win32com.client
        self.wmi = win32com.client.GetObject(r"winmgmts:\\.\root\WMI")
        methods = list(self.wmi.InstancesOf("WmiMonitorBrightnessMethods"))
        if not methods:
            raise RuntimeError("no WmiMonitorBrightnessMethods instance")
        self.methods = methods[0]
        self.path = self.methods.Path_.Path
        self.method_class = self.wmi.Get("WmiMonitorBrightnessMethods")
        self.levels = self._supported()

    def _supported(self) -> list[int]:
        """Supported brightness steps.

        WmiMonitorBrightness.Level is a fixed-size array; only the first
        LevelCount entries are meaningful and the tail is padding. Taking the
        whole array would fold those zeros in as if they were real steps.
        """
        try:
            info = list(self.wmi.InstancesOf("WmiMonitorBrightness"))[0]
            raw = list(info.Level or [])
            count = int(getattr(info, "LevelCount", 0) or 0)
            if 0 < count <= len(raw):
                raw = raw[:count]
            levels = sorted({int(v) for v in raw})
            return levels or list(range(101))
        except Exception:
            return list(range(101))

    def get(self) -> int:
        info = list(self.wmi.InstancesOf("WmiMonitorBrightness"))[0]
        return int(info.CurrentBrightness)

    def set(self, percent: int) -> None:
        # Some panels expose only a handful of discrete steps.
        target = int(min(self.levels, key=lambda l: abs(l - percent)))

        # WmiSetBrightness takes (uint64 Timeout, uint8 Brightness). A
        # late-bound call hands WMI two untyped ints, which the provider
        # rejects with 0x80041008 "Invalid parameter". Spawning the
        # InParameters instance and assigning the properties gives the
        # arguments their declared types.
        last_error = None
        for timeout in (0, 1):
            try:
                params = (self.method_class.Methods_("WmiSetBrightness")
                          .InParameters.SpawnInstance_())
                params.Timeout = timeout
                params.Brightness = target
                self.wmi.ExecMethod(self.path, "WmiSetBrightness", params)
                return
            except Exception as exc:
                last_error = exc

        # Last resort: the late-bound form, in case this provider wants it.
        try:
            self.methods.WmiSetBrightness(1, target)
            return
        except Exception as exc:
            last_error = exc
        raise RuntimeError(f"WmiSetBrightness({target}) rejected: {last_error}")


class ScreenGamma:
    """Software dimming. Always available, but not real backlight control."""

    name = "gamma ramp (software dimming)"

    def __init__(self):
        self.hdc = user32.GetDC(None)
        if not self.hdc:
            raise RuntimeError("could not get a device context")
        self.level = 100

    def get(self) -> int:
        return self.level

    def set(self, percent: int) -> None:
        percent = max(20, min(100, percent))   # below 20% is unusable
        ramp = (wt.WORD * 256 * 3)()
        scale = percent / 100.0
        for i in range(256):
            value = int(min(65535, i * 257 * scale))
            ramp[0][i] = ramp[1][i] = ramp[2][i] = value
        if not gdi32.SetDeviceGammaRamp(self.hdc, ctypes.byref(ramp)):
            raise RuntimeError("SetDeviceGammaRamp rejected "
                               "(driver may not allow it)")
        self.level = percent


def make_screen_backend(prefer: str):
    if prefer != "gamma":
        try:
            backend = ScreenWmi()
            print(f"  screen backend: {backend.name}")
            if len(backend.levels) < 20:
                print(f"    panel exposes {len(backend.levels)} discrete "
                      f"level(s); steps snap to the nearest")
                print(f"    supported: {backend.levels}")
            return backend
        except Exception as exc:
            print(f"  WMI brightness unavailable: {exc}")
            if prefer == "wmi":
                return None
            print("  falling back to gamma")
    try:
        backend = ScreenGamma()
        print(f"  screen backend: {backend.name}")
        return backend
    except Exception as exc:
        print(f"  gamma fallback failed too: {exc}")
        return None


# ---------------------------------------------------------- keyboard backend

VENDOR_ID, PRODUCT_ID, FUSION_USAGE_PAGE = 0x1044, 0x7A3F, 0xFF01
READ_REPORT, WRITE_REPORT, STATE_LENGTH = 0x01, 0x08, 8
IDX_MARKER, IDX_MODE, IDX_SPEED, IDX_BRIGHT, IDX_COLOUR = 1, 3, 4, 5, 6
DEFAULT_KBD_MAX = 50


def header_checksum(packet) -> int:
    """0xFF minus the low byte of the sum of the first seven bytes. The
    firmware silently drops headers whose checksum does not match."""
    return 0xFF - (sum(packet[:7]) & 0xFF)


def make_header(kind, mode, speed, brightness, colour, reserved) -> bytes:
    packet = bytearray((kind, 0x00, mode, speed, brightness, colour,
                        reserved, 0x00))
    packet[7] = header_checksum(packet)
    return bytes(packet)


# Handshake windows/fusionkbd.py sends before every preset write; after a
# cold boot the controller ignores bare headers until it has seen this.
INIT_HEADER = make_header(0x08, 0x33, 0x05, 0x32, 0x02, 0x01)


class KeyboardBacklight:
    def __init__(self, apply_template: str = ""):
        import hid
        info = next((i for i in hid.enumerate(VENDOR_ID, PRODUCT_ID)
                     if i.get("usage_page") == FUSION_USAGE_PAGE), None)
        if info is None:
            raise RuntimeError("Fusion interface not found")
        self.dev = hid.device()
        self.dev.open_path(info["path"])
        self.apply_template = apply_template
        self.lock = threading.Lock()
        self.expected: bytes | None = None

    def read(self) -> bytes | None:
        try:
            data = bytes(self.dev.get_feature_report(READ_REPORT,
                                                     STATE_LENGTH + 1))
        except Exception:
            return None
        return data if len(data) >= STATE_LENGTH else None

    def get(self) -> int | None:
        state = self.read()
        return state[IDX_BRIGHT] if state else None

    def set(self, value: int) -> bool:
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
            mode = state[IDX_MODE] if state else 1
            speed = state[IDX_SPEED] if state else 5
            colour = state[IDX_COLOUR] if state else 7
            # A cold-booted controller reports zeros it will not accept back.
            if not 1 <= mode <= 13:
                mode = 1
            if not 1 <= speed <= 10:
                speed = 5
            if not 0 <= colour <= 7:
                colour = 7
            real = make_header(WRITE_REPORT, mode, speed, value, colour, 0x00)
            try:
                # hidapi returns a negative count on failure, no exception.
                ok = (self.dev.send_feature_report(b"\x00" + INIT_HEADER) > 0
                      and self.dev.send_feature_report(b"\x00" + real) > 0)
            except Exception as exc:
                print(f"    write failed: {exc}")
                return False
            if not ok:
                print("    write rejected (send_feature_report returned <= 0)")
                return False
            if state is not None:
                echo = bytearray(state[:STATE_LENGTH])
                echo[IDX_MODE], echo[IDX_SPEED] = mode, speed
                echo[IDX_BRIGHT], echo[IDX_COLOUR] = value, colour
                self.expected = bytes(echo)
            return True

    def close(self):
        try:
            self.dev.close()
        except Exception:
            pass


# -------------------------------------------------------------------- ladder

class Ladder:
    """Percentage stepping over a backend with an arbitrary raw maximum."""

    def __init__(self, label: str, backend, maximum: int, percent: int,
                 minimum: int = 0):
        self.label = label
        self.backend = backend
        self.maximum = maximum
        self.minimum = minimum
        self.step = max(1, round(maximum * percent / 100))
        current = backend.get()
        self.level = current if current is not None else maximum

    def report(self) -> str:
        pct = round(100 * self.level / self.maximum) if self.maximum else 0
        return f"{self.label}: {self.level}/{self.maximum} ({pct}%)"

    def nudge(self, direction: int) -> None:
        target = max(self.minimum,
                     min(self.maximum, self.level + direction * self.step))
        if target == self.level:
            print(f"  {self.label} already at "
                  f"{'maximum' if direction > 0 else 'minimum'} ({self.level})")
            return
        try:
            ok = self.backend.set(target)
        except Exception as exc:
            print(f"  {self.label} set failed: {exc}")
            return
        if ok is not False:
            self.level = target
            print(f"  {self.report()}")

    def set_absolute(self, value: int) -> None:
        try:
            if self.backend.set(value) is not False:
                self.level = value
        except Exception as exc:
            print(f"  {self.label} set failed: {exc}")


def fn_space_watcher(ladder: Ladder, interval: float = 0.08) -> None:
    backend = ladder.backend
    previous = backend.read()
    while not stop.is_set():
        time.sleep(interval)
        current = backend.read()
        if current is None or previous is None or current == previous:
            previous = current or previous
            continue
        if backend.expected and current[:STATE_LENGTH] == backend.expected:
            backend.expected = None
            previous = current
            continue
        if current[IDX_BRIGHT] != previous[IDX_BRIGHT]:
            was, now = previous[IDX_BRIGHT], current[IDX_BRIGHT]
            print(f"  Fn+Space: EC set {was} -> {now}; ", end="")
            if now == 0:
                ladder.level = 0
                print("treating as off")
            else:
                target = ladder.level + ladder.step
                if target > ladder.maximum:
                    target = ladder.step
                ladder.set_absolute(target)
                print(f"overriding to {target}")
        previous = backend.read() or current


# ----------------------------------------------------------------- f-key hook

_hook_ref = None
_hook_handle = None


def install_f_key_hook(screen: Ladder | None):
    """Grab plain F3/F4. Only sane if the probe showed Fn+F3 is identical."""
    global _hook_ref, _hook_handle

    def proc(nCode, wParam, lParam):
        if nCode >= 0 and screen is not None:
            kb = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            if kb.vkCode in (VK_F3, VK_F4) and not (kb.flags & 0x10):
                if wParam in (0x0100, 0x0104):      # act on key-down only
                    screen.nudge(-1 if kb.vkCode == VK_F3 else 1)
                return 1                            # swallow both edges
        return user32.CallNextHookEx(None, nCode, wParam, lParam)

    _hook_ref = HOOKPROC(proc)
    _hook_handle = user32.SetWindowsHookExW(
        WH_KEYBOARD_LL, _hook_ref, kernel32.GetModuleHandleW(None), 0)
    if not _hook_handle:
        print(f"  !! hook failed: {ctypes.get_last_error()}")
        return False
    return True


# ---------------------------------------------------------------------- main

def main() -> int:
    if sys.platform != "win32":
        return print("Windows only.") or 1

    parser = argparse.ArgumentParser()
    parser.add_argument("--modifiers", default="ctrl+alt")
    parser.add_argument("--step", type=int, default=10, help="percent per press")
    parser.add_argument("--kbd-max", type=int, default=DEFAULT_KBD_MAX)
    parser.add_argument("--apply", default="",
                        help="delegate keyboard writes, {n} = raw value")
    parser.add_argument("--watch-fn-space", action="store_true")
    parser.add_argument("--grab-f-keys", action="store_true",
                        help="take plain F3/F4 globally (see the notes above)")
    parser.add_argument("--screen-backend", choices=("auto", "wmi", "gamma"),
                        default="auto")
    parser.add_argument("--screen-only", action="store_true")
    parser.add_argument("--keyboard-only", action="store_true")
    args = parser.parse_args()

    mods = parse_mods(args.modifiers)
    print()

    screen_ladder = None
    if not args.keyboard_only:
        backend = make_screen_backend(args.screen_backend)
        if backend:
            screen_ladder = Ladder("screen", backend, 100, args.step, minimum=10)
            print(f"  {screen_ladder.report()}")

    kbd_ladder = None
    kbd_backend = None
    if not args.screen_only:
        try:
            kbd_backend = KeyboardBacklight(args.apply)
            kbd_ladder = Ladder("keyboard", kbd_backend, args.kbd_max, args.step)
            print(f"  {kbd_ladder.report()}")
        except Exception as exc:
            print(f"  keyboard backlight unavailable: {exc}")

    if screen_ladder is None and kbd_ladder is None:
        return print("\nNothing to control. Stopping.") or 1

    registered = []
    if kbd_ladder:
        for hid_, vk, label in ((HOTKEY_KBD_UP, VK_UP, "Up"),
                                (HOTKEY_KBD_DOWN, VK_DOWN, "Down")):
            if user32.RegisterHotKey(None, hid_, mods, vk):
                registered.append(hid_)
            else:
                print(f"  !! could not register {args.modifiers}+{label}")
    if screen_ladder and not args.grab_f_keys:
        for hid_, vk, label in ((HOTKEY_SCR_DOWN, VK_F3, "F3"),
                                (HOTKEY_SCR_UP, VK_F4, "F4")):
            if user32.RegisterHotKey(None, hid_, mods, vk):
                registered.append(hid_)
            else:
                print(f"  !! could not register {args.modifiers}+{label}")

    hooked = False
    if args.grab_f_keys and screen_ladder:
        hooked = install_f_key_hook(screen_ladder)

    print()
    if kbd_ladder:
        print(f"  {args.modifiers}+Up / Down   keyboard backlight +/- {args.step}%")
    if screen_ladder:
        if hooked:
            print(f"  F3 / F4 (plain)      screen brightness -/+ {args.step}%")
            print("     !! F3 and F4 are now taken globally")
        else:
            print(f"  {args.modifiers}+F3 / F4     screen brightness -/+ {args.step}%")
    watcher = None
    if args.watch_fn_space and kbd_ladder:
        watcher = threading.Thread(target=fn_space_watcher,
                                   args=(kbd_ladder,), daemon=True)
        watcher.start()
        print("  Fn+Space             remapped onto the keyboard ladder")
    print("\n  Ctrl+C to stop.\n")

    msg = wt.MSG()
    try:
        while not stop.is_set():
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                if msg.message == WM_HOTKEY:
                    which = msg.wParam
                    if which == HOTKEY_KBD_UP and kbd_ladder:
                        kbd_ladder.nudge(1)
                    elif which == HOTKEY_KBD_DOWN and kbd_ladder:
                        kbd_ladder.nudge(-1)
                    elif which == HOTKEY_SCR_UP and screen_ladder:
                        screen_ladder.nudge(1)
                    elif which == HOTKEY_SCR_DOWN and screen_ladder:
                        screen_ladder.nudge(-1)
            time.sleep(0.01)
    except KeyboardInterrupt:
        pass

    stop.set()
    for hid_ in registered:
        user32.UnregisterHotKey(None, hid_)
    if _hook_handle:
        user32.UnhookWindowsHookEx(_hook_handle)
    if watcher:
        watcher.join(timeout=2.0)
    if kbd_backend:
        kbd_backend.close()
    print("\nstopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())