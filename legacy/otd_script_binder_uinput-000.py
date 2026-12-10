#!/usr/bin/env python3

import time
import subprocess
import evdev
from evdev import UInput, ecodes as e

TARGET_DEVICE_NAME = "OpenTabletDriver Virtual Keyboard"

# 1. Zero-latency UInput key combos for the wheels
# Format: input_code: [list of ecodes to press together]
KEY_BINDINGS = {
    # Top Wheel -> Brush Size ([ and ])
    e.KEY_LEFTBRACE:  [e.KEY_LEFTBRACE],
    e.KEY_RIGHTBRACE: [e.KEY_RIGHTBRACE],

    # Bottom Wheel -> Canvas Zoom (Ctrl + = and Ctrl + -)
    e.KEY_PAGEUP:     [e.KEY_LEFTCTRL, e.KEY_EQUAL],
    e.KEY_PAGEDOWN:   [e.KEY_LEFTCTRL, e.KEY_MINUS],
}

# 2. Shell scripts for the express keys
SCRIPT_BINDINGS = {
    # Topmost Express Key (Tab) -> Runs your shell script
    e.KEY_TAB:        ["/home/iacchus/scripts/top_button.sh"],
}

def find_otd_keyboard():
    for path in evdev.list_devices():
        dev = evdev.InputDevice(path)
        if dev.name == TARGET_DEVICE_NAME:
            return dev
    return None

def send_combo(ui, keys):
    # Press keys in order, then release in reverse order
    for k in keys:
        ui.write(e.EV_KEY, k, 1)
    ui.syn()
    for k in reversed(keys):
        ui.write(e.EV_KEY, k, 0)
    ui.syn()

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

    # Build capabilities: include all OTD keys PLUS any extra keys used in KEY_BINDINGS
    caps = tablet_kbd.capabilities()
    extra_keys = {k for combo in KEY_BINDINGS.values() for k in combo}
    caps.setdefault(e.EV_KEY, [])
    caps[e.EV_KEY] = list(set(caps[e.EV_KEY]) | extra_keys)
    caps.pop(e.EV_SYN, None)  # UInput adds EV_SYN automatically

    ui = UInput(caps, name="OTD Script Pass-Through")
    tablet_kbd.grab()

    try:
        for event in tablet_kbd.read_loop():
            if event.type == e.EV_KEY:
                if event.code in KEY_BINDINGS:
                    # Emit instant key combo on dial click (value == 1)
                    if event.value == 1:
                        send_combo(ui, KEY_BINDINGS[event.code])

                elif event.code in SCRIPT_BINDINGS:
                    # Trigger shell script on button press (value == 1)
                    if event.value == 1:
                        print(f"Triggering: {SCRIPT_BINDINGS[event.code]}")
                        run_script(SCRIPT_BINDINGS[event.code])

                else:
                    # Forward any other OTD-mapped keys normally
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
