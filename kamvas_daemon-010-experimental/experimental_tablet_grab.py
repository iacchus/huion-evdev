#!/usr/bin/env python3
"""Experimental exclusive tablet grab + UInput pass-through for kamvas_daemon.

When enabled in config.toml under [experimental_tablet_grab], this module:
  1. Exclusively grabs the OpenTabletDriver Virtual Artist Tablet device.
  2. Re-emits all tablet events (movement, pressure, tilt, touch) to a virtual
     UInput tablet device so normal drawing works as usual.
  3. Suppresses BTN_TOUCH (and optionally the gesture button itself) on the
     virtual tablet while any configured gesture button is held, preventing
     unwanted clicks/drags when drawing Kamvas Stroke gestures.

To disable: set `enabled = false` under [experimental_tablet_grab] in config.toml.
To remove completely: delete this file and remove the 2-line hook in kamvas_daemon.py.
"""
from __future__ import annotations

import asyncio
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from evdev import InputDevice, InputEvent, UInput, ecodes

if TYPE_CHECKING:
    from kamvas_core import KamvasDaemon

DEFAULT_CONFIG_PATH = Path.home() / ".config/kamvas-daemon/config.toml"
_FALLBACK_CODES: dict[str, int] = {
    "BTN_STYLUS3": 0x14B,
}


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
    if name in _FALLBACK_CODES:
        return _FALLBACK_CODES[name]
    raise ValueError(f"Unknown evdev code name: {value!r}")


@dataclass
class ExperimentalTabletGrabConfig:
    enabled: bool = False
    target_device_keywords: tuple[str, ...] = (
        "opentabletdriver virtual artist tablet",
        "opentabletdriver virtual tablet",
    )
    passthrough_uinput_name: str = "Kamvas-Virtual-Tablet-Passthrough"
    gesture_buttons: frozenset[int] = field(default_factory=lambda: frozenset({ecodes.BTN_STYLUS2}))
    suppress_touch: bool = True
    suppress_gesture_button: bool = True
    freeze_cursor: bool = False


def _resolve_cfg_path(explicit_path: str | Path | None = None) -> Path:
    if explicit_path is not None:
        return Path(explicit_path).expanduser()
    env_path = os.environ.get("KAMVAS_CONFIG")
    if env_path:
        return Path(env_path).expanduser()
    return DEFAULT_CONFIG_PATH


def load_experimental_grab_config(
    explicit_path: str | Path | None = None,
) -> ExperimentalTabletGrabConfig:
    cfg_path = _resolve_cfg_path(explicit_path)
    if not cfg_path.exists():
        return ExperimentalTabletGrabConfig()
    with cfg_path.open("rb") as fh:
        raw = tomllib.load(fh)
    sec = raw.get("experimental_tablet_grab")
    if not isinstance(sec, dict):
        return ExperimentalTabletGrabConfig()

    raw_kw = sec.get(
        "target_device_keywords",
        ["opentabletdriver virtual artist tablet", "opentabletdriver virtual tablet"],
    )
    raw_btns = sec.get("gesture_buttons", ["BTN_STYLUS2"])
    return ExperimentalTabletGrabConfig(
        enabled=bool(sec.get("enabled", False)),
        target_device_keywords=tuple(str(k).strip().lower() for k in raw_kw if str(k).strip()),
        passthrough_uinput_name=str(
            sec.get("passthrough_uinput_name", "Kamvas-Virtual-Tablet-Passthrough")
        ).strip()
        or "Kamvas-Virtual-Tablet-Passthrough",
        gesture_buttons=frozenset(_resolve_code(b) for b in raw_btns),
        suppress_touch=bool(sec.get("suppress_touch", True)),
        suppress_gesture_button=bool(sec.get("suppress_gesture_button", True)),
        freeze_cursor=bool(sec.get("freeze_cursor", False)),
    )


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


class TabletPassthroughState:
    """Pure state machine deciding which evdev events to forward vs suppress."""

    def __init__(self, cfg: ExperimentalTabletGrabConfig) -> None:
        self.cfg = cfg
        self.held_gesture_buttons: set[int] = set()
        self.physical_touch_down: bool = False
        self.forwarded_touch_down: bool = False

    @property
    def is_suppressing(self) -> bool:
        return bool(self.held_gesture_buttons)

    def filter_event(self, ev_type: int, ev_code: int, ev_value: int) -> list[tuple[int, int, int]]:
        """Return a list of (type, code, value) tuples to emit to UInput."""
        if ev_type == ecodes.EV_KEY and ev_code in self.cfg.gesture_buttons:
            was_suppressing = self.is_suppressing
            if ev_value != 0:
                self.held_gesture_buttons.add(ev_code)
            else:
                self.held_gesture_buttons.discard(ev_code)

            out: list[tuple[int, int, int]] = []
            # If the nib was already touching when the gesture button was pressed,
            # release BTN_TOUCH cleanly on the virtual tablet so apps don't stick.
            if not was_suppressing and self.is_suppressing and self.cfg.suppress_touch:
                if self.forwarded_touch_down:
                    out.append((ecodes.EV_KEY, ecodes.BTN_TOUCH, 0))
                    out.append((ecodes.EV_SYN, ecodes.SYN_REPORT, 0))
                    self.forwarded_touch_down = False

            if not self.cfg.suppress_gesture_button:
                out.append((ev_type, ev_code, ev_value))
            return out

        if ev_type == ecodes.EV_KEY and ev_code == ecodes.BTN_TOUCH:
            self.physical_touch_down = ev_value != 0
            if self.is_suppressing and self.cfg.suppress_touch:
                return []
            # Ignore a stray release if we never forwarded the corresponding press.
            if ev_value == 0 and not self.forwarded_touch_down:
                return []
            self.forwarded_touch_down = ev_value != 0
            return [(ev_type, ev_code, ev_value)]

        if (
            self.is_suppressing
            and self.cfg.freeze_cursor
            and ev_type == ecodes.EV_ABS
            and ev_code in (ecodes.ABS_X, ecodes.ABS_Y)
        ):
            return []

        return [(ev_type, ev_code, ev_value)]


class TabletPassthroughSession:
    """Manages exclusive grab + UInput pass-through for a single InputDevice."""

    def __init__(self, dev: InputDevice, cfg: ExperimentalTabletGrabConfig) -> None:
        self.dev = dev
        self.cfg = cfg
        self.grabbed = False
        self.ui: UInput | None = None
        self.state = TabletPassthroughState(cfg)

        self.dev.grab()
        self.grabbed = True
        self.ui = _create_passthrough_uinput(dev, cfg.passthrough_uinput_name)

    def process_event(self, event: InputEvent) -> None:
        if self.ui is None:
            return
        for ev_type, ev_code, ev_value in self.state.filter_event(
            event.type, event.code, event.value
        ):
            self.ui.write(ev_type, ev_code, ev_value)

    def close(self) -> None:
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


def install_experimental_tablet_grab(
    daemon: KamvasDaemon,
    config_path: str | Path | None = None,
) -> bool:
    """Attach experimental grab+passthrough to `daemon` if enabled in config.toml.

    Returns True if enabled and installed, False if disabled.
    """
    exp_cfg = load_experimental_grab_config(config_path)
    if not exp_cfg.enabled:
        return False

    orig_discover = daemon._discover_matching_paths
    orig_watch = daemon._watch_path
    passthrough_lower = exp_cfg.passthrough_uinput_name.lower()

    def _filtered_discover() -> list[str]:
        paths = orig_discover()
        kept: list[str] = []
        for path in paths:
            try:
                dev = InputDevice(path)
                name = (dev.name or "").lower()
                dev.close()
                if name == passthrough_lower:
                    continue
            except OSError:
                pass
            kept.append(path)
        return kept

    async def _grabbing_watch(path: str) -> None:
        dev: InputDevice | None = None
        session: TabletPassthroughSession | None = None
        try:
            dev = InputDevice(path)
            dev_name = dev.name or path
            dev_lower = dev_name.lower()
            should_grab = any(kw in dev_lower for kw in exp_cfg.target_device_keywords)
        except OSError as exc:
            print(f"[DETACH] {path}: {exc}")
            daemon._active_tasks.pop(path, None)
            return

        if not should_grab:
            dev.close()
            await orig_watch(path)
            return

        pending_events: list[InputEvent] = []
        try:
            session = TabletPassthroughSession(dev, exp_cfg)
            print(
                f"[ATTACH+GRAB] {path} -> {dev_name} "
                f"(passthrough='{exp_cfg.passthrough_uinput_name}')"
            )
            async for event in dev.async_read_loop():
                session.process_event(event)
                daemon._apply_raw_event(event)
                pending_events.append(event)
                if event.type == ecodes.EV_SYN and event.code == ecodes.SYN_REPORT:
                    batch = pending_events
                    pending_events = []
                    await daemon._dispatch_batch(batch, path, dev_name, is_sync=True)
        except OSError as exc:
            print(f"[DETACH] {path}: {exc}")
        finally:
            if session is not None:
                session.close()
            if dev is not None:
                dev.close()
            daemon._active_tasks.pop(path, None)

    daemon._discover_matching_paths = _filtered_discover  # type: ignore[method-assign]
    daemon._watch_path = _grabbing_watch  # type: ignore[method-assign]
    print(
        f"[EXPERIMENTAL] Tablet grab enabled for {exp_cfg.target_device_keywords} "
        f"-> '{exp_cfg.passthrough_uinput_name}'"
    )
    return True
