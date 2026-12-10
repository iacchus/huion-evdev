#!/usr/bin/env python3
import os
import stat
import json
import signal
import socket
import asyncio
import subprocess
import evdev
from evdev import UInput, ecodes as e

OTD_DEVICE_NAME = "OpenTabletDriver Virtual Keyboard"
PHYSICAL_TABLET_PREFIX = "HUION Huion Tablet_GS1333"

KRITA_PIPE = "/tmp/krita_pipe"
CMD_PIPE = "/tmp/tablet_binder_cmd"

PROFILE_STATE_FILE = "/tmp/waybar_tablet_profile.json"
TOP_STATE_FILE = "/tmp/waybar_wheel_top.json"
BOTTOM_STATE_FILE = "/tmp/waybar_wheel_bottom.json"

TOP_WAYBAR_SIGNAL = "SIGRTMIN+8"
BOTTOM_WAYBAR_SIGNAL = "SIGRTMIN+9"
PROFILE_WAYBAR_SIGNAL = "SIGRTMIN+10"

# =====================================================================
# PROFILES CONFIGURATION
# =====================================================================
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
                "name": "Undo/Redo",
                "icon": "😱",
                "class": "undoredo",
                "down": [e.KEY_LEFTCTRL, e.KEY_Z],
                "up": [e.KEY_LEFTCTRL, e.KEY_LEFTSHIFT, e.KEY_Z],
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
                "name": "zoom",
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
            e.KEY_F15: {"action": "cycle_profile"},
            e.KEY_F16: {"pipe": "edit_undo"},
            e.KEY_F16: {"pipe": "edit_redo"},
            e.KEY_F18: {"pipe": "reset_canvas_rotation"},
            e.KEY_F19: {"keys": [e.KEY_LEFTMETA, e.KEY_G]},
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
            {
                "name": "Workspaces",
                "icon": "📑",
                "class": "tabs",
                "down": [e.KEY_PAGEUP],
                "up": [e.KEY_PAGEDOWN],
            },
        ],
        "express_keys": {
            e.KEY_F15: {"action": "cycle_profile"},
            e.KEY_F16: {"keys": [e.KEY_LEFTCTRL, e.KEY_Z]},
            e.KEY_F17: {"keys": [e.KEY_LEFTCTRL, e.KEY_LEFTSHIFT, e.KEY_Z]},
            e.KEY_F18: {"keys": [e.KEY_LEFTALT, e.KEY_LEFT]},
            e.KEY_F18: {"keys": [e.KEY_LEFTALT, e.KEY_RIGHT]},
            e.KEY_F19: {"keys": [e.KEY_LEFTMETA, e.KEY_G]},
        },
    },
]

EXPRESS_KEY_CODES = {e.KEY_F15, e.KEY_F16, e.KEY_F17, e.KEY_F18, e.KEY_F19}

INTERCEPTED_KEYS = {
    e.KEY_F13,
    e.KEY_F14,
    e.KEY_F20,
    e.KEY_F21,
    e.KEY_F22,
    e.KEY_F23,
    *EXPRESS_KEY_CODES,
}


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


def update_wheel_waybar(state_file, mode, label_prefix, signal_name):
    #  payload = {
    #      "text": f"{mode['icon']} {label_prefix}: {mode['name']}",
    #      "tooltip": f"{label_prefix} Wheel Mode: {mode['name']}\nLeft-click: Next | Right-click: Previous",
    #      "class": mode["class"],
    #  }
    payload = {
        "text": f"{mode['icon']}  {mode['name']}",
        "tooltip": f"{label_prefix} Wheel Mode: {mode['name']}\nLeft-click: Next | Right-click: Previous",
        "class": mode["class"],
    }
    write_waybar_payload(state_file, payload, signal_name)


def update_profile_waybar(profile):
    payload = {
        "text": f"{profile['icon']}  {profile['name']}",
        "tooltip": f"Active Tablet Profile: {profile['name']}\nLeft-click: Next | Right-click: Previous",
        "class": profile["class"],
    }
    write_waybar_payload(PROFILE_STATE_FILE, payload, PROFILE_WAYBAR_SIGNAL)


def hide_waybar():
    empty_payload = {"text": "", "class": "hidden"}
    write_waybar_payload(PROFILE_STATE_FILE, empty_payload, PROFILE_WAYBAR_SIGNAL)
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
        self.profile_idx = 0
        # Remember each profile's active wheel indices independently
        self.top_indices = [0] * len(PROFILES)
        self.bottom_indices = [0] * len(PROFILES)
        self.widgets_visible = False
        self.pipe_buf = ""
        self._sync_task = None

    @property
    def current_profile(self):
        return PROFILES[self.profile_idx]

    @property
    def top_modes(self):
        return self.current_profile["top_wheel"]

    @property
    def bottom_modes(self):
        return self.current_profile["bottom_wheel"]

    @property
    def top_idx(self):
        return self.top_indices[self.profile_idx]

    @top_idx.setter
    def top_idx(self, value):
        self.top_indices[self.profile_idx] = value

    @property
    def bottom_idx(self):
        return self.bottom_indices[self.profile_idx]

    @bottom_idx.setter
    def bottom_idx(self, value):
        self.bottom_indices[self.profile_idx] = value

    def refresh_all_waybar(self):
        if not self.widgets_visible:
            return
        update_profile_waybar(self.current_profile)
        update_wheel_waybar(TOP_STATE_FILE, self.top_modes[self.top_idx], "Top", TOP_WAYBAR_SIGNAL)
        update_wheel_waybar(BOTTOM_STATE_FILE, self.bottom_modes[self.bottom_idx], "Bot", BOTTOM_WAYBAR_SIGNAL)

    def sync_visibility(self):
        present = is_physical_tablet_connected()
        if present and not self.widgets_visible:
            print("Physical Huion tablet detected -> Showing Waybar widgets.")
            self.widgets_visible = True
            self.refresh_all_waybar()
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

    def cycle_profile(self, step=1):
        self.profile_idx = (self.profile_idx + step) % len(PROFILES)
        print(f"Switched profile to: {self.current_profile['name']}")
        self.refresh_all_waybar()

    def set_profile_by_name(self, name):
        for idx, prof in enumerate(PROFILES):
            if prof["name"].lower() == name.lower():
                if self.profile_idx != idx:
                    self.profile_idx = idx
                    print(f"Auto-switched profile to: {prof['name']}")
                    self.refresh_all_waybar()
                return

    def cycle_top(self, step=1):
        self.top_idx = (self.top_idx + step) % len(self.top_modes)
        active = self.top_modes[self.top_idx]
        send_krita_pipe(active.get("pipe"))
        if self.widgets_visible:
            update_wheel_waybar(TOP_STATE_FILE, active, "Top", TOP_WAYBAR_SIGNAL)

    def cycle_bottom(self, step=1):
        self.bottom_idx = (self.bottom_idx + step) % len(self.bottom_modes)
        active = self.bottom_modes[self.bottom_idx]
        run_script(active.get("script"))
        if self.widgets_visible:
            update_wheel_waybar(BOTTOM_STATE_FILE, active, "Bot", BOTTOM_WAYBAR_SIGNAL)

    def execute_wheel_step(self, ui, mode, direction):
        pipe_key = f"{direction}_pipe"
        if pipe_key in mode:
            send_krita_pipe(mode[pipe_key])
        elif direction in mode:
            send_combo(ui, mode[direction])

    def execute_express_key(self, ui, code):
        binding = self.current_profile.get("express_keys", {}).get(code)
        if not binding:
            return
        if binding.get("action") == "cycle_profile":
            self.cycle_profile(1)
        if "pipe" in binding:
            send_krita_pipe(binding["pipe"])
        if "keys" in binding:
            send_combo(ui, binding["keys"])
        if "script" in binding:
            run_script(binding["script"])

    def on_pipe_readable(self, cmd_fd):
        try:
            data = os.read(cmd_fd, 1024).decode("utf-8", errors="ignore")
        except BlockingIOError:
            return

        self.pipe_buf += data
        while "\n" in self.pipe_buf:
            line, self.pipe_buf = self.pipe_buf.split("\n", 1)
            cmd = line.strip()
            if cmd == "cycle_profile":
                self.cycle_profile(1)
            elif cmd == "cycle_profile_prev":
                self.cycle_profile(-1)
            elif cmd.startswith("set_profile:"):
                self.set_profile_by_name(cmd.split(":", 1)[1])
            elif cmd == "cycle_top":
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

            if event.code == e.KEY_F13:
                self.cycle_top(1)
            elif event.code == e.KEY_F20:
                self.execute_wheel_step(ui, self.top_modes[self.top_idx], "down")
            elif event.code == e.KEY_F21:
                self.execute_wheel_step(ui, self.top_modes[self.top_idx], "up")
            elif event.code == e.KEY_F14:
                self.cycle_bottom(1)
            elif event.code == e.KEY_F22:
                self.execute_wheel_step(ui, self.bottom_modes[self.bottom_idx], "down")
            elif event.code == e.KEY_F23:
                self.execute_wheel_step(ui, self.bottom_modes[self.bottom_idx], "up")
            elif event.code in EXPRESS_KEY_CODES:
                self.execute_express_key(ui, event.code)


def collect_all_uinput_keys(raw_keys):
    extra_keys = set()
    for prof in PROFILES:
        for mode in prof["top_wheel"] + prof["bottom_wheel"]:
            extra_keys.update(mode.get("up", []))
            extra_keys.update(mode.get("down", []))
        for binding in prof.get("express_keys", {}).values():
            extra_keys.update(binding.get("keys", []))
    return list(set(raw_keys) | extra_keys)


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
    all_keys = collect_all_uinput_keys(caps.get(e.EV_KEY, []))
    ui_caps: dict[int, list[int]] = {e.EV_KEY: all_keys}

    ui = UInput(ui_caps, name="OTD Script Pass-Through")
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
