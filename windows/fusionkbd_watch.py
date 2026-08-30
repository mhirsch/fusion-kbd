#!/usr/bin/env python3
r"""
fusionkbd_watch.py - react to the EC's Fn+Left / Fn+Right style changes.

Corrections from the first run:

  * Direction is modular, not magnitude. The controller has 13 modes (1..0x0D)
    and wraps both ways, so 0x0D -> 0x01 is Fn+Right and 0x01 -> 0x0D is
    Fn+Left. v1 compared raw values and got both wraps backwards.
  * Held keys step repeatedly - twelve steps in under two seconds was observed.
    Coalescing those into one action loses presses, so the net modular delta is
    accumulated over the settle window and applied once as an offset.

State lives in feature report 0x01:

    01 88 00 03 05 32 07 01
    |  |  |  |  |  |  |  +- trailer
    |  |  |  |  |  |  +---- colour
    |  |  |  |  |  +------- brightness (0x32 = 50)
    |  |  |  |  +---------- speed
    |  |  |  +------------- mode index 1..13, wraps   <- the EC moves this
    |  |  +---------------- reserved
    |  +------------------- 0x88, read-back marker (0x08 | 0x80)
    +---------------------- report id

Policies:

  follow    observe and log only
  reassert  fusionkbd owns the keyboard - put your profile back whenever the
            EC changes it, so the Fn keys become inert
  remap     Fn+Right/Left step through *your* profile list instead. The EC
            still moves first; you overwrite immediately after.

    python fusionkbd_watch.py --policy follow
    python fusionkbd_watch.py --policy remap --profiles 5 \
        --apply "fusionkbd.exe profile {n}"

Requires: pip install hidapi
"""

from __future__ import annotations

import argparse
import shlex
import subprocess
import sys
import time
from datetime import datetime

try:
    import hid
except ImportError:
    sys.exit("Missing dependency. Run:  pip install hidapi")

VENDOR_ID = 0x1044
PRODUCT_ID = 0x7A3F
FUSION_USAGE_PAGE = 0xFF01

STATE_REPORT = 0x01
STATE_LENGTH = 8
MODE_INDEX = 3

# Observed on the AERO 15 Studio XB: modes 1..13 inclusive, wrapping.
# Override with --max-mode if the OLED XB differs.
MODE_MIN = 1
DEFAULT_MODE_MAX = 13

FIELDS = {"mode": 3, "speed": 4, "brightness": 5, "colour": 6}


def step_delta(old: int, new: int, span: int) -> int:
    """Signed step between two mode indices, honouring wrap-around.

    +1 for one press of Fn+Right, -1 for Fn+Left. Larger jumps report the
    shortest signed distance, which is almost always what actually happened.
    """
    forward = (new - old) % span
    return forward if forward <= span // 2 else forward - span


def open_controller():
    for info in hid.enumerate(VENDOR_ID, PRODUCT_ID):
        if info.get("usage_page") == FUSION_USAGE_PAGE:
            dev = hid.device()
            dev.open_path(info["path"])
            return dev
    raise SystemExit(
        f"No 0x{FUSION_USAGE_PAGE:04X} interface on "
        f"{VENDOR_ID:04x}:{PRODUCT_ID:04x}. Is the keyboard present?"
    )


def read_state(dev) -> bytes | None:
    try:
        data = bytes(dev.get_feature_report(STATE_REPORT, STATE_LENGTH + 1))
    except Exception:
        return None
    return data if len(data) >= STATE_LENGTH else None


def describe(state: bytes) -> str:
    return "  ".join(f"{name}={state[idx]:#04x}" for name, idx in FIELDS.items())


def run_apply(template: str, value: int) -> None:
    command = template.replace("{n}", str(value))
    try:
        subprocess.run(shlex.split(command), check=False, timeout=10)
    except Exception as exc:
        print(f"    apply failed: {exc}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--policy", choices=("follow", "reassert", "remap"),
                        default="follow")
    parser.add_argument("--interval", type=float, default=0.1)
    parser.add_argument("--apply", default="",
                        help="command for reassert/remap; {n} = profile index")
    parser.add_argument("--profiles", type=int, default=0,
                        help="how many profiles of your own (remap wrap-around)")
    parser.add_argument("--profile-start", type=int, default=1)
    parser.add_argument("--settle", type=float, default=0.25,
                        help="seconds of quiet before acting on accumulated steps")
    parser.add_argument("--max-mode", type=int, default=DEFAULT_MODE_MAX)
    args = parser.parse_args()

    mode_max = args.max_mode
    span = mode_max - MODE_MIN + 1
    if span < 2:
        return print("--max-mode must leave at least two modes") or 1

    if args.policy != "follow" and not args.apply:
        return print("--policy reassert/remap needs --apply") or 1
    if args.policy == "remap" and not args.profiles:
        return print("--policy remap needs --profiles N") or 1

    dev = open_controller()
    baseline = read_state(dev)
    if baseline is None:
        return print("Could not read the state report.") or 1

    print(f"\npolicy={args.policy}  modes={MODE_MIN}..{mode_max}  "
          f"interval={args.interval}s  settle={args.settle}s")
    print(f"baseline: {baseline.hex()}   {describe(baseline)}")
    print("\nPress Fn+Right / Fn+Left. Ctrl+C to stop.\n")

    previous = baseline
    ec_mode_at_rest = baseline[MODE_INDEX]      # what the EC showed when idle
    my_profile = args.profile_start             # what we believe is applied
    pending_steps = 0
    last_change = 0.0

    try:
        while True:
            time.sleep(args.interval)
            current = read_state(dev)

            if current is not None and current != previous:
                old_mode = previous[MODE_INDEX]
                new_mode = current[MODE_INDEX]
                delta = step_delta(old_mode, new_mode, span)
                wrapped = abs(new_mode - old_mode) > span // 2
                direction = "next" if delta > 0 else "prev" if delta < 0 else "--"
                changed = [n for n, i in FIELDS.items()
                           if current[i] != previous[i]]

                stamp = datetime.now().strftime("%H:%M:%S")
                print(f"[{stamp}] {current.hex()}  {direction:<4} "
                      f"{'(wrap)' if wrapped else '      '} "
                      f"{', '.join(changed) or 'no field'}  {describe(current)}")

                pending_steps += delta
                last_change = time.time()
                previous = current
                continue

            # Quiet period - act on whatever accumulated.
            if pending_steps and time.time() - last_change >= args.settle:
                if args.policy == "reassert":
                    print(f"    net {pending_steps:+d} -> reasserting "
                          f"mode {ec_mode_at_rest}")
                    run_apply(args.apply, ec_mode_at_rest)
                elif args.policy == "remap":
                    my_profile = ((my_profile - args.profile_start
                                   + pending_steps) % args.profiles
                                  + args.profile_start)
                    print(f"    net {pending_steps:+d} -> profile {my_profile}")
                    run_apply(args.apply, my_profile)
                else:
                    print(f"    net {pending_steps:+d} "
                          f"(mode now {previous[MODE_INDEX]})")
                    ec_mode_at_rest = previous[MODE_INDEX]
                pending_steps = 0

    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        dev.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
