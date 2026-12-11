#!/usr/bin/env python3
"""Exclusive tablet grab + UInput pass-through for kamvas_daemon.

When enabled in config.toml under [tablet_grab] (also accepts legacy
[experimental_tablet_grab]), this module:
  1. Exclusively grabs the OpenTabletDriver Virtual Artist Tablet (and Virtual
     Tablet) device(s).
  2. Re-emits all tablet events (movement, pressure, tilt, touch) to a virtual
     UInput tablet device from a dedicated OS thread so normal drawing works
     with minimal latency and never stalls on the asyncio event loop.
  3. Suppresses BTN_TOUCH, BTN_LEFT, ABS_PRESSURE (>0), and optionally the
     gesture button itself on the virtual tablet while any configured gesture
     button is held, preventing unwanted clicks/text-selection when drawing
     Kamvas Stroke gestures.
  4. Optionally configures Sway output mapping via `pointer_scope`:
     - "tablet": maps the passthrough device only to `tablet_output`
     - "both":   maps the passthrough device to "*" (all monitors)
     - "":       leaves Sway's existing input rules untouched
"""
from __future__ import annotations

import asyncio
import json
import os
import selectors
import subprocess
import threading
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from evdev import InputDevice, InputEvent, UInput, ecodes

if TYPE_CHECKING:
    from .kamvas_core import KamvasDaemon

DEFAULT_CONFIG_PATH = Path.home() / ".config/kamvas-daemon/config.toml"
DEFAULT_TABLET_OUTPUT = "HAT Kamvas 13 0xF000000E"
_FALLBACK_CODES: dict[str, int] = {
    "BTN_STYLUS3": 0x14B,
}
_CLICK_CODES = frozenset({ecodes.BTN_TOUCH, ecodes.BTN_LEFT})
_PASSIVE_TELEMETRY_INTERVAL = 1.0 / 60.0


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
class TabletGrabConfig:
    enabled: bool = False
    target_device_keywords: tuple[str, ...] = (
        "opentabletdriver virtual artist tablet",
        "opentabletdriver virtual tablet",
    )
    passthrough_uinput_name: str = "Kamvas-Virtual-Tablet-Passthrough"
    gesture_buttons: frozenset[int] = field(default_factory=lambda: frozenset({ecodes.BTN_STYLUS}))
    suppress_touch: bool = True
    suppress_gesture_button: bool = True
    freeze_cursor: bool = False
    pointer_scope: str = ""  # "", "tablet", or "both"
    tablet_output: str = DEFAULT_TABLET_OUTPUT
    debug_log: bool = False


def _resolve_cfg_path(explicit_path: str | Path | None = None) -> Path:
    if explicit_path is not None:
        return Path(explicit_path).expanduser()
    env_path = os.environ.get("KAMVAS_CONFIG")
    if env_path:
        return Path(env_path).expanduser()
    return DEFAULT_CONFIG_PATH


def load_tablet_grab_config(
    explicit_path: str | Path | None = None,
) -> TabletGrabConfig:
    cfg_path = _resolve_cfg_path(explicit_path)
    if not cfg_path.exists():
        return TabletGrabConfig()
    with cfg_path.open("rb") as fh:
        raw = tomllib.load(fh)
    sec = raw.get("tablet_grab")
    if not isinstance(sec, dict):
        sec = raw.get("experimental_tablet_grab")
    if not isinstance(sec, dict):
        return TabletGrabConfig()

    raw_kw = sec.get(
        "target_device_keywords",
        ["opentabletdriver virtual artist tablet", "opentabletdriver virtual tablet"],
    )
    raw_btns = sec.get("gesture_buttons", ["BTN_STYLUS"])
    scope = str(sec.get("pointer_scope", "")).strip().lower()
    if scope not in ("", "tablet", "both"):
        scope = ""
    return TabletGrabConfig(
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
        pointer_scope=scope,
        tablet_output=str(sec.get("tablet_output", DEFAULT_TABLET_OUTPUT)).strip()
        or DEFAULT_TABLET_OUTPUT,
        debug_log=bool(sec.get("debug_log", False)),
    )


def _apply_sway_pointer_scope(cfg: TabletGrabConfig) -> None:
    """Optionally apply map_to_output in Sway for the passthrough device."""
    if cfg.pointer_scope not in ("tablet", "both"):
        return
    target_output = cfg.tablet_output if cfg.pointer_scope == "tablet" else "*"
    try:
        subprocess.run(
            ["swaymsg", f'input "*:{cfg.passthrough_uinput_name}" map_to_output "{target_output}"'],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=1.5,
            check=False,
        )
        out = subprocess.check_output(
            ["swaymsg", "-t", "get_inputs"],
            stderr=subprocess.DEVNULL,
            timeout=1.5,
        )
        inputs = json.loads(out.decode("utf-8", errors="ignore"))
        for item in inputs:
            if item.get("name") == cfg.passthrough_uinput_name and item.get("identifier"):
                ident = str(item["identifier"])
                subprocess.run(
                    ["swaymsg", f'input "{ident}" map_to_output "{target_output}"'],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=1.5,
                    check=False,
                )
        print(
            f"[TABLET_GRAB] Sway pointer_scope='{cfg.pointer_scope}' -> "
            f"map_to_output '{target_output}'"
        )
    except Exception:
        pass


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
    """State machine deciding which evdev events to forward vs suppress.

    `shared_held_buttons` is shared across all watched devices so holding
    BTN_STYLUS on any node suppresses clicks/pressure on all grabbed nodes.
    """

    def __init__(
        self,
        cfg: TabletGrabConfig,
        shared_held_buttons: set[int] | None = None,
    ) -> None:
        self.cfg = cfg
        self.held_gesture_buttons: set[int] = (
            shared_held_buttons if shared_held_buttons is not None else set()
        )
        self.forwarded_clicks: set[int] = set()

    @property
    def is_suppressing(self) -> bool:
        return bool(self.held_gesture_buttons)

    def _release_active_clicks(self) -> list[tuple[int, int, int]]:
        out: list[tuple[int, int, int]] = []
        if not self.forwarded_clicks:
            return out
        for code in sorted(self.forwarded_clicks):
            out.append((ecodes.EV_KEY, code, 0))
        out.append((ecodes.EV_ABS, ecodes.ABS_PRESSURE, 0))
        out.append((ecodes.EV_SYN, ecodes.SYN_REPORT, 0))
        self.forwarded_clicks.clear()
        return out

    def filter_event(self, ev_type: int, ev_code: int, ev_value: int) -> list[tuple[int, int, int]]:
        """Return a list of (type, code, value) tuples to emit to UInput."""
        if ev_type == ecodes.EV_KEY and ev_code == ecodes.BTN_TOOL_PEN and ev_value == 0:
            self.held_gesture_buttons.clear()
            out = self._release_active_clicks()
            out.append((ev_type, ev_code, ev_value))
            return out

        if ev_type == ecodes.EV_KEY and ev_code in self.cfg.gesture_buttons:
            was_suppressing = self.is_suppressing
            if ev_value != 0:
                self.held_gesture_buttons.add(ev_code)
            else:
                self.held_gesture_buttons.discard(ev_code)

            out: list[tuple[int, int, int]] = []
            if not was_suppressing and self.is_suppressing and self.cfg.suppress_touch:
                out.extend(self._release_active_clicks())

            if not self.cfg.suppress_gesture_button:
                out.append((ev_type, ev_code, ev_value))
            return out

        if ev_type == ecodes.EV_KEY and ev_code in _CLICK_CODES:
            if self.is_suppressing and self.cfg.suppress_touch:
                return self._release_active_clicks()
            if ev_value == 0 and ev_code not in self.forwarded_clicks:
                return []
            if ev_value != 0:
                self.forwarded_clicks.add(ev_code)
            else:
                self.forwarded_clicks.discard(ev_code)
            return [(ev_type, ev_code, ev_value)]

        if (
            self.is_suppressing
            and self.cfg.suppress_touch
            and ev_type == ecodes.EV_ABS
            and ev_code == ecodes.ABS_PRESSURE
        ):
            return [(ecodes.EV_ABS, ecodes.ABS_PRESSURE, 0)]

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

    def __init__(
        self,
        dev: InputDevice,
        cfg: TabletGrabConfig,
        shared_held_buttons: set[int] | None = None,
    ) -> None:
        self.dev = dev
        self.cfg = cfg
        self.grabbed = False
        self.ui: UInput | None = None
        self.state = TabletPassthroughState(cfg, shared_held_buttons=shared_held_buttons)

        self.dev.grab()
        self.grabbed = True
        self.ui = _create_passthrough_uinput(dev, cfg.passthrough_uinput_name)

    def process_event(self, event: InputEvent) -> None:
        if self.ui is None:
            return
        before_sup = self.state.is_suppressing
        filtered = self.state.filter_event(event.type, event.code, event.value)
        if self.cfg.debug_log:
            if before_sup != self.state.is_suppressing:
                state_txt = "ON" if self.state.is_suppressing else "OFF"
                print(f"[TABLET_GRAB] SUPPRESS {state_txt} ({self.dev.name})")
            if event.type == ecodes.EV_KEY and event.code in _CLICK_CODES and not filtered:
                print(
                    f"[TABLET_GRAB] DROPPED click code={event.code} val={event.value} "
                    f"({self.dev.name})"
                )
        for ev_type, ev_code, ev_value in filtered:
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


class TabletPassthroughThread(threading.Thread):
    """Dedicated OS thread forwarding tablet evdev events straight to UInput."""

    def __init__(
        self,
        dev: InputDevice,
        cfg: TabletGrabConfig,
        shared_held_buttons: set[int],
        on_batch: Callable[[list[InputEvent]], None],
        on_done: Callable[[str | None], None],
    ) -> None:
        super().__init__(daemon=True, name=f"tablet-grab-{dev.path}")
        self.dev = dev
        self.cfg = cfg
        self.shared_held_buttons = shared_held_buttons
        self.on_batch = on_batch
        self.on_done = on_done
        self._stop_r, self._stop_w = os.pipe()
        self._stopped = False

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        try:
            os.write(self._stop_w, b"x")
        except OSError:
            pass

    def run(self) -> None:
        session: TabletPassthroughSession | None = None
        sel = selectors.DefaultSelector()
        err_msg: str | None = None
        pending_events: list[InputEvent] = []
        has_key_or_rel = False
        last_passive_dispatch = 0.0

        try:
            session = TabletPassthroughSession(
                self.dev,
                self.cfg,
                shared_held_buttons=self.shared_held_buttons,
            )
            _apply_sway_pointer_scope(self.cfg)

            os.set_blocking(self.dev.fd, False)
            sel.register(self.dev.fd, selectors.EVENT_READ, data="dev")
            sel.register(self._stop_r, selectors.EVENT_READ, data="stop")

            while not self._stopped:
                for key, _ in sel.select():
                    if key.data == "stop":
                        return
                    try:
                        events = self.dev.read()
                    except BlockingIOError:
                        continue
                    for event in events:
                        session.process_event(event)
                        pending_events.append(event)
                        if event.type in (ecodes.EV_KEY, ecodes.EV_REL):
                            has_key_or_rel = True
                        elif event.type == ecodes.EV_SYN and event.code == ecodes.SYN_REPORT:
                            batch = pending_events
                            pending_events = []
                            should_dispatch = has_key_or_rel or bool(self.shared_held_buttons)
                            has_key_or_rel = False
                            if not should_dispatch:
                                now = time.monotonic()
                                if (now - last_passive_dispatch) >= _PASSIVE_TELEMETRY_INTERVAL:
                                    should_dispatch = True
                                    last_passive_dispatch = now
                            if should_dispatch:
                                self.on_batch(batch)
        except OSError as exc:
            err_msg = str(exc)
        finally:
            try:
                sel.close()
            except Exception:
                pass
            if session is not None:
                session.close()
            for fd in (self._stop_r, self._stop_w):
                try:
                    os.close(fd)
                except OSError:
                    pass
            try:
                self.dev.close()
            except OSError:
                pass
            self.on_done(err_msg)


def install_tablet_grab(
    daemon: KamvasDaemon,
    config_path: str | Path | None = None,
) -> bool:
    """Attach tablet grab+passthrough to `daemon` if enabled in config.toml.

    Returns True if enabled and installed, False if disabled.
    """
    grab_cfg = load_tablet_grab_config(config_path)
    if not grab_cfg.enabled:
        return False

    orig_discover = daemon._discover_matching_paths
    orig_watch = daemon._watch_path
    orig_apply_raw = daemon._apply_raw_event
    passthrough_lower = grab_cfg.passthrough_uinput_name.lower()
    shared_held_buttons: set[int] = set()

    def _sync_shared_from_raw(event: InputEvent) -> None:
        if event.type == ecodes.EV_KEY and event.code in grab_cfg.gesture_buttons:
            if event.value != 0:
                shared_held_buttons.add(event.code)
            else:
                shared_held_buttons.discard(event.code)
        elif event.type == ecodes.EV_KEY and event.code == ecodes.BTN_TOOL_PEN and event.value == 0:
            shared_held_buttons.clear()
        orig_apply_raw(event)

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
        try:
            dev = InputDevice(path)
            dev_name = dev.name or path
            dev_lower = dev_name.lower()
            should_grab = any(kw in dev_lower for kw in grab_cfg.target_device_keywords)
        except OSError as exc:
            if daemon.verbose or grab_cfg.debug_log:
                print(f"[DETACH] {path}: {exc}")
            daemon._active_tasks.pop(path, None)
            return

        if not should_grab:
            dev.close()
            await orig_watch(path)
            return

        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[list[InputEvent] | None] = asyncio.Queue()

        def _on_batch(batch: list[InputEvent]) -> None:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, batch)
            except RuntimeError:
                pass

        def _on_done(err_msg: str | None) -> None:
            if err_msg and (daemon.verbose or grab_cfg.debug_log):
                print(f"[DETACH] {path}: {err_msg}")
            try:
                loop.call_soon_threadsafe(queue.put_nowait, None)
            except RuntimeError:
                pass

        worker = TabletPassthroughThread(
            dev,
            grab_cfg,
            shared_held_buttons=shared_held_buttons,
            on_batch=_on_batch,
            on_done=_on_done,
        )
        if daemon.verbose or grab_cfg.debug_log:
            print(
                f"[ATTACH+GRAB] {path} -> {dev_name} "
                f"(passthrough='{grab_cfg.passthrough_uinput_name}', dedicated-thread)"
            )
        worker.start()
        try:
            while True:
                batch = await queue.get()
                if batch is None:
                    break
                for event in batch:
                    orig_apply_raw(event)
                await daemon._dispatch_batch(batch, path, dev_name, is_sync=True)
        finally:
            worker.stop()
            await asyncio.to_thread(worker.join)
            daemon._active_tasks.pop(path, None)

    daemon._apply_raw_event = _sync_shared_from_raw  # type: ignore[method-assign]
    daemon._discover_matching_paths = _filtered_discover  # type: ignore[method-assign]
    daemon._watch_path = _grabbing_watch  # type: ignore[method-assign]
    if daemon.verbose or grab_cfg.debug_log:
        print(
            f"[TABLET_GRAB] Enabled for {grab_cfg.target_device_keywords} "
            f"-> '{grab_cfg.passthrough_uinput_name}' "
            f"(gesture_buttons={[hex(c) for c in sorted(grab_cfg.gesture_buttons)]}, "
            f"pointer_scope='{grab_cfg.pointer_scope or 'sway-default'}')"
        )
    return True
