#!/usr/bin/env python3

import os
import stat
import json
import signal
import socket
import asyncio
import subprocess
from operator import itemgetter
import evdev
from evdev import UInput, ecodes as e

OTD_DEVICE_NAME = "OpenTabletDriver Virtual Keyboard"
PHYSICAL_TABLET_PREFIX = "HUION Huion Tablet_GS1333"

KRITA_PIPE = "/tmp/krita_pipe"
CMD_PIPE = "/tmp/tablet_binder_cmd"

TOP_STATE_FILE = "/tmp/waybar_wheel_top.json"
BOTTOM_STATE_FILE = "/tmp/waybar_wheel_bottom.json"
TOP_WAYBAR_SIGNAL = "SIGRTMIN+8"
BOTTOM_WAYBAR_SIGNAL = "SIGRTMIN+9"

get_up = itemgetter("up")
get_down = itemgetter("down")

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

#  INTERCEPTED_KEYS = {
#      e.KEY_LEFTBRACE,
#      e.KEY_RIGHTBRACE,
#      e.KEY_PAGEUP,
#      e.KEY_PAGEDOWN,
#      e.KEY_F13,
#      e.KEY_F14,
#      *SCRIPT_BINDINGS.keys(),
#  }
INTERCEPTED_KEYS = {
    e.KEY_F20,
    e.KEY_F21,
    e.KEY_F22,
    e.KEY_F23,
    e.KEY_F13,
    e.KEY_F14,
    *SCRIPT_BINDINGS.keys(),
}

PROFILES = [
    {
        "name": "Krita",
        "icon": "🎨",
        "class": "krita",
        "top_wheel": [
            {
                "name": "Brush",
                "icon": "🖌️",
                "class": "brush",
                "down": [e.KEY_LEFTBRACE],
                "up": [e.KEY_RIGHTBRACE],
                "pipe": "eraser:off",
            },
            {
                "name": "Eraser",
                "icon": "🧹",
                "class": "eraser",
                "down": [e.KEY_LEFTBRACE],
                "up": [e.KEY_RIGHTBRACE],
                "pipe": "eraser:on",
            },
            {
                "name": "Zoom",
                "icon": "🔍",
                "class": "zoom",
                "down_pipe": "view_zoom_out",
                "up_pipe": "view_zoom_in",
                "pipe": "eraser:off",
            },
            {
                "name": "Rotate",
                "icon": "🔄",
                "class": "rotate",
                "down_pipe": "rotate_canvas_left",
                "up_pipe": "rotate_canvas_right",
                "pipe": "eraser:off",
            },
        ],
        "bottom_wheel": [
            {
                "name": "Zoom",
                "icon": "🔍",
                "class": "zoom",
                "down_pipe": "view_zoom_out",
                "up_pipe": "view_zoom_in",
            },
            {
                "name": "Rotate",
                "icon": "🔄",
                "class": "rotate",
                "down_pipe": "rotate_canvas_left",
                "up_pipe": "rotate_canvas_right",
            },
            {
                "name": "Opacity",
                "icon": "💧",
                "class": "opacity",
                "down_pipe": "decrease_opacity",
                "up_pipe": "increase_opacity",
            },
        ],
        "express_keys": {
            e.KEY_F15: {"pipe": "edit_undo"},
            e.KEY_F16: {"pipe": "edit_redo"},
            e.KEY_F17: {"pipe": "mirror_canvas"},
            e.KEY_F18: {"pipe": "reset_canvas_rotation"},
            e.KEY_F19: {"script": ["/home/iacchus/scripts/btn_5.sh"]},
        },
    },
    {
        "name": "Desktop",
        "icon": "🖥️",
        "class": "desktop",
        "top_wheel": [
            {
                "name": "Scroll",
                "icon": "↕️",
                "class": "scroll",
                "down": [e.KEY_DOWN],
                "up": [e.KEY_UP],
            },
            {
                "name": "Volume",
                "icon": "🔊",
                "class": "volume",
                "down": [e.KEY_VOLUMEDOWN],
                "up": [e.KEY_VOLUMEUP],
            },
        ],
        "bottom_wheel": [
            {
                "name": "Zoom",
                "icon": "🔍",
                "class": "zoom",
                "down": [e.KEY_LEFTCTRL, e.KEY_MINUS],
                "up": [e.KEY_LEFTCTRL, e.KEY_EQUAL],
            },
            {
                "name": "Tabs",
                "icon": "📑",
                "class": "tabs",
                "down": [e.KEY_LEFTCTRL, e.KEY_PAGEUP],
                "up": [e.KEY_LEFTCTRL, e.KEY_PAGEDOWN],
            },
        ],
        "express_keys": {
            e.KEY_F15: {"keys": [e.KEY_LEFTCTRL, e.KEY_Z]},
            e.KEY_F16: {"keys": [e.KEY_LEFTCTRL, e.KEY_SHIFT, e.KEY_Z]},
            e.KEY_F17: {"keys": [e.KEY_LEFTALT, e.KEY_LEFT]},
            e.KEY_F18: {"keys": [e.KEY_LEFTALT, e.KEY_RIGHT]},
            e.KEY_F19: {"script": ["/home/iacchus/scripts/btn_5.sh"]},
        },
    },
]

def setup_cmd_pipe():
    if os.path.exists(CMD_PIPE):
        if not stat.S_ISFIFO(os.stat(CMD_PIPE).st_mode):
            os.remove(CMD_PIPE)
    if not os.path.exists(CMD_PIPE):
        os.mkfifo(CMD_PIPE)
    return os.open(CMD_PIPE, os.O_RDWR | os.O_NONBLOCK)


def setup_udev_socket():
    sock = socket.socket(socket.AF_NETLINK, socket.SOCK_DGRAM, 15)
    sock.bind((os.getpid(), 1))
    sock.setblocking(False)
    return sock


def is_physical_tablet_connected():
    for path in evdev.list_devices():
        try:
            dev = evdev.InputDevice(path)
            if dev.name.startswith(PHYSICAL_TABLET_PREFIX):
                return True
        except OSError:
            continue
    return False


def find_otd_keyboard():
    for path in evdev.list_devices():
        try:
            dev = evdev.InputDevice(path)
            if dev.name == OTD_DEVICE_NAME:
                return dev
        except OSError:
            continue
    return None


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


class TabletBinder:
    def __init__(self):
        self.top_idx = 0
        self.bottom_idx = 0
        self.widgets_visible = False
        self.pipe_buf = ""
        self._sync_task = None

    def sync_visibility(self):
        present = is_physical_tablet_connected()
        if present and not self.widgets_visible:
            print("Physical Huion tablet detected -> Showing Waybar widgets.")
            update_waybar(TOP_STATE_FILE, TOP_WHEEL_MODES[self.top_idx], "Top", TOP_WAYBAR_SIGNAL)
            update_waybar(BOTTOM_STATE_FILE, BOTTOM_WHEEL_MODES[self.bottom_idx], "Bot", BOTTOM_WAYBAR_SIGNAL)
            self.widgets_visible = True
        elif not present and self.widgets_visible:
            print("Physical Huion tablet unplugged -> Hiding Waybar widgets.")
            hide_waybar()
            self.widgets_visible = False

    async def _debounced_sync(self):
        await asyncio.sleep(0.15)
        self.sync_visibility()

    def schedule_sync(self):
        if self._sync_task and not self._sync_task.done():
            self._sync_task.cancel()
        self._sync_task = asyncio.create_task(self._debounced_sync())

    def cycle_top(self, step=1):
        self.top_idx = (self.top_idx + step) % len(TOP_WHEEL_MODES)
        active = TOP_WHEEL_MODES[self.top_idx]
        send_krita_pipe(active.get("pipe"))
        if self.widgets_visible:
            update_waybar(TOP_STATE_FILE, active, "Top", TOP_WAYBAR_SIGNAL)

    def cycle_bottom(self, step=1):
        self.bottom_idx = (self.bottom_idx + step) % len(BOTTOM_WHEEL_MODES)
        active = BOTTOM_WHEEL_MODES[self.bottom_idx]
        run_script(active.get("script"))
        if self.widgets_visible:
            update_waybar(BOTTOM_STATE_FILE, active, "Bot", BOTTOM_WAYBAR_SIGNAL)

    def on_pipe_readable(self, cmd_fd):
        try:
            data = os.read(cmd_fd, 1024).decode("utf-8", errors="ignore")
        except BlockingIOError:
            return

        self.pipe_buf += data
        while "\n" in self.pipe_buf:
            line, self.pipe_buf = self.pipe_buf.split("\n", 1)
            cmd = line.strip()
            if cmd == "cycle_top":
                self.cycle_top(1)
            elif cmd == "cycle_top_prev":
                self.cycle_top(-1)
            elif cmd == "cycle_bottom":
                self.cycle_bottom(1)
            elif cmd == "cycle_bottom_prev":
                self.cycle_bottom(-1)

    def on_udev_readable(self, udev_sock):
        try:
            raw = udev_sock.recv(4096)
            if b"SUBSYSTEM=input" in raw or b"SUBSYSTEM=usb" in raw:
                self.schedule_sync()
        except BlockingIOError:
            pass

    async def handle_evdev(self, tablet_kbd, ui):
        async for event in tablet_kbd.async_read_loop():
            if event.type != e.EV_KEY:
                continue

            if event.code not in INTERCEPTED_KEYS:
                ui.write_event(event)
                ui.syn()
                continue

            if event.value != 1:
                continue

            #  if event.code == e.KEY_F13:
            #      self.cycle_top(1)
            #  elif event.code == e.KEY_LEFTBRACE:
            #      send_combo(ui, get_down(TOP_WHEEL_MODES[self.top_idx]))
            #  elif event.code == e.KEY_RIGHTBRACE:
            #      send_combo(ui, get_up(TOP_WHEEL_MODES[self.top_idx]))
            #  elif event.code == e.KEY_F14:
            #      self.cycle_bottom(1)
            #  elif event.code == e.KEY_PAGEDOWN:
            #      send_combo(ui, get_down(BOTTOM_WHEEL_MODES[self.bottom_idx]))
            #  elif event.code == e.KEY_PAGEUP:
            #      send_combo(ui, get_up(BOTTOM_WHEEL_MODES[self.bottom_idx]))
            #  elif event.code in SCRIPT_BINDINGS:
            #      run_script(SCRIPT_BINDINGS[event.code])
            if event.code == e.KEY_F13:
                self.cycle_top(1)
            elif event.code == e.KEY_F20:
                mode = TOP_WHEEL_MODES[self.top_idx]
                if "down_pipe" in mode:
                    send_krita_pipe(mode["down_pipe"])
                else:
                    send_combo(ui, get_down(mode))
            elif event.code == e.KEY_F21:
                mode = TOP_WHEEL_MODES[self.top_idx]
                if "up_pipe" in mode:
                    send_krita_pipe(mode["up_pipe"])
                else:
                    send_combo(ui, get_up(mode))
            elif event.code == e.KEY_F14:
                self.cycle_bottom(1)
            elif event.code == e.KEY_F22:
                mode = BOTTOM_WHEEL_MODES[self.bottom_idx]
                if "down_pipe" in mode:
                    send_krita_pipe(mode["down_pipe"])
                else:
                    send_combo(ui, get_down(mode))
            elif event.code == e.KEY_F23:
                mode = BOTTOM_WHEEL_MODES[self.bottom_idx]
                if "up_pipe" in mode:
                    send_krita_pipe(mode["up_pipe"])
                else:
                    send_combo(ui, get_up(mode))
            elif event.code in SCRIPT_BINDINGS:
                run_script(SCRIPT_BINDINGS[event.code])


async def run_session(binder):
    hide_waybar()
    binder.widgets_visible = False
    print(f"Waiting for '{OTD_DEVICE_NAME}'...")

    tablet_kbd = None
    while tablet_kbd is None:
        tablet_kbd = find_otd_keyboard()
        if tablet_kbd is None:















            await asyncio.sleep(1)

    print(f"Connected to {tablet_kbd.path} ({tablet_kbd.name})")

    caps = tablet_kbd.capabilities()
    extra_keys = set()
    for mode in TOP_WHEEL_MODES + BOTTOM_WHEEL_MODES:
        extra_keys.update(get_up(mode))
        extra_keys.update(get_down(mode))

    caps.setdefault(e.EV_KEY, [])
    caps[e.EV_KEY] = list(set(caps[e.EV_KEY]) | extra_keys)
    caps.pop(e.EV_SYN, None)

    ui = UInput(caps, name="OTD Script Pass-Through")  # type: ignore
    tablet_kbd.grab()
    cmd_fd = setup_cmd_pipe()
    udev_sock = setup_udev_socket()

    loop = asyncio.get_running_loop()
    loop.add_reader(cmd_fd, binder.on_pipe_readable, cmd_fd)
    loop.add_reader(udev_sock.fileno(), binder.on_udev_readable, udev_sock)

    binder.sync_visibility()

    try:
        await binder.handle_evdev(tablet_kbd, ui)
    except OSError:
        print("OpenTabletDriver Virtual Keyboard disconnected.")
    finally:
        hide_waybar()
        binder.widgets_visible = False
        loop.remove_reader(cmd_fd)
        loop.remove_reader(udev_sock.fileno())
        udev_sock.close()
        os.close(cmd_fd)
        try:
            tablet_kbd.ungrab()
        except OSError:
            pass
        ui.close()


async def main():
    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)

    binder = TabletBinder()

    while not stop_event.is_set():
        session_task = asyncio.create_task(run_session(binder))
        stop_wait_task = asyncio.create_task(stop_event.wait())

        done, pending = await asyncio.wait(
            {session_task, stop_wait_task},
            return_when=asyncio.FIRST_COMPLETED,
        )

        for task in pending:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        if not stop_event.is_set():
            await asyncio.sleep(1)

    hide_waybar()
    print("\nExiting cleanly.")


if __name__ == "__main__":
    asyncio.run(main())
