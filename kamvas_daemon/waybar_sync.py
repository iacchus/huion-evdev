#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import json
import os
import socket
import stat
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import evdev

PHYSICAL_TABLET_PREFIX = "HUION Huion Tablet_GS1333"
CMD_PIPE = "/tmp/tablet_binder_cmd"
PROFILE_STATE_FILE = "/tmp/waybar_tablet_profile.json"
TOP_STATE_FILE = "/tmp/waybar_wheel_top.json"
BOTTOM_STATE_FILE = "/tmp/waybar_wheel_bottom.json"
KNOB_STATE_FILE = "/tmp/waybar_wheel_knob.json"
TOP_WAYBAR_SIGNAL = "SIGRTMIN+8"
BOTTOM_WAYBAR_SIGNAL = "SIGRTMIN+9"
PROFILE_WAYBAR_SIGNAL = "SIGRTMIN+10"
KNOB_WAYBAR_SIGNAL = "SIGRTMIN+11"


def is_physical_tablet_connected(prefix: str = PHYSICAL_TABLET_PREFIX) -> bool:
    for path in evdev.list_devices():
        dev = None
        try:
            dev = evdev.InputDevice(path)
            if (dev.name or "").startswith(prefix):
                return True
        except OSError:
            continue
        finally:
            if dev is not None:
                try:
                    dev.close()
                except OSError:
                    pass
    return False


def ensure_cmd_pipe(pipe_path: str = CMD_PIPE) -> int:
    if os.path.exists(pipe_path) and not stat.S_ISFIFO(os.stat(pipe_path).st_mode):
        os.remove(pipe_path)
    if not os.path.exists(pipe_path):
        os.mkfifo(pipe_path)
    return os.open(pipe_path, os.O_RDWR | os.O_NONBLOCK)


def setup_udev_socket() -> socket.socket:
    sock = socket.socket(socket.AF_NETLINK, socket.SOCK_DGRAM, 15)
    sock.bind((os.getpid(), 1))
    sock.setblocking(False)
    return sock


def write_waybar_payload(state_file: str, payload: dict[str, Any], signal_name: str) -> None:
    tmp_file = f"{state_file}.tmp"
    with open(tmp_file, "w", encoding="utf-8") as f:
        json.dump(payload, f)
    os.replace(tmp_file, state_file)
    subprocess.Popen(
        ["pkill", f"-{signal_name}", "waybar"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def update_wheel_waybar(state_file: str, mode: dict[str, Any], label_prefix: str, signal_name: str) -> None:
    payload = {
        "text": f"{mode['icon']} {mode['name']}",
        "tooltip": f"{label_prefix} Wheel Mode: {mode['name']}\nLeft-click: Next | Right-click: Previous",
        "class": mode.get("class", ""),
    }
    write_waybar_payload(state_file, payload, signal_name)


def update_profile_waybar(profile: dict[str, Any]) -> None:
    payload = {
        "text": f"{profile['icon']} {profile['name']}",
        "tooltip": f"Active Tablet Profile: {profile['name']}\nLeft-click: Next | Right-click: Previous",
        "class": profile.get("class", ""),
    }
    write_waybar_payload(PROFILE_STATE_FILE, payload, PROFILE_WAYBAR_SIGNAL)


def hide_waybar(*, include_knob: bool = False, include_profile: bool = False) -> None:
    empty_payload = {"text": "", "class": "hidden"}
    if include_profile:
        write_waybar_payload(PROFILE_STATE_FILE, empty_payload, PROFILE_WAYBAR_SIGNAL)
    write_waybar_payload(TOP_STATE_FILE, empty_payload, TOP_WAYBAR_SIGNAL)
    write_waybar_payload(BOTTOM_STATE_FILE, empty_payload, BOTTOM_WAYBAR_SIGNAL)
    if include_knob:
        write_waybar_payload(KNOB_STATE_FILE, empty_payload, KNOB_WAYBAR_SIGNAL)


@dataclass
class WaybarStateSync:
    on_command: Callable[[str], None] | None = None
    tablet_prefix: str = PHYSICAL_TABLET_PREFIX
    pipe_path: str = CMD_PIPE
    visible: bool = False
    _profile: dict[str, Any] = field(default_factory=lambda: {"name": "Default", "icon": "✏️", "class": "default"})
    _top_mode: dict[str, Any] | None = None
    _bottom_mode: dict[str, Any] | None = None
    _knob_mode: dict[str, Any] | None = None
    _cmd_fd: int | None = None
    _udev_sock: socket.socket | None = None
    _pipe_buf: str = ""
    _sync_task: asyncio.Task[None] | None = None

    def attach_to_loop(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        target_loop = loop or asyncio.get_running_loop()
        if self._cmd_fd is None:
            self._cmd_fd = ensure_cmd_pipe(self.pipe_path)
            target_loop.add_reader(self._cmd_fd, self._on_pipe_readable)
        if self._udev_sock is None:
            self._udev_sock = setup_udev_socket()
            target_loop.add_reader(self._udev_sock.fileno(), self._on_udev_readable)
        self.sync_visibility()

    def detach_from_loop(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        target_loop = loop or asyncio.get_running_loop()
        if self._cmd_fd is not None:
            try:
                target_loop.remove_reader(self._cmd_fd)
            except Exception:
                pass
            os.close(self._cmd_fd)
            self._cmd_fd = None
        if self._udev_sock is not None:
            try:
                target_loop.remove_reader(self._udev_sock.fileno())
            except Exception:
                pass
            self._udev_sock.close()
            self._udev_sock = None
        self.hide()

    def set_state(
        self,
        *,
        profile: dict[str, Any] | None = None,
        top_mode: dict[str, Any] | None = None,
        bottom_mode: dict[str, Any] | None = None,
        knob_mode: dict[str, Any] | None = None,
    ) -> None:
        if profile is not None:
            self._profile = profile
        if top_mode is not None:
            self._top_mode = top_mode
        if bottom_mode is not None:
            self._bottom_mode = bottom_mode
        self._knob_mode = knob_mode
        self.refresh_profile()
        self.refresh_knob()
        if self.visible:
            self.refresh_all()

    def refresh_profile(self) -> None:
        update_profile_waybar(self._profile)

    def refresh_knob(self) -> None:
        if self._knob_mode is not None:
            update_wheel_waybar(KNOB_STATE_FILE, self._knob_mode, "Knob", KNOB_WAYBAR_SIGNAL)
        else:
            write_waybar_payload(KNOB_STATE_FILE, {"text": "", "class": "hidden"}, KNOB_WAYBAR_SIGNAL)

    def refresh_all(self) -> None:
        self.refresh_profile()
        self.refresh_knob()
        if not self.visible:
            return
        if self._top_mode is not None:
            update_wheel_waybar(TOP_STATE_FILE, self._top_mode, "Top", TOP_WAYBAR_SIGNAL)
        else:
            write_waybar_payload(TOP_STATE_FILE, {"text": "", "class": "hidden"}, TOP_WAYBAR_SIGNAL)
        if self._bottom_mode is not None:
            update_wheel_waybar(BOTTOM_STATE_FILE, self._bottom_mode, "Bot", BOTTOM_WAYBAR_SIGNAL)
        else:
            write_waybar_payload(BOTTOM_STATE_FILE, {"text": "", "class": "hidden"}, BOTTOM_WAYBAR_SIGNAL)

    def sync_visibility(self, force_present: bool | None = None) -> bool:
        present = is_physical_tablet_connected(self.tablet_prefix) if force_present is None else force_present
        if present and not self.visible:
            self.visible = True
            self.refresh_all()
        elif not present and self.visible:
            hide_waybar()
            self.visible = False
        return self.visible

    def hide(self) -> None:
        hide_waybar(include_knob=True, include_profile=True)
        self.visible = False

    async def _debounced_sync(self) -> None:
        await asyncio.sleep(0.15)
        self.sync_visibility()

    def _schedule_sync(self) -> None:
        if self._sync_task and not self._sync_task.done():
            self._sync_task.cancel()
        self._sync_task = asyncio.create_task(self._debounced_sync())

    def _on_pipe_readable(self) -> None:
        if self._cmd_fd is None:
            return
        try:
            data = os.read(self._cmd_fd, 1024).decode("utf-8", errors="ignore")
        except BlockingIOError:
            return
        self._pipe_buf += data
        while "\n" in self._pipe_buf:
            line, self._pipe_buf = self._pipe_buf.split("\n", 1)
            cmd = line.strip()
            if cmd and self.on_command is not None:
                self.on_command(cmd)

    def _on_udev_readable(self) -> None:
        if self._udev_sock is None:
            return
        try:
            raw = self._udev_sock.recv(4096)
            if b"SUBSYSTEM=input" in raw or b"SUBSYSTEM=usb" in raw:
                self._schedule_sync()
        except BlockingIOError:
            pass
