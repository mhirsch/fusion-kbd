# windows/tools

Reference material, not part of the working toolchain. Nothing here is
needed to use or build `fusionkbd.exe`.

| File | What it is |
|---|---|
| `fn_probe.py` | Read-only HID/keyboard probe. Answers "does Fn+X produce anything Windows or the controller can see?" Run it if your model behaves differently from the AERO 15 OLED XB. |
| `fn_probe2_results.json` | Captured output from that probe on the reference machine. |
| `fusionkbd_brightness.py` | The first keyboard-backlight stepper. Superseded by `../fusionkbd_hotkeys.py`, which does the same thing and adds screen brightness. Kept because its docstring records why Fn+Up/Down can't be used. |

`fn_probe.py` writes nothing to the controller. `--block-arrows` suppresses
key delivery only while the probe is running.
