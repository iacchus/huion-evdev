#!/usr/bin/env python3

import os
import time
import subprocess
import evdev
from evdev import UInput, ecodes as e

TARGET_DEVICE_NAME = "OpenTabletDriver Virtual Keyboard"
KRITA_PIPE = "/tmp/krita_pipe"

# =====================================================================
# 1. TOP WHEEL MODES (Cycled by F13 - Add as many states as you want)
# =====================================================================
# Each mode defines:
#   - "name": Label shown in desktop notification
#   - "up":   Key combo for top wheel clockwise / right (KEY_RIGHTBRACE)
#   - "down": Key combo for top wheel counter-clockwise / left (KEY_LEFTBRACE)
#   - "pipe": Optional command sent to /tmp/krita_pipe when entering mode
TOP_WHEEL_MODES = [
    {
        "name": "Brush Size",
        "down": [e.KEY_LEFTBRACE],             # [
        "up":   [e.KEY_RIGHTBRACE],            # ]
        "pipe": "eraser:off",
    },
    {
        "name": "Eraser Size",
        "down": [e.KEY_LEFTBRACE],             # [
        "up":   [e.KEY_RIGHTBRACE],            # ]
        "pipe": "eraser:on",
    },
    {
        "name": "Canvas Zoom",
        "down": [e.KEY_LEFTCTRL, e.KEY_MINUS], # Ctrl + -
        "up":   [e.KEY_LEFTCTRL, e.KEY_EQUAL], # Ctrl + =
        "pipe": "eraser:off",
    },
    {
        "name": "Canvas Rotate",
        "down": [e.KEY_4],                     # 4 (Krita Rotate Left)
        "up":   [e.KEY_6],                     # 6 (Krita Rotate Right)
        "pipe": "eraser:off",
    },
]

# =====================================================================
# 2. BOTTOM WHEEL FIXED BINDINGS (PageUp / PageDown)
# =====================================================================
BOTTOM_WHEEL_BINDINGS = {
    e.KEY_PAGEUP:   [e.KEY_LEFTCTRL, e.KEY_EQUAL], # Zoom In
    e.KEY_PAGEDOWN: [e.KEY_LEFTCTRL, e.KEY_MINUS], # Zoom Out
}

# =====================================================================
# 3. BOTTOM WHEEL BUTTON (F14) -> CYCLES PYTHON SCRIPTS
# =====================================================================
F14_SCRIPT_CYCLE = [
    ["python3", "/home/iacchus/scripts/script-001.py"],
    ["python3", "/home/iacchus/scripts/script-002.py"],
    ["python3", "/home/iacchus/scripts/script-003.py"],
]

# =====================================================================
# 4. EXPRESS KEYS (F15 - F19) -> SHELL SCRIPTS
# =====================================================================
SCRIPT_BINDINGS = {
    e.KEY_F15: ["/home/iacchus/scripts/btn_1.sh"],
    e.KEY_F16: ["/home/iacchus/scripts/btn_2.sh"],
    e.KEY_F17: ["/home/iacchus/scripts/btn_3.sh"],
    e.KEY_F18: ["/home/iacchus/scripts/btn_4.sh"],
    e.KEY_F19: ["/home/iacchus/scripts/btn_5.sh"],
}


def find_otd_keyboard():
    for path in evdev.list_devices():
        dev = evdev.InputDevice(path)
        if dev.name == TARGET_DEVICE_NAME:
            return dev
    return None


def send_combo(ui, keys):
    for k in keys:
        ui.write(e.EV_KEY, k, 1)
    ui.syn()
    for k in reversed(keys):
        ui.write(e.EV_KEY, k, 0)
    ui.syn()


def send_krita_pipe(command):
    if command and os.path.exists(KRITA_PIPE):
        try:
            fd = os.open(KRITA_PIPE, os.O_WRONLY | os.O_NONBLOCK)
            os.write(fd, f"{command}\n".encode("utf-8"))
            os.close(fd)
        except OSError:
            pass


def notify(title, message):
    # -t 1000 = 1 second popup; -h replaces previous notification instead of stacking
    subprocess.Popen(
        [
            "notify-send",
            "-t", "1000",
            "-h", "string:x-canonical-private-synchronous:tablet-mode",
            title,
            message,
        ],
        start_new_session=True,
    )


def run_script(cmd):
    subprocess.Popen(cmd, start_new_session=True)


def main():
    print(f"Waiting for '{TARGET_DEVICE_NAME}'...")
    tablet_kbd = None
    while tablet_kbd is None:
        tablet_kbd = find_otd_keyboard()
        if tablet_kbd is None:
            time.sleep(1)

    print(f"Connected to {tablet_kbd.path} ({tablet_kbd.name})")

    # Collect every keycode used across all modes & bottom wheel for UInput
    caps = tablet_kbd.capabilities()
    extra_keys = set()
    for mode in TOP_WHEEL_MODES:
        extra_keys.update(mode["up"])
        extra_keys.update(mode["down"])
    for combo in BOTTOM_WHEEL_BINDINGS.values():
        extra_keys.update(combo)

    caps.setdefault(e.EV_KEY, [])
    caps[e.EV_KEY] = list(set(caps[e.EV_KEY]) | extra_keys)
    caps.pop(e.EV_SYN, None)

    ui = UInput(caps, name="OTD Script Pass-Through")
    tablet_kbd.grab()

    mode_idx = 0
    f14_idx = 0

    try:
        for event in tablet_kbd.read_loop():
            if event.type != e.EV_KEY or event.value != 1:
                # Forward non-press events (releases/repeats) only for unmapped keys
                if event.type == e.EV_KEY and event.code not in (
                    e.KEY_LEFTBRACE,
                    e.KEY_RIGHTBRACE,
                    e.KEY_F13,
                    e.KEY_F14,
                    *BOTTOM_WHEEL_BINDINGS.keys(),
                    *SCRIPT_BINDINGS.keys(),
                ):
                    ui.write_event(event)
                    ui.syn()
                continue

            # 1. F13 -> Cycle Top Wheel Mode
            if event.code == e.KEY_F13:
                mode_idx = (mode_idx + 1) % len(TOP_WHEEL_MODES)
                active_mode = TOP_WHEEL_MODES[mode_idx]
                print(f"Top Wheel Mode -> {active_mode['name']}")
                send_krita_pipe(active_mode.get("pipe"))
                notify("Top Wheel Mode", active_mode["name"])

            # 2. Top Wheel Notches -> Use Active Mode
            elif event.code == e.KEY_LEFTBRACE:
                send_combo(ui, TOP_WHEEL_MODES[mode_idx]["down"])
            elif event.code == e.KEY_RIGHTBRACE:
                send_combo(ui, TOP_WHEEL_MODES[mode_idx]["up"])

            # 3. Bottom Wheel Notches -> Fixed Zoom
            elif event.code in BOTTOM_WHEEL_BINDINGS:
                send_combo(ui, BOTTOM_WHEEL_BINDINGS[event.code])

            # 4. F14 -> Cycle & Run Python Scripts (script-001.py, 002, 003...)
            elif event.code == e.KEY_F14:
                cmd = F14_SCRIPT_CYCLE[f14_idx]
                script_name = os.path.basename(cmd[-1])
                print(f"F14 Running -> {script_name}")
                notify("Tablet Script", f"Running {script_name}")
                run_script(cmd)
                f14_idx = (f14_idx + 1) % len(F14_SCRIPT_CYCLE)

            # 5. F15 - F19 -> Express Key Scripts
            elif event.code in SCRIPT_BINDINGS:
                print(f"Triggering: {SCRIPT_BINDINGS[event.code]}")
                run_script(SCRIPT_BINDINGS[event.code])

            # 6. Any other OTD key -> Pass through
            else:
                ui.write_event(event)
                ui.syn()

    except OSError:
        print("OpenTabletDriver Virtual Keyboard disconnected.")
    finally:
        try:
            tablet_kbd.ungrab()
        except OSError:
            pass
        ui.close()


if __name__ == "__main__":
    while True:
        try:
            main()
        except KeyboardInterrupt:
            print("\nExiting.")
            break
        time.sleep(1)
