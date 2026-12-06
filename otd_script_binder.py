#!/usr/bin/env python3

import time
import subprocess
import evdev
from evdev import UInput, ecodes as e

TARGET_DEVICE_NAME = "OpenTabletDriver Virtual Keyboard"

# Map the OTD virtual keys to the shell scripts you want to run
SCRIPT_BINDINGS = {
    # Top Wheel (Braces)
    e.KEY_LEFTBRACE:  ["/home/iacchus/scripts/wheel_top_left.sh"],
    e.KEY_RIGHTBRACE: ["/home/iacchus/scripts/wheel_top_right.sh"],

    # Bottom Wheel (PageUp / PageDown)
    #  e.KEY_PAGEUP:     ["/home/iacchus/scripts/wheel_bottom_up.sh"],
    #  e.KEY_PAGEDOWN:   ["/home/iacchus/scripts/wheel_bottom_down.sh"],
    e.KEY_PAGEUP:     ["/home/iacchus/scripts/wheel_bottom_down.sh"],
    e.KEY_PAGEDOWN:   ["/home/iacchus/scripts/wheel_bottom_up.sh"],

    # Topmost Express Key (Tab)
    e.KEY_TAB:        ["/home/iacchus/scripts/top_button.sh"],
}

def find_otd_keyboard():
    for path in evdev.list_devices():
        dev = evdev.InputDevice(path)
        if dev.name == TARGET_DEVICE_NAME:
            return dev
    return None

def run_script(cmd):
    # start_new_session=True prevents blocking the wheel while a script runs
    subprocess.Popen(cmd, start_new_session=True)

def main():
    print(f"Waiting for '{TARGET_DEVICE_NAME}'...")
    tablet_kbd = None
    while tablet_kbd is None:
        tablet_kbd = find_otd_keyboard()
        if tablet_kbd is None:
            time.sleep(1)

    print(f"Connected to {tablet_kbd.path} ({tablet_kbd.name})")

    # Create a pass-through virtual keyboard so any OTHER keys you map in OTD still work
    ui = UInput.from_device(tablet_kbd, name="OTD Script Pass-Through")
    tablet_kbd.grab()

    try:
        for event in tablet_kbd.read_loop():
            if event.type == e.EV_KEY:
                if event.code in SCRIPT_BINDINGS:
                    # Trigger the script once on key press (value == 1)
                    # and swallow the event so Tab/Braces/PageUp don't leak into Krita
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
        time.sleep(1)  # Automatically reconnects if you restart opentabletdriver.service
