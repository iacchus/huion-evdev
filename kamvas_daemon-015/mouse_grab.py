#!/usr/bin/env python3
"""Exclusive mouse grab + UInput pass-through with Easystroke-style hold delay.

When enabled in config.toml under [mouse_grab], this module intercepts the
configured mouse button (default: BTN_LEFT) using a three-outcome state machine:

  1. Quick tap (released before `hold_delay_ms` and `move_threshold_px`):
     -> Emits a normal click (press + release) on the virtual mouse.
  2. Held still until `hold_delay_ms` expires (movement < `move_threshold_px`):
     -> Enters DRAGGING mode, emits button press, and allows normal
        drag-and-drop / scrollbar dragging until button release.
  3. Moved >= `move_threshold_px` before `hold_delay_ms` expires:
     -> Enters GESTURING mode, suppresses the mouse button so nothing is
        clicked/selected on screen, and streams relative movement
        (MOUSE_START / MOUSE_PT / MOUSE_END) to kamvas_stroke.
"""
from __future__ import annotations

import asyncio
import math
import os
import socket
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from evdev import InputDevice, InputEvent, UInput, ecodes, list_devices

if TYPE_CHECKING:
    from kamvas_core import KamvasDaemon

DEFAULT_CONFIG_PATH = Path.home() / ".config/kamvas-daemon/config.toml"
STROKE_SOCK = "/tmp/kamvas_stroke.sock"

_STATE_IDLE = "IDLE"
_STATE_PENDING = "PENDING"
_STATE_DRAGGING = "DRAGGING"
_STATE_GESTURING = "GESTURING"


def _send_stroke_msg(msg: str) -> None:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(msg.encode("utf-8"), STROKE_SOCK)
    except OSError:
        pass


def _resolve_code(value: int | str) -> int:
    if isinstance(value, int):
        return value
    name = value.strip().upper()
    if name.startswith("0X"):
        return int(name, 16)
    if name.isdigit():
        return int(name, 10)
    if hasattr(ecodes, name):
        return int(getattr(ecodes, name))
    raise ValueError(f"Unknown evdev code name: {value!r}")


@dataclass
class MouseGrabConfig:
    enabled: bool = False
    target_device_keywords: tuple[str, ...] = ()
    exclude_device_keywords: tuple[str, ...] = (
        "kamvas",
        "huion",
        "opentabletdriver",
        "virtual",
        "touchpad",
        "trackpad",
    )
    passthrough_uinput_name: str = "Kamvas-Virtual-Mouse-Passthrough"
    gesture_button: int = ecodes.BTN_LEFT
    hold_delay_ms: int = 220
    move_threshold_px: float = 14.0
    freeze_cursor: bool = True
    debug_log: bool = False


def _resolve_cfg_path(explicit_path: str | Path | None = None) -> Path:
    if explicit_path is not None:
        return Path(explicit_path).expanduser()
    env_path = os.environ.get("KAMVAS_CONFIG")
    if env_path:
        return Path(env_path).expanduser()
    return DEFAULT_CONFIG_PATH


def load_mouse_grab_config(
    explicit_path: str | Path | None = None,
) -> MouseGrabConfig:
    cfg_path = _resolve_cfg_path(explicit_path)
    if not cfg_path.exists():
        return MouseGrabConfig()
    with cfg_path.open("rb") as fh:
        raw = tomllib.load(fh)
    sec = raw.get("mouse_grab")
    if not isinstance(sec, dict):
        return MouseGrabConfig()

    raw_kw = sec.get("target_device_keywords", [])
    raw_ex = sec.get(
        "exclude_device_keywords",
        ["kamvas", "huion", "opentabletdriver", "virtual", "touchpad", "trackpad"],
    )
    btn_val = sec.get("gesture_button", "BTN_LEFT")
    return MouseGrabConfig(
        enabled=bool(sec.get("enabled", False)),
        target_device_keywords=tuple(str(k).strip().lower() for k in raw_kw if str(k).strip()),
        exclude_device_keywords=tuple(str(k).strip().lower() for k in raw_ex if str(k).strip()),
        passthrough_uinput_name=str(
            sec.get("passthrough_uinput_name", "Kamvas-Virtual-Mouse-Passthrough")
        ).strip()
        or "Kamvas-Virtual-Mouse-Passthrough",
        gesture_button=_resolve_code(btn_val),
        hold_delay_ms=max(40, int(sec.get("hold_delay_ms", 220))),
        move_threshold_px=max(2.0, float(sec.get("move_threshold_px", 14.0))),
        freeze_cursor=bool(sec.get("freeze_cursor", True)),
        debug_log=bool(sec.get("debug_log", False)),
    )


def is_target_mouse_device(dev: InputDevice, cfg: MouseGrabConfig) -> bool:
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
    rel_codes = set(caps.get(ecodes.EV_REL, []))
    key_codes = set(caps.get(ecodes.EV_KEY, []))
    abs_codes = set(caps.get(ecodes.EV_ABS, []))
    has_xy_rel = ecodes.REL_X in rel_codes and ecodes.REL_Y in rel_codes
    has_btn = cfg.gesture_button in key_codes
    is_tablet_or_touchpad = (
        ecodes.BTN_TOOL_PEN in key_codes or ecodes.ABS_MT_POSITION_X in abs_codes
    )
    return has_xy_rel and has_btn and not is_tablet_or_touchpad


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


class MousePassthroughState:
    """Pure state machine for mouse hold-delay vs gesture recognition."""

    def __init__(
        self,
        cfg: MouseGrabConfig,
        *,
        get_profile: Any = None,
        send_stroke: Any = None,
    ) -> None:
        self.cfg = cfg
        self._get_profile = get_profile or (lambda: "Desktop")
        self._send_stroke = send_stroke or _send_stroke_msg
        self.mode = _STATE_IDLE
        self.dx_acc = 0.0
        self.dy_acc = 0.0
        self._batch_moved = False

    def on_hold_timeout(self) -> list[tuple[int, int, int]]:
        """Called when `hold_delay_ms` expires while still in PENDING."""
        if self.mode != _STATE_PENDING:
            return []
        self.mode = _STATE_DRAGGING
        if self.cfg.debug_log:
            print("[MOUSE_GRAB] Hold delay reached -> DRAGGING")
        out: list[tuple[int, int, int]] = [(ecodes.EV_KEY, self.cfg.gesture_button, 1)]
        if self.cfg.freeze_cursor:
            if int(round(self.dx_acc)) != 0:
                out.append((ecodes.EV_REL, ecodes.REL_X, int(round(self.dx_acc))))
            if int(round(self.dy_acc)) != 0:
                out.append((ecodes.EV_REL, ecodes.REL_Y, int(round(self.dy_acc))))
        out.append((ecodes.EV_SYN, ecodes.SYN_REPORT, 0))
        self.dx_acc = 0.0
        self.dy_acc = 0.0
        return out

    def filter_event(
        self, ev_type: int, ev_code: int, ev_value: int
    ) -> tuple[list[tuple[int, int, int]], str | None]:
        """Process one evdev event.

        Returns `(uinput_events, timer_action)` where `timer_action` is:
        - `"start"` to schedule the hold timer
        - `"cancel"` to cancel any pending hold timer
        - `None` otherwise
        """
        btn = self.cfg.gesture_button

        if ev_type == ecodes.EV_KEY and ev_code == btn:
            if ev_value == 1:
                if self.mode == _STATE_IDLE:
                    self.mode = _STATE_PENDING
                    self.dx_acc = 0.0
                    self.dy_acc = 0.0
                    self._batch_moved = False
                    if self.cfg.debug_log:
                        print("[MOUSE_GRAB] Button down -> PENDING")
                    return [], "start"
                return [], None

            # Button released (ev_value == 0)
            if self.mode == _STATE_PENDING:
                self.mode = _STATE_IDLE
                if self.cfg.debug_log:
                    print("[MOUSE_GRAB] Quick release -> CLICK")
                out: list[tuple[int, int, int]] = [(ecodes.EV_KEY, btn, 1)]
                if self.cfg.freeze_cursor:
                    if int(round(self.dx_acc)) != 0:
                        out.append((ecodes.EV_REL, ecodes.REL_X, int(round(self.dx_acc))))
                    if int(round(self.dy_acc)) != 0:
                        out.append((ecodes.EV_REL, ecodes.REL_Y, int(round(self.dy_acc))))
                out.extend([
                    (ecodes.EV_SYN, ecodes.SYN_REPORT, 0),
                    (ecodes.EV_KEY, btn, 0),
                    (ecodes.EV_SYN, ecodes.SYN_REPORT, 0),
                ])
                self.dx_acc = 0.0
                self.dy_acc = 0.0
                return out, "cancel"

            if self.mode == _STATE_DRAGGING:
                self.mode = _STATE_IDLE
                if self.cfg.debug_log:
                    print("[MOUSE_GRAB] Drag end -> IDLE")
                return [(ecodes.EV_KEY, btn, 0)], "cancel"

            if self.mode == _STATE_GESTURING:
                self.mode = _STATE_IDLE
                prof = self._get_profile()
                self._send_stroke(f"MOUSE_END:{prof}")
                if self.cfg.debug_log:
                    print(f"[MOUSE_GRAB] Gesture end (profile={prof}) -> IDLE")
                self.dx_acc = 0.0
                self.dy_acc = 0.0
                return [], "cancel"

            return [(ev_type, ev_code, ev_value)], None

        if ev_type == ecodes.EV_REL and ev_code in (ecodes.REL_X, ecodes.REL_Y):
            if self.mode == _STATE_PENDING:
                if ev_code == ecodes.REL_X:
                    self.dx_acc += float(ev_value)
                else:
                    self.dy_acc += float(ev_value)
                dist = math.hypot(self.dx_acc, self.dy_acc)
                if dist >= self.cfg.move_threshold_px:
                    self.mode = _STATE_GESTURING
                    prof = self._get_profile()
                    self._send_stroke(f"MOUSE_START:{prof}:0,0")
                    self._send_stroke(f"MOUSE_PT:{self.dx_acc:.1f},{self.dy_acc:.1f}")
                    if self.cfg.debug_log:
                        print(f"[MOUSE_GRAB] Threshold reached ({dist:.1f}px) -> GESTURING")
                    if self.cfg.freeze_cursor:
                        return [], "cancel"
                    return [(ev_type, ev_code, ev_value)], "cancel"
                if self.cfg.freeze_cursor:
                    return [], None
                return [(ev_type, ev_code, ev_value)], None

            if self.mode == _STATE_GESTURING:
                if ev_code == ecodes.REL_X:
                    self.dx_acc += float(ev_value)
                else:
                    self.dy_acc += float(ev_value)
                self._batch_moved = True
                if self.cfg.freeze_cursor:
                    return [], None
                return [(ev_type, ev_code, ev_value)], None

        if ev_type == ecodes.EV_SYN and ev_code == ecodes.SYN_REPORT:
            if self.mode == _STATE_GESTURING and self._batch_moved:
                self._batch_moved = False
                self._send_stroke(f"MOUSE_PT:{self.dx_acc:.1f},{self.dy_acc:.1f}")
                if self.cfg.freeze_cursor:
                    return [], None
            if self.mode == _STATE_PENDING and self.cfg.freeze_cursor:
                return [], None

        return [(ev_type, ev_code, ev_value)], None


class MousePassthroughSession:
    """Async exclusive grab + UInput pass-through for a single mouse device."""

    def __init__(
        self,
        dev: InputDevice,
        cfg: MouseGrabConfig,
        loop: asyncio.AbstractEventLoop,
        get_profile: Any,
    ) -> None:
        self.dev = dev
        self.cfg = cfg
        self.loop = loop
        self.grabbed = False
        self.ui: UInput | None = None
        self._timer_handle: asyncio.TimerHandle | None = None
        self.state = MousePassthroughState(cfg, get_profile=get_profile)

        self.dev.grab()
        self.grabbed = True
        self.ui = _create_passthrough_uinput(dev, cfg.passthrough_uinput_name)

    def _cancel_timer(self) -> None:
        if self._timer_handle is not None:
            self._timer_handle.cancel()
            self._timer_handle = None

    def _on_timeout(self) -> None:
        self._timer_handle = None
        if self.ui is None:
            return
        for ev_type, ev_code, ev_value in self.state.on_hold_timeout():
            self.ui.write(ev_type, ev_code, ev_value)

    def process_event(self, event: InputEvent) -> None:
        if self.ui is None:
            return
        out_events, timer_action = self.state.filter_event(event.type, event.code, event.value)
        if timer_action == "start":
            self._cancel_timer()
            self._timer_handle = self.loop.call_later(
                self.cfg.hold_delay_ms / 1000.0, self._on_timeout
            )
        elif timer_action == "cancel":
            self._cancel_timer()

        for ev_type, ev_code, ev_value in out_events:
            self.ui.write(ev_type, ev_code, ev_value)

    def close(self) -> None:
        self._cancel_timer()
        if self.ui is not None and self.state.mode == _STATE_DRAGGING:
            try:
                self.ui.write(ecodes.EV_KEY, self.cfg.gesture_button, 0)
                self.ui.write(ecodes.EV_SYN, ecodes.SYN_REPORT, 0)
            except OSError:
                pass
        if self.grabbed:
            try:
                self.dev.ungrab()
            except OSError:
                pass
            self.grabbed = False
        if self.ui is not None:
            try:
                self.ui.close()
            except OSError:
                pass
            self.ui = None


async def run_mouse_grab_watcher(daemon: KamvasDaemon, cfg: MouseGrabConfig) -> None:
    """Continuously discover and grab physical mouse devices."""
    loop = asyncio.get_running_loop()
    active_tasks: dict[str, asyncio.Task[None]] = {}

    async def _watch_mouse(path: str) -> None:
        dev: InputDevice | None = None
        session: MousePassthroughSession | None = None
        try:
            dev = InputDevice(path)
            session = MousePassthroughSession(
                dev,
                cfg,
                loop,
                get_profile=lambda: daemon.state.active_profile or "Desktop",
            )
            print(
                f"[MOUSE_GRAB] Attached {path} -> {dev.name} "
                f"(hold_delay={cfg.hold_delay_ms}ms, threshold={cfg.move_threshold_px}px)"
            )
            async for event in dev.async_read_loop():
                session.process_event(event)
        except OSError as exc:
            print(f"[MOUSE_GRAB] Detached {path}: {exc}")
        finally:
            if session is not None:
                session.close()
            if dev is not None:
                dev.close()
            active_tasks.pop(path, None)

    try:
        while True:
            for path in list_devices():
                if path in active_tasks:
                    continue
                try:
                    dev = InputDevice(path)
                    try:
                        if is_target_mouse_device(dev, cfg):
                            active_tasks[path] = asyncio.create_task(_watch_mouse(path))
                    finally:
                        dev.close()
                except OSError:
                    continue
            await asyncio.sleep(2.0)
    finally:
        for task in list(active_tasks.values()):
            task.cancel()
        if active_tasks:
            await asyncio.gather(*active_tasks.values(), return_exceptions=True)


def install_mouse_grab(
    daemon: KamvasDaemon,
    config_path: str | Path | None = None,
) -> MouseGrabConfig:
    """Load [mouse_grab] config and return it (started by kamvas_daemon)."""
    cfg = load_mouse_grab_config(config_path)
    if cfg.enabled:
        print(
            f"[MOUSE_GRAB] Enabled (btn={cfg.gesture_button}, "
            f"hold_delay={cfg.hold_delay_ms}ms, threshold={cfg.move_threshold_px}px, "
            f"freeze_cursor={cfg.freeze_cursor})"
        )
    return cfg
