#!/usr/bin/env python

import evdev

# List all connected input devices
devices = [evdev.InputDevice(path) for path in evdev.list_devices()]
for dev in devices:
    print(f"{dev.path}: {dev.name}")

# Replace with your tablet's keypad/pad event path
#  DEVICE_PATH = "/dev/input/eventX"
#  DEVICE_PATH = "/dev/input/by-id/usb-HUION_Huion_Tablet_GS1333-if01-event-kbd"
DEVICE_PATH = "/dev/input/event26"
device = evdev.InputDevice(DEVICE_PATH)

print(f"\nListening to {device.name}... Press your tablet buttons (Ctrl+C to stop):")
for event in device.read_loop():
    if event.type == evdev.ecodes.EV_KEY:
        print(evdev.categorize(event))
