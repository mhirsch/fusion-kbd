#!/usr/bin/env python3
r"""
fn_probe.py - find out what Fn+Up, Fn+Down and Fn+Space actually do.

Fn+Left/Right turned out to be invisible to Windows but detectable through the
controller's feature report. Fn+Up/Down could behave three different ways, and
which one decides whether "Fn+Up = +10% keyboard brightness" is buildable:

  A. they move a byte in the feature report (brightness, most likely)
       -> detectable. React and overwrite with your own step. Buildable.
  B. they arrive as real keyboard events
       -> hookable. But check whether they are distinguishable from a plain
          arrow key; if not, blocking them breaks the arrow key.
  C. nothing observable at all (e.g. they are screen brightness)
       -> no signal exists. Not buildable through HID; pick another key.

Also fixes the low-level hook from the first probe, which logged nothing even
for control keys. The cause was ctypes defaults: SetWindowsHookExW and
CallNextHookEx return pointer-width values, and letting them default to c_int
truncates the handle and the LRESULT on x64.

    pip install hidapi
    python fn_probe.py
    python fn_probe.py --block-arrows   # test whether a hook CAN swallow them

READ ONLY unless you pass --block-arrows, which only suppresses key delivery
while the probe runs. Nothing is ever written to the controller.
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import json
import sys
import threading
import time
from pathlib import Path

VENDOR_ID = 0x1044
PRODUCT_ID = 0x7A3F
FUSION_USAGE_PAGE = 0xFF01
STATE_REPORT = 0x01
STATE_LENGTH = 8
FIELDS = {"mode": 3, "speed": 4, "brightness": 5, "colour": 6}

OUT_PATH = Path(__file__).with_name("fn_probe2_results.json")

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# --- the fix: pointer-width types, declared explicitly -----------------------
LRESULT = ctypes.c_ssize_t
HHOOK = wt.HANDLE
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)

user32.SetWindowsHookExW.restype = HHOOK
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC,
                                     wt.HINSTANCE, wt.DWORD]
user32.CallNextHookEx.restype = LRESULT
user32.CallNextHookEx.argtypes = [HHOOK, ctypes.c_int, wt.WPARAM, wt.LPARAM]
user32.UnhookWindowsHookEx.restype = wt.BOOL
user32.UnhookWindowsHookEx.argtypes = [HHOOK]
kernel32.GetModuleHandleW.restype = wt.HMODULE
kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
# -----------------------------------------------------------------------------

WH_KEYBOARD_LL = 13
WM_QUIT = 0x0012
VK_UP, VK_DOWN, VK_LEFT, VK_RIGHT, VK_SPACE = 0x26, 0x28, 0x25, 0x27, 0x20
VK_NAMES = {VK_UP: "UP", VK_DOWN: "DOWN", VK_LEFT: "LEFT",
            VK_RIGHT: "RIGHT", VK_SPACE: "SPACE"}
ARROWS = {VK_UP, VK_DOWN, VK_LEFT, VK_RIGHT}

events: list[dict] = []
lock = threading.Lock()
stop = threading.Event()
t0 = time.time()
block_arrows = False


def record(source: str, **fields) -> None:
    entry = {"t": round(time.time() - t0, 3), "source": source}
    entry.update(fields)
    with lock:
        events.append(entry)
    print(f"  [{entry['t']:7.3f}] {source:<14} " +
          "  ".join(f"{k}={v}" for k, v in fields.items()))


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wt.DWORD), ("scanCode", wt.DWORD),
                ("flags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.POINTER(wt.ULONG))]


_hook_ref = None
_hook_handle = None


def _hook_proc(nCode, wParam, lParam):
    if nCode >= 0:
        kb = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
        down = wParam in (0x0100, 0x0104)
        record("ll-hook",
               vk=f"0x{kb.vkCode:02X}",
               name=VK_NAMES.get(kb.vkCode, ""),
               scan=f"0x{kb.scanCode:02X}",
               flags=f"0x{kb.flags:02X}",
               ext=bool(kb.flags & 0x01),
               injected=bool(kb.flags & 0x10),
               dir="down" if down else "up")
        if block_arrows and kb.vkCode in ARROWS:
            return 1          # swallow it - proves interception is possible
    return user32.CallNextHookEx(None, nCode, wParam, lParam)


def install_hook() -> bool:
    global _hook_ref, _hook_handle
    _hook_ref = HOOKPROC(_hook_proc)
    _hook_handle = user32.SetWindowsHookExW(
        WH_KEYBOARD_LL, _hook_ref, kernel32.GetModuleHandleW(None), 0)
    if not _hook_handle:
        print(f"  !! SetWindowsHookExW failed: {ctypes.get_last_error()}")
        return False
    return True


def hid_watcher() -> None:
    try:
        import hid
    except ImportError:
        print("  !! hidapi missing; HID watcher off (pip install hidapi)")
        return
    target = next((i for i in hid.enumerate(VENDOR_ID, PRODUCT_ID)
                   if i.get("usage_page") == FUSION_USAGE_PAGE), None)
    if target is None:
        print("  !! Fusion interface not found")
        return
    dev = hid.device()
    try:
        dev.open_path(target["path"])
    except Exception as exc:
        print(f"  !! could not open controller: {exc}")
        return

    def read():
        try:
            return bytes(dev.get_feature_report(STATE_REPORT, STATE_LENGTH + 1))
        except Exception:
            return None

    previous = read()
    if previous:
        print("  HID baseline: " + previous.hex() + "   " +
              "  ".join(f"{n}={previous[i]:#04x}" for n, i in FIELDS.items()))

    while not stop.is_set():
        time.sleep(0.08)
        current = read()
        if current and previous and current != previous:
            changed = {n: (f"{previous[i]:#04x}->{current[i]:#04x}")
                       for n, i in FIELDS.items() if current[i] != previous[i]}
            record("hid-change", raw=current.hex(),
                   **(changed or {"bytes": "other"}))
            previous = current
    dev.close()


def summarise() -> None:
    with lock:
        snapshot = list(events)

    print()
    print("=" * 72)
    print("SUMMARY")
    print("=" * 72)

    hook_keys = {e.get("name") or e.get("vk")
                 for e in snapshot if e["source"] == "ll-hook"}
    brightness_moved = any(e["source"] == "hid-change" and "brightness" in e
                           for e in snapshot)
    any_hid = any(e["source"] == "hid-change" for e in snapshot)

    print(f"  ll-hook saw: {', '.join(sorted(k for k in hook_keys if k)) or 'nothing'}")
    print(f"  HID state changed: {any_hid}")
    print(f"  brightness byte moved: {brightness_moved}")
    print()

    if brightness_moved:
        print("  OUTCOME A - Fn+Up/Down move the brightness byte.")
        print("  Buildable: watch the byte, and when it steps, overwrite it")
        print("  with your own +/-10% value. Same shape as the mode watcher.")
    elif "UP" in hook_keys or "DOWN" in hook_keys:
        print("  OUTCOME B - the keys reach Windows.")
        print("  Compare the scan/flags of Fn+Up against a plain Up above. If")
        print("  they differ you can hook Fn+Up specifically. If identical,")
        print("  do NOT block it - you would break the arrow key. Use a")
        print("  different combination instead.")
    elif any_hid:
        print("  Something in the controller state moved, but not brightness.")
        print("  Check which field above - it may still be usable as a signal.")
    else:
        print("  OUTCOME C - nothing observable.")
        print("  Fn+Up/Down are handled entirely in the EC (most likely screen")
        print("  brightness) and produce no signal we can hook or read.")
        print("  Keyboard brightness would need a different trigger - a normal")
        print("  hotkey you choose, or Fn+Left/Right with a modifier state.")
    print()

    OUT_PATH.write_text(json.dumps(snapshot, indent=2, default=str))
    print(f"Written to {OUT_PATH}")


def main() -> int:
    global block_arrows
    if sys.platform != "win32":
        return print("Windows only.") or 1

    parser = argparse.ArgumentParser()
    parser.add_argument("--block-arrows", action="store_true",
                        help="swallow arrow keys, to prove a hook can")
    args = parser.parse_args()
    block_arrows = args.block_arrows

    print("\n== Fn+Up / Fn+Down probe ==\n")
    if install_hook():
        print("  low-level keyboard hook: ok")
    if block_arrows:
        print("  !! arrow keys will be SWALLOWED while this runs")

    thread = threading.Thread(target=hid_watcher, daemon=True)
    thread.start()
    time.sleep(1.0)

    print()
    print("-" * 72)
    print("In order, pausing a second between each:")
    print("  1. Up Arrow on its own, twice        (control)")
    print("  2. Fn+Up three times")
    print("  3. Fn+Down three times")
    print("  4. Fn+Space twice                    (backlight toggle)")
    print("  5. Down Arrow on its own once        (control)")
    print()
    print("Watch the KEYBOARD backlight, and note whether the SCREEN")
    print("brightness changes instead. Ctrl+C when done.")
    print("-" * 72)
    print()

    msg = wt.MSG()
    try:
        while not stop.is_set():
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                if msg.message == WM_QUIT:
                    stop.set()
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            time.sleep(0.005)
    except KeyboardInterrupt:
        pass

    stop.set()
    if _hook_handle:
        user32.UnhookWindowsHookEx(_hook_handle)
    thread.join(timeout=2.0)
    summarise()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())