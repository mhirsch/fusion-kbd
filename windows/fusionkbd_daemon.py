#!/usr/bin/env python3
r"""
fusionkbd_daemon.py - background hotkey daemon with an on-screen display.

  ctrl+alt+Up / Down      keyboard backlight   +/- 10%
  ctrl+alt+F4 / F3        screen brightness    +/- 10%
  ctrl+alt+Right / Left   keyboard style       next / previous
  ctrl+alt+F12            enable / disable every other hotkey
  ctrl+alt+shift+F12      quit the daemon
  Fn+Left / Fn+Right      EC-driven style change - detected and announced
  Fn+Space                remapped onto the keyboard ladder (--watch-fn-space)

Why this is not a Windows service
---------------------------------
Services run in session 0, isolated from the interactive desktop. RegisterHotKey
there binds to session 0's input queue and never sees your keystrokes, and an
OSD drawn from session 0 is invisible. This has to be a per-user process in your
own session; install-hotkeys-task.ps1 sets that up via Task Scheduler at logon.

Threading and COM
-----------------
WM_HOTKEY is delivered to the thread that registered the hotkey, so the worker
thread both registers and pumps its own message queue while tkinter owns the
main thread. That means WMI calls happen on a different thread from the one
that started up - and a pywin32 COM object belongs to the apartment that
created it. Using one cross-thread fails with an unhelpful "<unknown>.Method"
error. ScreenWmi therefore keeps a per-thread connection and calls
CoInitialize on each thread that touches it.

    pip install hidapi pywin32
    pythonw fusionkbd_daemon.py --watch-fn-space --restore
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import json
import os
import queue
import shlex
import subprocess
import sys
import threading
import time
import tkinter as tk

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
VK_LEFT, VK_UP, VK_RIGHT, VK_DOWN = 0x25, 0x26, 0x27, 0x28
VK_F3, VK_F4, VK_F12 = 0x72, 0x73, 0x7B
MODIFIERS = {"ctrl": MOD_CONTROL, "alt": MOD_ALT,
             "shift": MOD_SHIFT, "win": MOD_WIN}

(ID_KBD_UP, ID_KBD_DOWN, ID_SCR_DOWN, ID_SCR_UP,
 ID_MODE_NEXT, ID_MODE_PREV, ID_TOGGLE, ID_QUIT) = range(1, 9)

stop = threading.Event()
osd_queue: "queue.Queue[dict]" = queue.Queue()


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


def single_instance(name: str = "Global\\FusionKbdDaemon") -> bool:
    kernel32.CreateMutexW(None, wt.BOOL(True), name)
    return ctypes.get_last_error() != 183      # ERROR_ALREADY_EXISTS


def notify(text: str, percent: int | None = None) -> None:
    osd_queue.put({"text": text, "percent": percent})


def com_init() -> None:
    try:
        import pythoncom
        pythoncom.CoInitialize()
    except Exception:
        pass


# ------------------------------------------------------------- screen backend

class ScreenWmi:
    name = "WMI"

    def __init__(self):
        self._local = threading.local()
        conn = self._conn()
        self.levels = self._supported(conn)

    def _conn(self) -> dict:
        """One WMI connection per thread. COM objects do not cross apartments."""
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            return conn
        com_init()
        import win32com.client
        wmi = win32com.client.GetObject(r"winmgmts:\\.\root\WMI")
        methods = list(wmi.InstancesOf("WmiMonitorBrightnessMethods"))
        if not methods:
            raise RuntimeError("no WmiMonitorBrightnessMethods instance")
        conn = {"wmi": wmi,
                "obj": methods[0],
                "path": methods[0].Path_.Path,
                "cls": wmi.Get("WmiMonitorBrightnessMethods")}
        self._local.conn = conn
        return conn

    def _supported(self, conn: dict) -> list[int]:
        try:
            info = list(conn["wmi"].InstancesOf("WmiMonitorBrightness"))[0]
            raw = list(info.Level or [])
            count = int(getattr(info, "LevelCount", 0) or 0)
            if 0 < count <= len(raw):
                raw = raw[:count]
            return sorted({int(v) for v in raw}) or list(range(101))
        except Exception:
            return list(range(101))

    def get(self) -> int:
        conn = self._conn()
        info = list(conn["wmi"].InstancesOf("WmiMonitorBrightness"))[0]
        return int(info.CurrentBrightness)

    def set(self, percent: int) -> None:
        conn = self._conn()
        target = int(min(self.levels, key=lambda l: abs(l - percent)))
        last = None
        for timeout in (0, 1):
            try:
                params = (conn["cls"].Methods_("WmiSetBrightness")
                          .InParameters.SpawnInstance_())
                params.Timeout = timeout
                params.Brightness = target
                conn["wmi"].ExecMethod(conn["path"], "WmiSetBrightness", params)
                return
            except Exception as exc:
                last = exc
        try:
            conn["obj"].WmiSetBrightness(1, target)
            return
        except Exception as exc:
            last = exc
        raise RuntimeError(f"WmiSetBrightness({target}) rejected: {last}")


class ScreenGamma:
    name = "gamma"

    def __init__(self):
        self.hdc = user32.GetDC(None)
        if not self.hdc:
            raise RuntimeError("no device context")
        self.level = 100

    def get(self) -> int:
        return self.level

    def set(self, percent: int) -> None:
        percent = max(20, min(100, percent))
        ramp = (wt.WORD * 256 * 3)()
        for i in range(256):
            value = int(min(65535, i * 257 * percent / 100.0))
            ramp[0][i] = ramp[1][i] = ramp[2][i] = value
        if not gdi32.SetDeviceGammaRamp(self.hdc, ctypes.byref(ramp)):
            raise RuntimeError("driver refused SetDeviceGammaRamp")
        self.level = percent


# ----------------------------------------------------------- keyboard backend

VENDOR_ID, PRODUCT_ID, FUSION_USAGE_PAGE = 0x1044, 0x7A3F, 0xFF01
READ_REPORT, WRITE_REPORT, STATE_LENGTH = 0x01, 0x08, 8
IDX_MARKER, IDX_MODE, IDX_SPEED, IDX_BRIGHT, IDX_COLOUR = 1, 3, 4, 5, 6
DEFAULT_KBD_MAX = 50
MODE_MIN, MODE_MAX = 1, 13
SPEED_MIN, SPEED_MAX, DEFAULT_SPEED = 1, 10, 5
COLOUR_MIN, COLOUR_MAX, DEFAULT_COLOUR = 0, 7, 7


def header_checksum(packet) -> int:
    """Trailing byte the firmware validates: 0xFF minus the low byte of the
    sum of the first seven bytes. A header with a stale checksum - such as a
    read-back buffer with one byte poked - is silently discarded."""
    return 0xFF - (sum(packet[:7]) & 0xFF)


def make_header(kind: int, mode: int, speed: int, brightness: int,
                colour: int, reserved: int) -> bytes:
    packet = bytearray((kind, 0x00, mode, speed, brightness, colour,
                        reserved, 0x00))
    packet[7] = header_checksum(packet)
    return bytes(packet)


# Handshake windows/fusionkbd.py sends before every preset write. After a
# cold boot the controller ignores bare mode/brightness headers until it has
# seen this once, which is why hotkeys "worked" until the reboot.
INIT_HEADER = make_header(0x08, 0x33, 0x05, 0x32, 0x02, 0x01)

# Last state we successfully applied; --restore replays it at logon because
# the controller forgets everything over a power cycle.
STATE_FILE = os.path.join(
    os.environ.get("APPDATA", os.path.expanduser("~")),
    "fusion-kbd", "daemon_state.json")

# Fn+Space cycles the EC's own coarse levels - off, half, full - and nothing
# else. Any brightness value outside this set came from software, not the key.
FN_SPACE_LEVELS = (0, 25, 50)

# Best-effort names for the 13 presets. Rename to match what you actually see -
# these are the usual Fusion effect list, not something read off the device.
MODE_NAMES = {
    1: "Static", 2: "Breathing", 3: "Wave", 4: "Fade on keypress",
    5: "Marquee", 6: "Ripple", 7: "Flash on keypress", 8: "Neon",
    9: "Rainbow marquee", 10: "Raindrop", 11: "Circle marquee",
    12: "Hedge", 13: "Rotate",
}


def mode_name(index: int) -> str:
    return MODE_NAMES.get(index, f"Mode {index}")


class KeyboardBacklight:
    name = "fusion-hid"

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

    _FIELD_KEYS = {IDX_MODE: "mode", IDX_SPEED: "speed",
                   IDX_BRIGHT: "bright", IDX_COLOUR: "colour"}

    def _send(self, packet: bytes) -> None:
        """One feature write, framed as report id 0x00 + the 8-byte packet.

        hidapi signals failure with a negative return value, not an
        exception, so the result must be checked or failures are invisible.
        """
        result = self.dev.send_feature_report(b"\x00" + packet)
        if result is None or result <= 0:
            raise RuntimeError(f"feature write rejected (returned {result})")

    @staticmethod
    def _sanitise(fields: dict) -> dict:
        """Clamp header fields to values the firmware accepts. A cold-booted
        controller reports zeros that it will not take back as a command."""
        out = dict(fields)
        if not MODE_MIN <= out.get("mode", -1) <= MODE_MAX:
            out["mode"] = MODE_MIN
        if not SPEED_MIN <= out.get("speed", -1) <= SPEED_MAX:
            out["speed"] = DEFAULT_SPEED
        if not 0 <= out.get("bright", -1) <= DEFAULT_KBD_MAX:
            out["bright"] = DEFAULT_KBD_MAX
        if not COLOUR_MIN <= out.get("colour", -1) <= COLOUR_MAX:
            out["colour"] = DEFAULT_COLOUR
        return out

    def _fields(self, state: bytes | None) -> dict:
        if state is None:
            return self._sanitise({})
        return self._sanitise({"mode": state[IDX_MODE],
                               "speed": state[IDX_SPEED],
                               "bright": state[IDX_BRIGHT],
                               "colour": state[IDX_COLOUR]})

    def _apply(self, fields: dict,
               verify: tuple[int, int] | None = None) -> None:
        """Init handshake + checksummed header, then read back to confirm
        the controller actually took it. Raises if it did not, so the OSD
        reports failure instead of displaying wishful thinking."""
        self._send(INIT_HEADER)
        self._send(make_header(WRITE_REPORT, fields["mode"], fields["speed"],
                               fields["bright"], fields["colour"], 0x00))
        deadline = time.time() + 0.4
        state = None
        while time.time() < deadline:
            time.sleep(0.05)
            state = self.read()
            if state is not None and (verify is None
                                      or state[verify[0]] == verify[1]):
                self.expected = bytes(state[:STATE_LENGTH])
                self._save(fields)
                return
        detail = ""
        if verify:
            got = state[verify[0]] if state else "no read-back"
            detail = f" (byte {verify[0]}: wanted {verify[1]}, got {got})"
        raise RuntimeError("controller did not apply the write" + detail)

    def _write_field(self, index: int, value: int) -> None:
        with self.lock:
            state = self.read()
            fields = self._fields(state)
            fields[self._FIELD_KEYS[index]] = value
            if state is not None:
                # Predict the post-write state so the watcher thread does not
                # mistake our own write for an EC keypress.
                echo = bytearray(state[:STATE_LENGTH])
                echo[IDX_MODE] = fields["mode"]
                echo[IDX_SPEED] = fields["speed"]
                echo[IDX_BRIGHT] = fields["bright"]
                echo[IDX_COLOUR] = fields["colour"]
                self.expected = bytes(echo)
            self._apply(fields, verify=(index, value))

    def _save(self, fields: dict) -> None:
        try:
            os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
            with open(STATE_FILE, "w") as handle:
                json.dump(fields, handle)
        except OSError:
            pass

    def restore(self) -> bool:
        """Re-apply the last saved header. Returns False if nothing saved."""
        try:
            with open(STATE_FILE) as handle:
                saved = json.load(handle)
        except (OSError, json.JSONDecodeError):
            return False
        if not isinstance(saved, dict):
            return False
        fields = self._sanitise(saved)
        with self.lock:
            self._apply(fields, verify=(IDX_MODE, fields["mode"]))
        return True

    # brightness -------------------------------------------------------------
    def get(self) -> int | None:
        state = self.read()
        return state[IDX_BRIGHT] if state else None

    def set(self, value: int) -> None:
        if self.apply_template:
            command = self.apply_template.replace("{n}", str(value))
            subprocess.run(shlex.split(command), check=False, timeout=10)
            return
        self._write_field(IDX_BRIGHT, value)

    # mode -------------------------------------------------------------------
    def get_mode(self) -> int | None:
        state = self.read()
        return state[IDX_MODE] if state else None

    def set_mode(self, value: int) -> None:
        self._write_field(IDX_MODE, value)

    def close(self):
        try:
            self.dev.close()
        except Exception:
            pass


# --------------------------------------------------------------------- ladder

class Ladder:
    def __init__(self, label: str, backend, maximum: int, percent: int,
                 minimum: int = 0):
        self.label = label
        self.backend = backend
        self.maximum = maximum
        self.minimum = minimum
        self.step = max(1, round(maximum * percent / 100))
        current = backend.get()
        self.level = current if current is not None else maximum

    @property
    def percent(self) -> int:
        return round(100 * self.level / self.maximum) if self.maximum else 0

    def nudge(self, direction: int) -> None:
        target = max(self.minimum,
                     min(self.maximum, self.level + direction * self.step))
        if target == self.level:
            notify(f"{self.label} at "
                   f"{'maximum' if direction > 0 else 'minimum'}", self.percent)
            return
        try:
            self.backend.set(target)
        except Exception as exc:
            notify(f"{self.label} failed")
            print(f"{self.label} set failed: {exc}", file=sys.stderr)
            return
        self.level = target
        notify(f"{self.label} brightness", self.percent)

    def set_absolute(self, value: int) -> None:
        try:
            self.backend.set(value)
            self.level = value
            notify(f"{self.label} brightness", self.percent)
        except Exception as exc:
            print(f"{self.label} set failed: {exc}", file=sys.stderr)


class ModeCycler:
    """Steps the style index, wrapping the same way the EC does."""

    def __init__(self, backend: KeyboardBacklight):
        self.backend = backend
        current = backend.get_mode()
        self.mode = current if current else MODE_MIN

    def announce(self, index: int) -> None:
        notify(f"Style {index}/{MODE_MAX}: {mode_name(index)}")

    def nudge(self, direction: int) -> None:
        span = MODE_MAX - MODE_MIN + 1
        target = (self.mode - MODE_MIN + direction) % span + MODE_MIN
        try:
            self.backend.set_mode(target)
        except Exception as exc:
            notify("Style change failed")
            print(f"set_mode failed: {exc}", file=sys.stderr)
            return
        self.mode = target
        self.announce(target)


# ------------------------------------------------------------------------ OSD

class Osd:
    """Borderless always-on-top panel that redraws in place and auto-hides."""

    def __init__(self, root: tk.Tk, hold_ms: int = 1600):
        self.root = root
        self.hold_ms = hold_ms
        self._after_id = None

        root.withdraw()
        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.attributes("-alpha", 0.88)
        self.win.attributes("-disabled", True)   # never steal focus
        self.win.configure(bg="#101014")

        frame = tk.Frame(self.win, bg="#101014", padx=28, pady=18)
        frame.pack()
        self.label = tk.Label(frame, text="", fg="#f2f2f5", bg="#101014",
                              font=("Segoe UI", 15))
        self.label.pack(anchor="w")
        self.bar = tk.Canvas(frame, width=300, height=6, bg="#33333a",
                             highlightthickness=0)
        self.fill = self.bar.create_rectangle(0, 0, 0, 6, fill="#4c8dff",
                                              width=0)
        self.win.withdraw()

    def show(self, text: str, percent: int | None) -> None:
        self.label.config(text=f"{text}  {percent}%" if percent is not None
                          else text)
        if percent is None:
            self.bar.pack_forget()
        else:
            self.bar.pack(pady=(12, 0))
            self.bar.coords(self.fill, 0, 0, 300 * percent / 100, 6)

        self.win.update_idletasks()
        width, height = self.win.winfo_width(), self.win.winfo_height()
        screen_w = self.win.winfo_screenwidth()
        screen_h = self.win.winfo_screenheight()
        self.win.geometry(f"+{(screen_w - width) // 2}"
                          f"+{screen_h - height - 140}")
        self.win.deiconify()
        self.win.attributes("-topmost", True)

        if self._after_id:
            self.root.after_cancel(self._after_id)
        self._after_id = self.root.after(self.hold_ms, self.hide)

    def hide(self) -> None:
        self._after_id = None
        self.win.withdraw()

    def pump(self) -> None:
        try:
            while True:
                message = osd_queue.get_nowait()
                self.show(message["text"], message["percent"])
        except queue.Empty:
            pass
        if stop.is_set():
            self.root.quit()
            return
        self.root.after(40, self.pump)


# -------------------------------------------------------------- hotkey manager

class Hotkeys:
    """Owns registration so the master toggle can genuinely release the keys."""

    def __init__(self, mods: int, kbd: Ladder | None, screen: Ladder | None,
                 modes: ModeCycler | None, grab_f_keys: bool):
        self.mods = mods
        self.kbd = kbd
        self.screen = screen
        self.modes = modes
        self.grab_f_keys = grab_f_keys
        self.active = False
        self.registered: list[int] = []
        self.hook_handle = None
        self._hook_ref = None

    def _bindings(self) -> list[tuple[int, int]]:
        pairs = []
        if self.kbd:
            pairs += [(ID_KBD_UP, VK_UP), (ID_KBD_DOWN, VK_DOWN)]
        if self.modes:
            pairs += [(ID_MODE_NEXT, VK_RIGHT), (ID_MODE_PREV, VK_LEFT)]
        if self.screen and not self.grab_f_keys:
            pairs += [(ID_SCR_DOWN, VK_F3), (ID_SCR_UP, VK_F4)]
        return pairs

    def enable(self) -> None:
        if self.active:
            return
        for hotkey_id, vk in self._bindings():
            if user32.RegisterHotKey(None, hotkey_id, self.mods, vk):
                self.registered.append(hotkey_id)
        if self.grab_f_keys and self.screen:
            self._install_hook()
        self.active = True

    def disable(self) -> None:
        if not self.active:
            return
        for hotkey_id in self.registered:
            user32.UnregisterHotKey(None, hotkey_id)
        self.registered.clear()
        if self.hook_handle:
            user32.UnhookWindowsHookEx(self.hook_handle)
            self.hook_handle = None
        self.active = False

    def toggle(self) -> None:
        if self.active:
            self.disable()
            notify("All hotkeys disabled")
        else:
            self.enable()
            notify("All hotkeys enabled")

    def _install_hook(self) -> None:
        screen = self.screen

        def proc(nCode, wParam, lParam):
            if nCode >= 0:
                kb = ctypes.cast(lParam,
                                 ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                if kb.vkCode in (VK_F3, VK_F4) and not (kb.flags & 0x10):
                    if wParam in (0x0100, 0x0104):
                        screen.nudge(-1 if kb.vkCode == VK_F3 else 1)
                    return 1
            return user32.CallNextHookEx(None, nCode, wParam, lParam)

        self._hook_ref = HOOKPROC(proc)
        self.hook_handle = user32.SetWindowsHookExW(
            WH_KEYBOARD_LL, self._hook_ref, kernel32.GetModuleHandleW(None), 0)

    def dispatch(self, hotkey_id: int) -> None:
        if hotkey_id == ID_KBD_UP and self.kbd:
            self.kbd.nudge(1)
        elif hotkey_id == ID_KBD_DOWN and self.kbd:
            self.kbd.nudge(-1)
        elif hotkey_id == ID_SCR_UP and self.screen:
            self.screen.nudge(1)
        elif hotkey_id == ID_SCR_DOWN and self.screen:
            self.screen.nudge(-1)
        elif hotkey_id == ID_MODE_NEXT and self.modes:
            self.modes.nudge(1)
        elif hotkey_id == ID_MODE_PREV and self.modes:
            self.modes.nudge(-1)


def worker(hotkeys: Hotkeys, mods: int) -> None:
    """Registers and pumps on its own thread - WM_HOTKEY is thread-bound."""
    com_init()                      # this thread will make WMI calls
    hotkeys.enable()
    if not user32.RegisterHotKey(None, ID_TOGGLE, mods, VK_F12):
        print("could not register the master toggle", file=sys.stderr)
    user32.RegisterHotKey(None, ID_QUIT, mods | MOD_SHIFT, VK_F12)

    msg = wt.MSG()
    while not stop.is_set():
        while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            if msg.message == WM_HOTKEY:
                which = msg.wParam
                if which == ID_QUIT:
                    stop.set()
                    break
                if which == ID_TOGGLE:
                    hotkeys.toggle()
                else:
                    hotkeys.dispatch(which)
        time.sleep(0.01)

    hotkeys.disable()
    user32.UnregisterHotKey(None, ID_TOGGLE)
    user32.UnregisterHotKey(None, ID_QUIT)


def controller_watcher(backend: KeyboardBacklight, kbd: Ladder | None,
                       modes: ModeCycler | None, hotkeys: Hotkeys,
                       remap_fn_space: bool,
                       fn_space_levels=FN_SPACE_LEVELS) -> None:
    """Watches for EC-driven changes: Fn+Left/Right (mode), Fn+Space (bright).

    Other software writes to this controller too - fusionkbd.exe rewrites the
    whole header every time it applies a style. Echo suppression only covers
    writes this daemon made, so an external write would otherwise look exactly
    like an Fn+Space press and get "corrected" upward, one step per invocation.

    Two tests separate them. Fn+Space touches the brightness byte and nothing
    else, and lands only on the EC's own coarse levels. A software write moves
    the mode byte as well, to arbitrary values.
    """
    previous = backend.read()
    while not stop.is_set():
        time.sleep(0.08)
        current = backend.read()
        if current is None or previous is None or current == previous:
            previous = current or previous
            continue

        # Skip the change we caused ourselves.
        if backend.expected and current[:STATE_LENGTH] == backend.expected:
            backend.expected = None
            previous = current
            continue

        other_fields_moved = any(current[i] != previous[i]
                                 for i in (IDX_MODE, IDX_SPEED, IDX_COLOUR))

        if modes and current[IDX_MODE] != previous[IDX_MODE]:
            modes.mode = current[IDX_MODE]
            modes.announce(current[IDX_MODE])

        if kbd and current[IDX_BRIGHT] != previous[IDX_BRIGHT]:
            looks_like_fn_space = (not other_fields_moved
                                   and current[IDX_BRIGHT] in fn_space_levels)
            if remap_fn_space and hotkeys.active and looks_like_fn_space:
                if current[IDX_BRIGHT] == 0:
                    kbd.level = 0
                    notify("Keyboard backlight off", 0)
                else:
                    target = kbd.level + kbd.step
                    if target > kbd.maximum:
                        target = kbd.step
                    kbd.set_absolute(target)
            else:
                # Someone else set this. Resync quietly rather than fighting.
                kbd.level = current[IDX_BRIGHT]
                if not other_fields_moved:
                    notify("Keyboard brightness", kbd.percent)

        previous = backend.read() or current


# ----------------------------------------------------------------------- main

def main() -> int:
    if sys.platform != "win32":
        return print("Windows only.") or 1

    parser = argparse.ArgumentParser()
    parser.add_argument("--modifiers", default="ctrl+alt")
    parser.add_argument("--step", type=int, default=10)
    parser.add_argument("--kbd-max", type=int, default=DEFAULT_KBD_MAX)
    parser.add_argument("--apply", default="")
    parser.add_argument("--restore", action="store_true",
                        help="re-apply the last saved backlight state at "
                             "startup; the controller forgets it over a "
                             "reboot and comes back dark")
    parser.add_argument("--watch-fn-space", action="store_true")
    parser.add_argument("--fn-space-levels", default="0,25,50",
                        help="brightness values Fn+Space itself produces; "
                             "anything else is treated as a software write")
    parser.add_argument("--no-mode-keys", action="store_true",
                        help="do not bind ctrl+alt+Left/Right to style cycling")
    parser.add_argument("--grab-f-keys", action="store_true")
    parser.add_argument("--screen-backend", choices=("auto", "wmi", "gamma"),
                        default="auto")
    parser.add_argument("--osd-ms", type=int, default=1600)
    parser.add_argument("--no-osd", action="store_true")
    parser.add_argument("--allow-multiple", action="store_true")
    args = parser.parse_args()

    if not args.allow_multiple and not single_instance():
        print("already running", file=sys.stderr)
        return 1

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    com_init()
    mods = parse_mods(args.modifiers)

    screen_ladder = None
    if args.screen_backend != "gamma":
        try:
            screen_ladder = Ladder("Screen", ScreenWmi(), 100, args.step,
                                   minimum=10)
        except Exception as exc:
            print(f"WMI brightness unavailable: {exc}", file=sys.stderr)
    if screen_ladder is None and args.screen_backend != "wmi":
        try:
            screen_ladder = Ladder("Screen", ScreenGamma(), 100, args.step,
                                   minimum=20)
        except Exception as exc:
            print(f"gamma unavailable: {exc}", file=sys.stderr)

    kbd_ladder = None
    kbd_backend = None
    mode_cycler = None
    try:
        kbd_backend = KeyboardBacklight(args.apply)
        if args.restore:
            try:
                if kbd_backend.restore():
                    print("restored saved backlight state")
            except Exception as exc:
                print(f"restore failed: {exc}", file=sys.stderr)
        kbd_ladder = Ladder("Keyboard", kbd_backend, args.kbd_max, args.step)
        if not args.no_mode_keys:
            mode_cycler = ModeCycler(kbd_backend)
    except Exception as exc:
        print(f"keyboard backlight unavailable: {exc}", file=sys.stderr)

    if screen_ladder is None and kbd_ladder is None:
        print("nothing to control", file=sys.stderr)
        return 1

    hotkeys = Hotkeys(mods, kbd_ladder, screen_ladder, mode_cycler,
                      args.grab_f_keys)

    threads = [threading.Thread(target=worker, args=(hotkeys, mods),
                                daemon=True)]
    if kbd_backend and (args.watch_fn_space or mode_cycler):
        try:
            levels = tuple(int(v) for v in args.fn_space_levels.split(",")
                           if v.strip())
        except ValueError:
            levels = FN_SPACE_LEVELS
        threads.append(threading.Thread(
            target=controller_watcher,
            args=(kbd_backend, kbd_ladder, mode_cycler, hotkeys,
                  args.watch_fn_space, levels),
            daemon=True))
    for thread in threads:
        thread.start()

    root = tk.Tk()
    if args.no_osd:
        root.withdraw()
        try:
            while not stop.is_set():
                time.sleep(0.2)
        except KeyboardInterrupt:
            pass
    else:
        osd = Osd(root, args.osd_ms)
        notify("Hotkeys ready")
        root.after(40, osd.pump)
        try:
            root.mainloop()
        except KeyboardInterrupt:
            pass

    stop.set()
    for thread in threads:
        thread.join(timeout=2.0)
    if kbd_backend:
        kbd_backend.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
