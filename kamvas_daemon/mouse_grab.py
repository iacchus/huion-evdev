#!/usr/bin/env python3
"""Exclusive mouse grab + UInput pass-through with Easystroke-style hold delay.

Supports multiple configured mouse buttons (e.g. ["BTN_LEFT", "BTN_RIGHT"]).
When enabled in config.toml under [mouse_grab], each configured button uses a
three-outcome state machine:

  1. Quick tap (released before `hold_delay_ms` and `move_threshold_px`):
     -> Emits a normal click (press + release) on the virtual mouse.
  2. Held still until `hold_delay_ms` expires (movement < `move_threshold_px`):
     -> Enters DRAGGING mode, emits button press, and allows normal
        drag-and-drop / scrollbar dragging until button release.
  3. Moved >= `move_threshold_px` before `hold_delay_ms` expires:
     -> Enters GESTURING mode, suppresses the mouse button so nothing is
        clicked/selected on screen, and streams relative movement
        (MOUSE_START:<prof>@<BTN> / MOUSE_PT / MOUSE_END:<prof>@<BTN>)
        to kamvas_stroke.

Each grabbed mouse runs in its own dedicated non-blocking selector thread so
free mouse movement never stalls on asyncio device scans or Waybar updates.
"""
from __future__ import annotations

import asyncio
import math
import os
import selectors
import socket
import threading
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from evdev import InputDevice, InputEvent, UInput, ecodes, list_devices

if TYPE_CHECKING:
    from .kamvas_core import KamvasDaemon

DEFAULT_CONFIG_PATH = Path.home() / ".config/kamvas-daemon/config.toml"
STROKE_SOCK = "/tmp/kamvas_stroke.sock"

_STATE_IDLE = "IDLE"
_STATE_PENDING = "PENDING"
_STATE_DRAGGING = "DRAGGING"
_STATE_GESTURING = "GESTURING"

_BTN_NAME_FALLBACK: dict[int, str] = {
    ecodes.BTN_LEFT: "BTN_LEFT",
    ecodes.BTN_RIGHT: "BTN_RIGHT",
    ecodes.BTN_MIDDLE: "BTN_MIDDLE",
    ecodes.BTN_SIDE: "BTN_SIDE",
    ecodes.BTN_EXTRA: "BTN_EXTRA",
}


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


def button_code_to_name(code: int) -> str:
    if code in _BTN_NAME_FALLBACK:
        return _BTN_NAME_FALLBACK[code]
    raw = ecodes.BTN.get(code)
    if isinstance(raw, list) and raw:
        return str(raw[0])
    if isinstance(raw, str):
        return raw
    return f"BTN_{code}"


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
    gesture_buttons: frozenset[int] = field(
        default_factory=lambda: frozenset({ecodes.BTN_LEFT, ecodes.BTN_RIGHT})
    )
    hold_delay_ms: int = 220
    move_threshold_px: float = 14.0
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
    raw_btns = sec.get("gesture_buttons")
    if isinstance(raw_btns, list) and raw_btns:
        btns = frozenset(_resolve_code(b) for b in raw_btns if str(b).strip())
    else:
        btn_val = sec.get("gesture_button", "BTN_LEFT")
        btns = frozenset({_resolve_code(btn_val)})

    return MouseGrabConfig(
        enabled=bool(sec.get("enabled", False)),
        target_device_keywords=tuple(str(k).strip().lower() for k in raw_kw if str(k).strip()),
        exclude_device_keywords=tuple(str(k).strip().lower() for k in raw_ex if str(k).strip()),
        passthrough_uinput_name=str(
            sec.get("passthrough_uinput_name", "Kamvas-Virtual-Mouse-Passthrough")
        ).strip()
        or "Kamvas-Virtual-Mouse-Passthrough",
        gesture_buttons=btns or frozenset({ecodes.BTN_LEFT}),
        hold_delay_ms=max(40, int(sec.get("hold_delay_ms", 220))),
        move_threshold_px=max(2.0, float(sec.get("move_threshold_px", 14.0))),
        freeze_cursor=bool(sec.get("freeze_cursor", True)),
        cancel_timeout_on_move=bool(sec.get("cancel_timeout_on_move", True)),
        debug_log=bool(sec.get("debug_log", False)),
    )


def is_target_mouse_device(dev: InputDevice, cfg: MouseGrabConfig) -> bool:
    name_lower = (dev.name or "").lower()
    if not name_lower:
        return False
    if name_lower == cfg.passthrough_uinput_name.lower():
        return False
    if "touchpad" in name_lower or "trackpad" in name_lower:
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
    has_any_btn = bool(cfg.gesture_buttons & key_codes)
    is_tablet_or_touchpad = (
        ecodes.BTN_TOOL_PEN in key_codes or ecodes.ABS_MT_POSITION_X in abs_codes
    )
    return has_xy_rel and has_any_btn and not is_tablet_or_touchpad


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
    """Pure state machine for multi-button mouse hold-delay vs gesture recognition."""

    def __init__(
        self,
        cfg: MouseGrabConfig,
        *,
        get_profile: Any = None,
        send_stroke: Any = None,
    ) -> None:
        self.cfg = cfg
        self._get_profile = get_profile or (lambda: "Desktop")
        self._sender: _StrokeSender | None = None
        if send_stroke is None:
            self._sender = _StrokeSender()
            self._send_stroke = self._sender.send
        else:
            self._send_stroke = send_stroke
        self.mode = _STATE_IDLE
        self.active_button: int | None = None
        self.active_button_name: str = ""
        self.dx_acc = 0.0
        self.dy_acc = 0.0
        self._batch_moved = False
        self._timeout_cancelled = False

    def close(self) -> None:
        if self._sender is not None:
            self._sender.close()

    def on_hold_timeout(self) -> list[tuple[int, int, int]]:
        """Called when `hold_delay_ms` expires while still in PENDING."""
        if self.mode != _STATE_PENDING or self.active_button is None:
            return []
        self.mode = _STATE_DRAGGING
        btn = self.active_button
        if self.cfg.debug_log:
            print(f"[MOUSE_GRAB] Hold delay reached ({self.active_button_name}) -> DRAGGING")
        out: list[tuple[int, int, int]] = [(ecodes.EV_KEY, btn, 1)]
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
        if ev_type == ecodes.EV_KEY and ev_code in self.cfg.gesture_buttons:
            if ev_value == 1:
                if self.mode == _STATE_IDLE:
                    self.mode = _STATE_PENDING
                    self.active_button = ev_code
                    self.active_button_name = button_code_to_name(ev_code)
                    self.dx_acc = 0.0
                    self.dy_acc = 0.0
                    self._batch_moved = False
                    self._timeout_cancelled = False
                    if self.cfg.debug_log:
                        print(f"[MOUSE_GRAB] Button down ({self.active_button_name}) -> PENDING")
                    return [], "start"
                if self.active_button == ev_code:
                    return [], None
                return [(ev_type, ev_code, ev_value)], None

            # Button released (ev_value == 0)
            if ev_code != self.active_button:
                return [(ev_type, ev_code, ev_value)], None

            btn = self.active_button
            btn_name = self.active_button_name

            if self.mode == _STATE_PENDING:
                self.mode = _STATE_IDLE
                self.active_button = None
                self.active_button_name = ""
                if self.cfg.debug_log:
                    print(f"[MOUSE_GRAB] Quick release ({btn_name}) -> CLICK")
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
                self.active_button = None
                self.active_button_name = ""
                if self.cfg.debug_log:
                    print(f"[MOUSE_GRAB] Drag end ({btn_name}) -> IDLE")
                return [(ecodes.EV_KEY, btn, 0)], "cancel"

            if self.mode == _STATE_GESTURING:
                self.mode = _STATE_IDLE
                self.active_button = None
                self.active_button_name = ""
                prof = self._get_profile()
                self._send_stroke(f"MOUSE_END:{prof}@{btn_name}")
                if self.cfg.debug_log:
                    print(f"[MOUSE_GRAB] Gesture end (profile={prof}, btn={btn_name}) -> IDLE")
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
                    btn_name = self.active_button_name
                    self._send_stroke(f"MOUSE_START:{prof}@{btn_name}:0,0")
                    self._send_stroke(f"MOUSE_PT:{self.dx_acc:.1f},{self.dy_acc:.1f}")
                    if self.cfg.debug_log:
                        print(f"[MOUSE_GRAB] Threshold reached ({dist:.1f}px, {btn_name}) -> GESTURING")
                    if self.cfg.freeze_cursor:
                        return [], "cancel"
                    return [(ev_type, ev_code, ev_value)], "cancel"
                timer_act: str | None = None
                if (
                    self.cfg.cancel_timeout_on_move
                    and not self._timeout_cancelled
                    and dist >= min(2.0, self.cfg.move_threshold_px * 0.5)
                ):
                    self._timeout_cancelled = True
                    timer_act = "cancel"
                    if self.cfg.debug_log:
                        print(f"[MOUSE_GRAB] Movement started ({dist:.1f}px) -> cancel hold timeout")
                if self.cfg.freeze_cursor:
                    return [], timer_act
                return [(ev_type, ev_code, ev_value)], timer_act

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


class MousePassthroughThread:
    """Dedicated non-blocking selector thread for a single grabbed mouse."""

    def __init__(
        self,
        path: str,
        cfg: MouseGrabConfig,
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
            name=f"kamvas-mouse-{Path(path).name}",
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
        state = MousePassthroughState(self.cfg, get_profile=self.get_profile)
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
            btn_names = [button_code_to_name(c) for c in sorted(self.cfg.gesture_buttons)]
            if self.cfg.debug_log:
                print(
                    f"[MOUSE_GRAB] Attached {self.path} -> {dev.name} "
                    f"(buttons={btn_names}, hold_delay={self.cfg.hold_delay_ms}ms, "
                    f"threshold={self.cfg.move_threshold_px}px)"
                )

            import time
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
                        if state.mode == _STATE_IDLE and not (
                            event.type == ecodes.EV_KEY and event.code in self.cfg.gesture_buttons
                        ):
                            ui.write(event.type, event.code, event.value)
                            continue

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
                print(f"[MOUSE_GRAB] Detached {self.path}: {exc}")
        finally:
            sel.close()
            state.close()
            if ui is not None and state.mode == _STATE_DRAGGING and state.active_button is not None:
                try:
                    ui.write(ecodes.EV_KEY, state.active_button, 0)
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


def _scan_mouse_paths(cfg: MouseGrabConfig, active_paths: set[str]) -> list[str]:
    found: list[str] = []
    for path in list_devices():
        if path in active_paths:
            continue
        try:
            dev = InputDevice(path)
            try:
                if is_target_mouse_device(dev, cfg):
                    found.append(path)
            finally:
                dev.close()
        except OSError:
            continue
    return found


async def run_mouse_grab_watcher(daemon: KamvasDaemon, cfg: MouseGrabConfig) -> None:
    """Continuously discover and grab physical mouse devices in dedicated threads."""
    workers: dict[str, MousePassthroughThread] = {}
    lock = threading.Lock()

    def _on_exit(path: str) -> None:
        with lock:
            workers.pop(path, None)

    try:
        while True:
            with lock:
                active_paths = set(workers.keys())
            new_paths = await asyncio.to_thread(_scan_mouse_paths, cfg, active_paths)
            for path in new_paths:
                worker = MousePassthroughThread(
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


def install_mouse_grab(
    daemon: KamvasDaemon,
    config_path: str | Path | None = None,
) -> MouseGrabConfig:
    """Load [mouse_grab] config and return it (started by kamvas_daemon)."""
    cfg = load_mouse_grab_config(config_path)
    if cfg.enabled and (daemon.verbose or cfg.debug_log):
        btn_names = [button_code_to_name(c) for c in sorted(cfg.gesture_buttons)]
        print(
            f"[MOUSE_GRAB] Enabled (buttons={btn_names}, "
            f"hold_delay={cfg.hold_delay_ms}ms, threshold={cfg.move_threshold_px}px, "
            f"freeze_cursor={cfg.freeze_cursor})"
        )
    return cfg
