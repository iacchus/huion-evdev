#!/usr/bin/env python3
"""Exclusive touchpad grab + UInput pass-through with Easystroke tap-and-hold delay.

When enabled in config.toml under [touchpad_grab], this module preserves normal
libinput touchpad behavior (cursor movement, tap-to-click, 2-finger tap, natural
scrolling, 3/4-finger Sway gestures, dwt) while adding Easystroke-style gestures:

  - 1-finger quick tap -> 1-finger tap-and-hold:
      * Move >= `move_threshold_px` before `hold_delay_ms` -> GESTURING (BTN_LEFT)
      * Hold still until `hold_delay_ms` expires -> DRAGGING (BTN_LEFT drag-and-drop)
      * Release quickly -> Click (BTN_LEFT double-click)

  - 2-finger quick tap -> 1-finger tap-and-hold:
      * Move >= `move_threshold_px` before `hold_delay_ms` -> GESTURING (BTN_RIGHT)
      * Hold still until `hold_delay_ms` expires -> DRAGGING (BTN_RIGHT drag)
      * Release quickly -> Click (BTN_RIGHT)
"""
from __future__ import annotations

import asyncio
import math
import os
import selectors
import socket
import threading
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from evdev import InputDevice, InputEvent, UInput, ecodes, list_devices

if TYPE_CHECKING:
    from .kamvas_core import KamvasDaemon

DEFAULT_CONFIG_PATH = Path.home() / ".config/kamvas-daemon/config.toml"
STROKE_SOCK = "/tmp/kamvas_stroke.sock"

_STATE_IDLE = "IDLE"
_STATE_FIRST_TAP = "FIRST_TAP"
_STATE_PENDING = "PENDING"
_STATE_DRAGGING = "DRAGGING"
_STATE_GESTURING = "GESTURING"


class _StrokeSender:
    def __init__(self, sock_path: str = STROKE_SOCK) -> None:
        self.sock_path = sock_path
        self._sock: socket.socket | None = None

    def send(self, msg: str) -> None:
        try:
            if self._sock is None:
                self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
                self._sock.setblocking(False)
            self._sock.sendto(msg.encode("utf-8"), self.sock_path)
        except OSError:
            if self._sock is not None:
                try:
                    self._sock.close()
                except OSError:
                    pass
                self._sock = None

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None


@dataclass
class TouchpadGrabConfig:
    enabled: bool = False
    target_device_keywords: tuple[str, ...] = ()
    exclude_device_keywords: tuple[str, ...] = (
        "kamvas",
        "huion",
        "opentabletdriver",
        "virtual",
    )
    passthrough_uinput_name: str = "Kamvas-Virtual-Touchpad-Passthrough"
    tap_max_ms: int = 220
    double_tap_window_ms: int = 320
    hold_delay_ms: int = 220
    move_threshold_px: float = 16.0
    pixel_scale: float = 0.25
    freeze_cursor: bool = True
    cancel_timeout_on_move: bool = True
    debug_log: bool = False


def _resolve_cfg_path(explicit_path: str | Path | None = None) -> Path:
    if explicit_path is not None:
        return Path(explicit_path).expanduser()
    env_path = os.environ.get("KAMVAS_CONFIG")
    if env_path:
        return Path(env_path).expanduser()
    return DEFAULT_CONFIG_PATH


def load_touchpad_grab_config(
    explicit_path: str | Path | None = None,
) -> TouchpadGrabConfig:
    cfg_path = _resolve_cfg_path(explicit_path)
    if not cfg_path.exists():
        return TouchpadGrabConfig()
    with cfg_path.open("rb") as fh:
        raw = tomllib.load(fh)
    sec = raw.get("touchpad_grab")
    if not isinstance(sec, dict):
        return TouchpadGrabConfig()

    raw_kw = sec.get("target_device_keywords", [])
    raw_ex = sec.get(
        "exclude_device_keywords",
        ["kamvas", "huion", "opentabletdriver", "virtual"],
    )
    return TouchpadGrabConfig(
        enabled=bool(sec.get("enabled", False)),
        target_device_keywords=tuple(str(k).strip().lower() for k in raw_kw if str(k).strip()),
        exclude_device_keywords=tuple(str(k).strip().lower() for k in raw_ex if str(k).strip()),
        passthrough_uinput_name=str(
            sec.get("passthrough_uinput_name", "Kamvas-Virtual-Touchpad-Passthrough")
        ).strip()
        or "Kamvas-Virtual-Touchpad-Passthrough",
        tap_max_ms=max(60, int(sec.get("tap_max_ms", 220))),
        double_tap_window_ms=max(100, int(sec.get("double_tap_window_ms", 320))),
        hold_delay_ms=max(40, int(sec.get("hold_delay_ms", 220))),
        move_threshold_px=max(2.0, float(sec.get("move_threshold_px", 16.0))),
        pixel_scale=max(0.02, float(sec.get("pixel_scale", 0.25))),
        freeze_cursor=bool(sec.get("freeze_cursor", True)),
        cancel_timeout_on_move=bool(sec.get("cancel_timeout_on_move", True)),
        debug_log=bool(sec.get("debug_log", False)),
    )


def is_target_touchpad_device(dev: InputDevice, cfg: TouchpadGrabConfig) -> bool:
    name_lower = (dev.name or "").lower()
    if not name_lower:
        return False
    if name_lower == cfg.passthrough_uinput_name.lower():
        return False
    if any(ex in name_lower for ex in cfg.exclude_device_keywords):
        return False
    if cfg.target_device_keywords:
        return any(kw in name_lower for kw in cfg.target_device_keywords)

    caps = dev.capabilities(absinfo=False)
    key_codes = set(caps.get(ecodes.EV_KEY, []))
    abs_codes = set(caps.get(ecodes.EV_ABS, []))
    has_mt = ecodes.ABS_MT_POSITION_X in abs_codes and ecodes.ABS_MT_POSITION_Y in abs_codes
    has_touch = ecodes.BTN_TOUCH in key_codes and ecodes.BTN_TOOL_FINGER in key_codes
    is_pen = ecodes.BTN_TOOL_PEN in key_codes
    return has_mt and has_touch and not is_pen


def _create_passthrough_uinput(dev: InputDevice, name: str) -> UInput:
    try:
        return UInput.from_device(dev, name=name)
    except Exception:
        caps = dev.capabilities(absinfo=True)
        filtered: dict[int, Any] = {}
        for ev_type, codes in caps.items():
            if ev_type == ecodes.EV_SYN:
                continue
            filtered[ev_type] = codes
        return UInput(filtered, name=name)


class TouchpadPassthroughState:
    """State machine for touchpad tap -> tap-and-hold (delay) -> gesture vs drag."""

    def __init__(
        self,
        cfg: TouchpadGrabConfig,
        *,
        get_profile: Any = None,
        send_stroke: Any = None,
        clock: Any = None,
    ) -> None:
        self.cfg = cfg
        self._get_profile = get_profile or (lambda: "Desktop")
        self._clock = clock or time.monotonic
        self._sender: _StrokeSender | None = None
        if send_stroke is None:
            self._sender = _StrokeSender()
            self._send_stroke = self._sender.send
        else:
            self._send_stroke = send_stroke

        self.mode = _STATE_IDLE
        self._first_touch_ts = 0.0
        self._first_max_fingers = 1
        self._first_start_xy: tuple[float, float] | None = None
        self._first_cur_xy: tuple[float, float] | None = None

        self._armed_until = 0.0
        self._armed_btn: int = ecodes.BTN_LEFT
        self._armed_btn_name: str = "BTN_LEFT"

        self._cur_slot = 0
        self._pending_start_xy: tuple[float, float] | None = None
        self._pending_cur_xy: tuple[float, float] | None = None
        self._last_stroke_xy: tuple[float, float] | None = None
        self._stroke_dx = 0.0
        self._stroke_dy = 0.0
        self._batch_moved = False
        self._timeout_cancelled = False

        self._tracking_id = 100
        self._dragging_btn: int | None = None

    def close(self) -> None:
        if self._sender is not None:
            self._sender.close()

    def on_hold_timeout(self) -> list[tuple[int, int, int]]:
        """Called when `hold_delay_ms` expires while still in PENDING."""
        if self.mode != _STATE_PENDING:
            return []
        self.mode = _STATE_DRAGGING
        btn = self._armed_btn
        self._dragging_btn = btn
        if self.cfg.debug_log:
            print(f"[TOUCHPAD_GRAB] Hold delay reached ({self._armed_btn_name}) -> DRAGGING")

        if not self.cfg.freeze_cursor:
            return [
                (ecodes.EV_KEY, btn, 1),
                (ecodes.EV_SYN, ecodes.SYN_REPORT, 0),
            ]

        self._tracking_id += 1
        x, y = self._pending_cur_xy or self._pending_start_xy or (0.0, 0.0)
        ix, iy = int(round(x)), int(round(y))
        return [
            (ecodes.EV_ABS, ecodes.ABS_MT_SLOT, 0),
            (ecodes.EV_ABS, ecodes.ABS_MT_TRACKING_ID, self._tracking_id),
            (ecodes.EV_ABS, ecodes.ABS_MT_POSITION_X, ix),
            (ecodes.EV_ABS, ecodes.ABS_MT_POSITION_Y, iy),
            (ecodes.EV_KEY, ecodes.BTN_TOUCH, 1),
            (ecodes.EV_KEY, ecodes.BTN_TOOL_FINGER, 1),
            (ecodes.EV_ABS, ecodes.ABS_X, ix),
            (ecodes.EV_ABS, ecodes.ABS_Y, iy),
            (ecodes.EV_KEY, btn, 1),
            (ecodes.EV_SYN, ecodes.SYN_REPORT, 0),
        ]

    def _update_xy(self, ev_code: int, ev_value: int, cur: tuple[float, float] | None) -> tuple[float, float]:
        cx, cy = cur if cur is not None else (0.0, 0.0)
        if ev_code in (ecodes.ABS_MT_POSITION_X, ecodes.ABS_X):
            return (float(ev_value), cy)
        if ev_code in (ecodes.ABS_MT_POSITION_Y, ecodes.ABS_Y):
            return (cx, float(ev_value))
        return (cx, cy)

    def filter_event(
        self, ev_type: int, ev_code: int, ev_value: int
    ) -> tuple[list[tuple[int, int, int]], str | None]:
        now = self._clock()

        if ev_type == ecodes.EV_ABS and ev_code == ecodes.ABS_MT_SLOT:
            self._cur_slot = ev_value

        # Track finger count & tap timing during IDLE / FIRST_TAP
        if self.mode == _STATE_IDLE:
            if ev_type == ecodes.EV_KEY and ev_code == ecodes.BTN_TOUCH and ev_value == 1:
                if now <= self._armed_until:
                    self.mode = _STATE_PENDING
                    self._armed_until = 0.0
                    self._pending_start_xy = None
                    self._pending_cur_xy = None
                    self._stroke_dx = 0.0
                    self._stroke_dy = 0.0
                    self._batch_moved = False
                    self._timeout_cancelled = False
                    if self.cfg.debug_log:
                        print(f"[TOUCHPAD_GRAB] Second touch ({self._armed_btn_name}) -> PENDING")
                    if not self.cfg.freeze_cursor:
                        return [(ev_type, ev_code, ev_value)], "start"
                    return [], "start"
                self.mode = _STATE_FIRST_TAP
                self._first_touch_ts = now
                self._first_max_fingers = 1
                self._first_start_xy = None
                self._first_cur_xy = None
            return [(ev_type, ev_code, ev_value)], None

        if self.mode == _STATE_FIRST_TAP:
            if ev_type == ecodes.EV_KEY:
                if ev_code == ecodes.BTN_TOOL_DOUBLETAP and ev_value == 1:
                    self._first_max_fingers = max(self._first_max_fingers, 2)
                elif ev_code in (ecodes.BTN_TOOL_TRIPLETAP, ecodes.BTN_TOOL_QUADTAP) and ev_value == 1:
                    self._first_max_fingers = max(self._first_max_fingers, 3)
                elif ev_code == ecodes.BTN_TOUCH and ev_value == 0:
                    dur_ms = (now - self._first_touch_ts) * 1000.0
                    moved_px = 0.0
                    if self._first_start_xy and self._first_cur_xy:
                        moved_px = (
                            math.hypot(
                                self._first_cur_xy[0] - self._first_start_xy[0],
                                self._first_cur_xy[1] - self._first_start_xy[1],
                            )
                            * self.cfg.pixel_scale
                        )
                    self.mode = _STATE_IDLE
                    if (
                        dur_ms <= self.cfg.tap_max_ms
                        and moved_px <= self.cfg.move_threshold_px * 1.5
                        and self._first_max_fingers in (1, 2)
                    ):
                        self._armed_until = now + (self.cfg.double_tap_window_ms / 1000.0)
                        if self._first_max_fingers == 1:
                            self._armed_btn = ecodes.BTN_LEFT
                            self._armed_btn_name = "BTN_LEFT"
                        else:
                            self._armed_btn = ecodes.BTN_RIGHT
                            self._armed_btn_name = "BTN_RIGHT"
                        if self.cfg.debug_log:
                            print(
                                f"[TOUCHPAD_GRAB] Tap ({self._first_max_fingers}f, {dur_ms:.0f}ms) "
                                f"armed {self._armed_btn_name}"
                            )
                    return [(ev_type, ev_code, ev_value)], None
            elif ev_type == ecodes.EV_ABS and ev_code in (
                ecodes.ABS_MT_POSITION_X,
                ecodes.ABS_MT_POSITION_Y,
                ecodes.ABS_X,
                ecodes.ABS_Y,
            ):
                if self._cur_slot == 0 or ev_code in (ecodes.ABS_X, ecodes.ABS_Y):
                    self._first_cur_xy = self._update_xy(ev_code, ev_value, self._first_cur_xy)
            elif ev_type == ecodes.EV_SYN and ev_code == ecodes.SYN_REPORT:
                if self._first_start_xy is None and self._first_cur_xy is not None:
                    self._first_start_xy = self._first_cur_xy
            return [(ev_type, ev_code, ev_value)], None

        if self.mode == _STATE_PENDING:
            if ev_type == ecodes.EV_KEY and ev_code in (
                ecodes.BTN_TOOL_DOUBLETAP,
                ecodes.BTN_TOOL_TRIPLETAP,
                ecodes.BTN_TOOL_QUADTAP,
            ) and ev_value == 1:
                # Multi-finger touch cancels gesture pending -> fall back to drag/normal
                return self.on_hold_timeout(), "cancel"

            if ev_type == ecodes.EV_KEY and ev_code == ecodes.BTN_TOUCH and ev_value == 0:
                # Quick second tap -> emit click
                btn = self._armed_btn
                self.mode = _STATE_IDLE
                if self.cfg.debug_log:
                    print(f"[TOUCHPAD_GRAB] Quick 2nd tap ({self._armed_btn_name}) -> CLICK")
                out = [
                    (ecodes.EV_KEY, btn, 1),
                    (ecodes.EV_SYN, ecodes.SYN_REPORT, 0),
                    (ecodes.EV_KEY, btn, 0),
                    (ecodes.EV_SYN, ecodes.SYN_REPORT, 0),
                ]
                if not self.cfg.freeze_cursor:
                    out.append((ev_type, ev_code, ev_value))
                return out, "cancel"

            if ev_type == ecodes.EV_ABS and ev_code in (
                ecodes.ABS_MT_POSITION_X,
                ecodes.ABS_MT_POSITION_Y,
                ecodes.ABS_X,
                ecodes.ABS_Y,
            ) and (self._cur_slot == 0 or ev_code in (ecodes.ABS_X, ecodes.ABS_Y)):
                self._pending_cur_xy = self._update_xy(ev_code, ev_value, self._pending_cur_xy)
            elif ev_type == ecodes.EV_SYN and ev_code == ecodes.SYN_REPORT:
                if self._pending_cur_xy is not None:
                    if self._pending_start_xy is None:
                        self._pending_start_xy = self._pending_cur_xy
                    else:
                        nxt = self._pending_cur_xy
                        dx = (nxt[0] - self._pending_start_xy[0]) * self.cfg.pixel_scale
                        dy = (nxt[1] - self._pending_start_xy[1]) * self.cfg.pixel_scale
                        dist = math.hypot(dx, dy)
                        if dist >= self.cfg.move_threshold_px:
                            self.mode = _STATE_GESTURING
                            self._stroke_dx = dx
                            self._stroke_dy = dy
                            self._last_stroke_xy = nxt
                            prof = self._get_profile()
                            btn_name = self._armed_btn_name
                            self._send_stroke(f"MOUSE_START:{prof}@{btn_name}:0,0")
                            self._send_stroke(f"MOUSE_PT:{dx:.1f},{dy:.1f}")
                            if self.cfg.debug_log:
                                print(
                                    f"[TOUCHPAD_GRAB] Threshold reached ({dist:.1f}px, {btn_name}) -> GESTURING"
                                )
                            if not self.cfg.freeze_cursor:
                                return [(ev_type, ev_code, ev_value)], "cancel"
                            return [], "cancel"
                        if (
                            self.cfg.cancel_timeout_on_move
                            and not self._timeout_cancelled
                            and dist >= min(2.0, self.cfg.move_threshold_px * 0.5)
                        ):
                            self._timeout_cancelled = True
                            if self.cfg.debug_log:
                                print(
                                    f"[TOUCHPAD_GRAB] Movement started ({dist:.1f}px) -> cancel hold timeout"
                                )
                            if not self.cfg.freeze_cursor:
                                return [(ev_type, ev_code, ev_value)], "cancel"
                            return [], "cancel"
            if not self.cfg.freeze_cursor:
                return [(ev_type, ev_code, ev_value)], None
            return [], None

        if self.mode == _STATE_GESTURING:
            if ev_type == ecodes.EV_KEY and ev_code == ecodes.BTN_TOUCH and ev_value == 0:
                self.mode = _STATE_IDLE
                prof = self._get_profile()
                btn_name = self._armed_btn_name
                self._send_stroke(f"MOUSE_END:{prof}@{btn_name}")
                if self.cfg.debug_log:
                    print(f"[TOUCHPAD_GRAB] Gesture end (profile={prof}, btn={btn_name}) -> IDLE")
                self._pending_start_xy = None
                self._pending_cur_xy = None
                self._last_stroke_xy = None
                if not self.cfg.freeze_cursor:
                    return [(ev_type, ev_code, ev_value)], "cancel"
                return [], "cancel"

            if ev_type == ecodes.EV_ABS and ev_code in (
                ecodes.ABS_MT_POSITION_X,
                ecodes.ABS_MT_POSITION_Y,
                ecodes.ABS_X,
                ecodes.ABS_Y,
            ) and (self._cur_slot == 0 or ev_code in (ecodes.ABS_X, ecodes.ABS_Y)):
                nxt = self._update_xy(ev_code, ev_value, self._last_stroke_xy or self._pending_cur_xy)
                if self._last_stroke_xy is not None:
                    self._stroke_dx += (nxt[0] - self._last_stroke_xy[0]) * self.cfg.pixel_scale
                    self._stroke_dy += (nxt[1] - self._last_stroke_xy[1]) * self.cfg.pixel_scale
                self._last_stroke_xy = nxt
                self._batch_moved = True
                if not self.cfg.freeze_cursor:
                    return [(ev_type, ev_code, ev_value)], None
                return [], None

            if ev_type == ecodes.EV_SYN and ev_code == ecodes.SYN_REPORT:
                if self._batch_moved:
                    self._batch_moved = False
                    self._send_stroke(f"MOUSE_PT:{self._stroke_dx:.1f},{self._stroke_dy:.1f}")
                if not self.cfg.freeze_cursor:
                    return [(ev_type, ev_code, ev_value)], None
                return [], None

            if not self.cfg.freeze_cursor:
                return [(ev_type, ev_code, ev_value)], None
            return [], None

        if self.mode == _STATE_DRAGGING:
            if ev_type == ecodes.EV_KEY and ev_code == ecodes.BTN_TOUCH and ev_value == 0:
                btn = self._dragging_btn or self._armed_btn
                self._dragging_btn = None
                self.mode = _STATE_IDLE
                if self.cfg.debug_log:
                    print(f"[TOUCHPAD_GRAB] Drag end ({self._armed_btn_name}) -> IDLE")
                return [
                    (ecodes.EV_KEY, btn, 0),
                    (ev_type, ev_code, ev_value),
                ], "cancel"
            return [(ev_type, ev_code, ev_value)], None

        return [(ev_type, ev_code, ev_value)], None


class TouchpadPassthroughThread:
    """Dedicated non-blocking selector thread for a single grabbed touchpad."""

    def __init__(
        self,
        path: str,
        cfg: TouchpadGrabConfig,
        get_profile: Any,
        on_exit: Any,
    ) -> None:
        self.path = path
        self.cfg = cfg
        self.get_profile = get_profile
        self.on_exit = on_exit
        self._stop_event = threading.Event()
        self._wake_r, self._wake_w = os.pipe()
        os.set_blocking(self._wake_r, False)
        os.set_blocking(self._wake_w, False)
        self._thread = threading.Thread(
            target=self._run,
            name=f"kamvas-touchpad-{Path(path).name}",
            daemon=True,
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        try:
            os.write(self._wake_w, b"q")
        except OSError:
            pass

    def join(self, timeout: float = 1.5) -> None:
        self._thread.join(timeout=timeout)
        for fd in (self._wake_r, self._wake_w):
            try:
                os.close(fd)
            except OSError:
                pass

    def _run(self) -> None:
        dev: InputDevice | None = None
        ui: UInput | None = None
        grabbed = False
        state = TouchpadPassthroughState(self.cfg, get_profile=self.get_profile)
        sel = selectors.DefaultSelector()
        deadline: float | None = None

        try:
            dev = InputDevice(self.path)
            os.set_blocking(dev.fd, False)
            dev.grab()
            grabbed = True
            ui = _create_passthrough_uinput(dev, self.cfg.passthrough_uinput_name)
            sel.register(dev.fd, selectors.EVENT_READ, data="dev")
            sel.register(self._wake_r, selectors.EVENT_READ, data="wake")
            if self.cfg.debug_log:
                print(
                    f"[TOUCHPAD_GRAB] Attached {self.path} -> {dev.name} "
                    f"(hold_delay={self.cfg.hold_delay_ms}ms, threshold={self.cfg.move_threshold_px}px)"
                )

            delay_s = self.cfg.hold_delay_ms / 1000.0

            while not self._stop_event.is_set():
                timeout: float | None = None
                if deadline is not None:
                    timeout = max(0.0, deadline - time.monotonic())

                events = sel.select(timeout=timeout)

                if deadline is not None and time.monotonic() >= deadline:
                    deadline = None
                    for ev_type, ev_code, ev_value in state.on_hold_timeout():
                        ui.write(ev_type, ev_code, ev_value)

                if not events:
                    continue

                for key, _mask in events:
                    if key.data == "wake":
                        try:
                            os.read(self._wake_r, 64)
                        except OSError:
                            pass
                        continue

                    try:
                        batch = list(dev.read())
                    except BlockingIOError:
                        continue

                    for event in batch:
                        out_events, timer_action = state.filter_event(
                            event.type, event.code, event.value
                        )
                        if timer_action == "start":
                            deadline = time.monotonic() + delay_s
                        elif timer_action == "cancel":
                            deadline = None

                        for ev_type, ev_code, ev_value in out_events:
                            ui.write(ev_type, ev_code, ev_value)
        except OSError as exc:
            if self.cfg.debug_log:
                print(f"[TOUCHPAD_GRAB] Detached {self.path}: {exc}")
        finally:
            sel.close()
            state.close()
            if ui is not None and state.mode == _STATE_DRAGGING and state._dragging_btn is not None:
                try:
                    ui.write(ecodes.EV_KEY, state._dragging_btn, 0)
                    ui.write(ecodes.EV_SYN, ecodes.SYN_REPORT, 0)
                except OSError:
                    pass
            if grabbed and dev is not None:
                try:
                    dev.ungrab()
                except OSError:
                    pass
            if ui is not None:
                try:
                    ui.close()
                except OSError:
                    pass
            if dev is not None:
                try:
                    dev.close()
                except OSError:
                    pass
            self.on_exit(self.path)


def _scan_touchpad_paths(cfg: TouchpadGrabConfig, active_paths: set[str]) -> list[str]:
    found: list[str] = []
    for path in list_devices():
        if path in active_paths:
            continue
        try:
            dev = InputDevice(path)
            try:
                if is_target_touchpad_device(dev, cfg):
                    found.append(path)
            finally:
                dev.close()
        except OSError:
            continue
    return found


async def run_touchpad_grab_watcher(daemon: KamvasDaemon, cfg: TouchpadGrabConfig) -> None:
    """Continuously discover and grab physical touchpad devices in dedicated threads."""
    workers: dict[str, TouchpadPassthroughThread] = {}
    lock = threading.Lock()

    def _on_exit(path: str) -> None:
        with lock:
            workers.pop(path, None)

    try:
        while True:
            with lock:
                active_paths = set(workers.keys())
            new_paths = await asyncio.to_thread(_scan_touchpad_paths, cfg, active_paths)
            for path in new_paths:
                worker = TouchpadPassthroughThread(
                    path,
                    cfg,
                    get_profile=lambda: daemon.state.active_profile or "Desktop",
                    on_exit=_on_exit,
                )
                with lock:
                    if path in workers:
                        continue
                    workers[path] = worker
                worker.start()
            await asyncio.sleep(2.0)
    finally:
        with lock:
            current_workers = list(workers.values())
            workers.clear()
        for w in current_workers:
            w.stop()
        for w in current_workers:
            w.join()


def install_touchpad_grab(
    daemon: KamvasDaemon,
    config_path: str | Path | None = None,
) -> TouchpadGrabConfig:
    """Load [touchpad_grab] config and return it (started by kamvas_daemon)."""
    cfg = load_touchpad_grab_config(config_path)
    if cfg.enabled and (daemon.verbose or cfg.debug_log):
        print(
            f"[TOUCHPAD_GRAB] Enabled (tap_max={cfg.tap_max_ms}ms, "
            f"double_tap_window={cfg.double_tap_window_ms}ms, "
            f"hold_delay={cfg.hold_delay_ms}ms, threshold={cfg.move_threshold_px}px)"
        )
    return cfg
