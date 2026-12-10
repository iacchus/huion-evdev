#!/usr/bin/env python3

import os
import stat
import json
import time
import selectors
import subprocess
import evdev
from evdev import UInput, ecodes as e

TARGET_DEVICE_NAME = "OpenTabletDriver Virtual Keyboard"
KRITA_PIPE = "/tmp/krita_pipe"
CMD_PIPE = "/tmp/tablet_binder_cmd"

TOP_STATE_FILE = "/tmp/waybar_wheel_top.json"
BOTTOM_STATE_FILE = "/tmp/waybar_wheel_bottom.json"
TOP_WAYBAR_SIGNAL = "SIGRTMIN+8"
BOTTOM_WAYBAR_SIGNAL = "SIGRTMIN+9"

# =====================================================================
# 1. TOP WHEEL MODES (F13 / Left-click forward, Right-click backward)
# =====================================================================
TOP_WHEEL_MODES = [
    {
        "name": "Brush",
        "icon": "🖌️",
        "class": "brush",
        "down": [e.KEY_LEFTBRACE],             # [
        "up":   [e.KEY_RIGHTBRACE],            # ]
        "pipe": "eraser:off",
    },
    {
        "name": "Eraser",
        "icon": "🧹",
        "class": "eraser",
        "down": [e.KEY_LEFTBRACE],             # [
        "up":   [e.KEY_RIGHTBRACE],            # ]
        "pipe": "eraser:on",
    },
    {
        "name": "Zoom",
        "icon": "🔍",
        "class": "zoom",
        "down": [e.KEY_LEFTCTRL, e.KEY_MINUS], # Ctrl + -
        "up":   [e.KEY_LEFTCTRL, e.KEY_EQUAL], # Ctrl + =
        "pipe": "eraser:off",
    },
    {
        "name": "Rotate",
        "icon": "🔄",
        "class": "rotate",
        "down": [e.KEY_4],                     # 4
        "up":   [e.KEY_6],                     # 6
        "pipe": "eraser:off",
    },
]

# =====================================================================
# 2. BOTTOM WHEEL MODES (F14 / Left-click forward, Right-click backward)
# =====================================================================
BOTTOM_WHEEL_MODES = [
    {
        "name": "Zoom",
        "icon": "🔍",
        "class": "zoom",
        "down": [e.KEY_LEFTCTRL, e.KEY_MINUS], # Ctrl + -
        "up":   [e.KEY_LEFTCTRL, e.KEY_EQUAL], # Ctrl + =
        "script": ["python3", "/home/iacchus/scripts/script-001.py"],
    },
    {
        "name": "Rotate",
        "icon": "🔄",
        "class": "rotate",
        "down": [e.KEY_4],                     # 4
        "up":   [e.KEY_6],                     # 6
        "script": ["python3", "/home/iacchus/scripts/script-002.py"],
    },
    {
        "name": "Opacity",
        "icon": "💧",
        "class": "opacity",
        "down": [e.KEY_I],                     # I
        "up":   [e.KEY_O],                     # O
        "script": ["python3", "/home/iacchus/scripts/script-003.py"],
    },
]

# =====================================================================
# 3. EXPRESS KEYS (F15 - F19) -> SHELL SCRIPTS
# =====================================================================
SCRIPT_BINDINGS = {
    e.KEY_F15: ["/home/iacchus/scripts/btn_1.sh"],
    e.KEY_F16: ["/home/iacchus/scripts/btn_2.sh"],
    e.KEY_F17: ["/home/iacchus/scripts/btn_3.sh"],
    e.KEY_F18: ["/home/iacchus/scripts/btn_4.sh"],
    e.KEY_F19: ["/home/iacchus/scripts/btn_5.sh"],
}


def setup_cmd_pipe():
    if os.path.exists(CMD_PIPE):
        if not stat.S_ISFIFO(os.stat(CMD_PIPE).st_mode):
            os.remove(CMD_PIPE)
    if not os.path.exists(CMD_PIPE):
        os.mkfifo(CMD_PIPE)
    return os.open(CMD_PIPE, os.O_RDWR | os.O_NONBLOCK)


def write_waybar_payload(state_file, payload, signal_name):
    tmp_file = f"{state_file}.tmp"
    with open(tmp_file, "w") as f:
        json.dump(payload, f)
    os.replace(tmp_file, state_file)

    subprocess.Popen(
        ["pkill", f"-{signal_name}", "waybar"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def update_waybar(state_file, mode, label_prefix, signal_name):
    payload = {
        "text": f"{mode['icon']} {label_prefix}: {mode['name']}",
        "tooltip": f"{label_prefix} Wheel Mode: {mode['name']}\nLeft-click: Next | Right-click: Previous",
        "class": mode["class"],
    }
    write_waybar_payload(state_file, payload, signal_name)


def hide_waybar():
    empty_payload = {"text": "", "class": "hidden"}
    write_waybar_payload(TOP_STATE_FILE, empty_payload, TOP_WAYBAR_SIGNAL)
    write_waybar_payload(BOTTOM_STATE_FILE, empty_payload, BOTTOM_WAYBAR_SIGNAL)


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


def run_script(cmd):
    if cmd:
        subprocess.Popen(cmd, start_new_session=True)


def main():
    hide_waybar()
    print(f"Waiting for '{TARGET_DEVICE_NAME}'...")
    tablet_kbd = None
    while tablet_kbd is None:
        tablet_kbd = find_otd_keyboard()
        if tablet_kbd is None:
            time.sleep(1)

    print(f"Connected to {tablet_kbd.path} ({tablet_kbd.name})")

    caps = tablet_kbd.capabilities()
    extra_keys = set()
    for mode in TOP_WHEEL_MODES + BOTTOM_WHEEL_MODES:
        extra_keys.update(mode["up"])
        extra_keys.update(mode["down"])

    caps.setdefault(e.EV_KEY, [])
    caps[e.EV_KEY] = list(set(caps[e.EV_KEY]) | extra_keys)
    caps.pop(e.EV_SYN, None)

    ui = UInput(caps, name="OTD Script Pass-Through")
    tablet_kbd.grab()
    cmd_fd = setup_cmd_pipe()

    sel = selectors.DefaultSelector()
    sel.register(tablet_kbd.fd, selectors.EVENT_READ, data="evdev")
    sel.register(cmd_fd, selectors.EVENT_READ, data="pipe")

    top_idx = 0
    bottom_idx = 0
    pipe_buf = ""

    def cycle_top(step=1):
        nonlocal top_idx
        top_idx = (top_idx + step) % len(TOP_WHEEL_MODES)
        active = TOP_WHEEL_MODES[top_idx]
        send_krita_pipe(active.get("pipe"))
        update_waybar(TOP_STATE_FILE, active, "Top", TOP_WAYBAR_SIGNAL)

    def cycle_bottom(step=1):
        nonlocal bottom_idx
        bottom_idx = (bottom_idx + step) % len(BOTTOM_WHEEL_MODES)
        active = BOTTOM_WHEEL_MODES[bottom_idx]
        run_script(active.get("script"))
        update_waybar(BOTTOM_STATE_FILE, active, "Bot", BOTTOM_WAYBAR_SIGNAL)

    # Show both Waybar widgets once connected
    update_waybar(TOP_STATE_FILE, TOP_WHEEL_MODES[top_idx], "Top", TOP_WAYBAR_SIGNAL)
    update_waybar(BOTTOM_STATE_FILE, BOTTOM_WHEEL_MODES[bottom_idx], "Bot", BOTTOM_WAYBAR_SIGNAL)

    try:
        while True:
            for key, _ in sel.select():
                if key.data == "pipe":
                    data = os.read(cmd_fd, 1024).decode("utf-8", errors="ignore")
                    pipe_buf += data
                    while "\n" in pipe_buf:
                        line, pipe_buf = pipe_buf.split("\n", 1)
                        cmd = line.strip()
                        if cmd == "cycle_top":
                            cycle_top(1)
                        elif cmd == "cycle_top_prev":
                            cycle_top(-1)
                        elif cmd == "cycle_bottom":
                            cycle_bottom(1)
                        elif cmd == "cycle_bottom_prev":
                            cycle_bottom(-1)

                elif key.data == "evdev":
                    for event in tablet_kbd.read():
                        if event.type != e.EV_KEY or event.value != 1:
                            if event.type == e.EV_KEY and event.code not in (
                                e.KEY_LEFTBRACE,
                                e.KEY_RIGHTBRACE,
                                e.KEY_PAGEUP,
                                e.KEY_PAGEDOWN,
                                e.KEY_F13,
                                e.KEY_F14,
                                *SCRIPT_BINDINGS.keys(),
                            ):
                                ui.write_event(event)
                                ui.syn()
                            continue

                        if event.code == e.KEY_F13:
                            cycle_top(1)
                        elif event.code == e.KEY_LEFTBRACE:
                            send_combo(ui, TOP_WHEEL_MODES[top_idx]["down"])
                        elif event.code == e.KEY_RIGHTBRACE:
                            send_combo(ui, TOP_WHEEL_MODES[top_idx]["up"])
                        elif event.code == e.KEY_F14:
                            cycle_bottom(1)
                        elif event.code == e.KEY_PAGEDOWN:
                            send_combo(ui, BOTTOM_WHEEL_MODES[bottom_idx]["down"])
                        elif event.code == e.KEY_PAGEUP:
                            send_combo(ui, BOTTOM_WHEEL_MODES[bottom_idx]["up"])
                        elif event.code in SCRIPT_BINDINGS:
                            run_script(SCRIPT_BINDINGS[event.code])
                        else:
                            ui.write_event(event)
                            ui.syn()
    except OSError:
        print("OpenTabletDriver Virtual Keyboard disconnected.")
    finally:
        hide_waybar()
        sel.close()
        os.close(cmd_fd)
        try:
            tablet_kbd.ungrab()
        except OSError:
            pass
        ui.close()


if __name__ == "__main__":
    try:
        while True:
            main()
            time.sleep(1)
    except KeyboardInterrupt:
        hide_waybar()
        print("\nExiting.")
