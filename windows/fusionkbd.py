"""
fusionkbd.py - Gigabyte Fusion (1044:7a3f) keyboard RGB for Windows.
No driver replacement needed - uses native Windows HID.

Usage:
  python fusionkbd.py static white
  python fusionkbd.py red                      (shorthand for static red)
  python fusionkbd.py breathing blue
  python fusionkbd.py neon
  python fusionkbd.py rainbow green 50 8       (brightness 0-50, speed 1-10)
  python fusionkbd.py solid FF6600             (all keys one hex colour)
  python fusionkbd.py alternate FF0000 0000FF  (alternating two colours)
  python fusionkbd.py gradient FF0000 0000FF   (gradient across keys)
  python fusionkbd.py off
"""
import hid
import sys
import time

VID, PID = 0x1044, 0x7A3F

MODES = {
    "static": 1, "breathing": 2, "fade": 4, "marquee": 5,
    "ripple": 6, "flash": 7, "neon": 8, "rainbow": 9,
    "raindrop": 10, "circle": 11, "hedge": 12, "rotate": 13,
}
COLORS = {
    "all": 0, "red": 1, "green": 2, "yellow": 3,
    "blue": 4, "purple": 5, "aqua": 6, "white": 7,
}

# ---------- protocol ----------

def checksum(buf):
    return 0xFF - (sum(buf[:7]) & 0xFF)

def make_header(kind, mode, speed, brightness, color, reserved2):
    b = [kind, 0x00, mode, speed, brightness, color, reserved2, 0x00]
    b[7] = checksum(b)
    return bytes(b)

def open_control():
    """Open the vendor control interface (usage page 0xFF01)."""
    for d in hid.enumerate(VID, PID):
        if d['usage_page'] == 0xFF01:
            dev = hid.device()
            dev.open_path(d['path'])
            return dev
    raise RuntimeError(
        "Fusion control interface not found. Is this a 1044:7a3f keyboard?")

def send_preset(dev, mode, color, brightness=50, speed=5):
    init = make_header(0x08, 0x33, 0x05, 0x32, 0x02, 0x01)
    real = make_header(0x08, mode, speed, brightness, color, 0x00)
    if dev.send_feature_report(b'\x00' + init) <= 0:
        raise RuntimeError("init transfer failed")
    if dev.send_feature_report(b'\x00' + real) <= 0:
        raise RuntimeError("mode transfer failed")

def send_custom(dev, payload):
    """payload: 512 bytes. Config header -> 8x64B output reports -> commit.
    All on the same 0xFF01 interface."""
    assert len(payload) == 512
    hdr = make_header(0x12, 1, 8, 0, 0, 0x00)
    if dev.send_feature_report(b'\x00' + hdr) <= 0:
        raise RuntimeError("custom config header failed")
    time.sleep(0.1)
    for i in range(8):
        chunk = payload[i*64:(i+1)*64]
        if dev.write(b'\x00' + chunk) <= 0:
            raise RuntimeError(f"payload chunk {i} failed")
        time.sleep(0.02)
    time.sleep(0.1)
    hdr = make_header(0x08, 0x34, 0x05, 0x32, 0x02, 0x01)
    if dev.send_feature_report(b'\x00' + hdr) <= 0:
        raise RuntimeError("commit header failed")

# ---------- payload generation ----------

def parse_hex(h):
    original = h
    h = h.lstrip('#')
    if len(h) != 6:
        sys.exit(f"Error: '{original}' is not a valid hex colour. "
                 f"Use RRGGBB (e.g. FF6600)")
    try:
        return tuple(int(h[i:i+2], 16) for i in (0, 2, 4))
    except ValueError:
        sys.exit(f"Error: '{original}' is not a valid hex colour. "
                 f"Use RRGGBB (e.g. FF6600)")

def make_payload(colors_by_slot):
    """Byte order per key slot: 0x00, R, G, B (determined empirically)."""
    out = bytearray(512)
    for i, (r, g, b) in enumerate(colors_by_slot):
        out[i*4]   = 0x00
        out[i*4+1] = r
        out[i*4+2] = g
        out[i*4+3] = b
    return bytes(out)

def solid(c):
    return make_payload([c] * 128)

def alternate(c1, c2):
    return make_payload([c1 if i % 2 == 0 else c2 for i in range(128)])

def gradient(c1, c2):
    def lerp(a, b, t): return int(a + (b - a) * t)
    return make_payload([
        tuple(lerp(c1[j], c2[j], i / 127.0) for j in range(3))
        for i in range(128)
    ])

# ---------- CLI ----------

def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__); sys.exit(0)

    cmd = args[0].lower()
    dev = open_control()
    try:
        if cmd == "off":
            send_preset(dev, 1, 0, 0, 5)

        elif cmd == "solid":
            if len(args) < 2: sys.exit("Usage: fusionkbd.py solid RRGGBB")
            send_custom(dev, solid(parse_hex(args[1])))

        elif cmd == "alternate":
            if len(args) < 3: sys.exit("Usage: fusionkbd.py alternate RRGGBB RRGGBB")
            send_custom(dev, alternate(parse_hex(args[1]), parse_hex(args[2])))

        elif cmd == "gradient":
            if len(args) < 3: sys.exit("Usage: fusionkbd.py gradient RRGGBB RRGGBB")
            send_custom(dev, gradient(parse_hex(args[1]), parse_hex(args[2])))

        elif cmd == "wave":
            sys.exit("wave (mode 3) is not supported on the 1044:7a3f controller.")

        elif cmd in COLORS:
            brightness = int(args[1]) if len(args) > 1 else 50
            send_preset(dev, 1, COLORS[cmd], max(0, min(50, brightness)), 5)

        elif cmd in MODES:
            color = COLORS.get(args[1].lower(), 7) if len(args) > 1 else 7
            brightness = int(args[2]) if len(args) > 2 else 50
            speed = int(args[3]) if len(args) > 3 else 5
            send_preset(dev, MODES[cmd], color,
                        max(0, min(50, brightness)), max(1, min(10, speed)))

        else:
            print(f"Unknown command: '{cmd}'")
            print(f"Modes:   {' '.join(MODES)}")
            print(f"Colours: {' '.join(COLORS)}")
            print(f"Custom:  solid / alternate / gradient + hex colours")
            sys.exit(1)

        print("OK")
    finally:
        dev.close()

if __name__ == "__main__":
    main()
