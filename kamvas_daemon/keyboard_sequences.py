#!/usr/bin/env python3
"""Read-only keyboard multi-tap sequence detector for kamvas_daemon.

Watches physical keyboards (or `keyd virtual keyboard` when active) via evdev
WITHOUT exclusive grabbing so normal typing has zero added latency.

Supports sequences of consecutive key taps (press + release within `tap_max_ms`
and separated by at most `sequence_timeout_ms`), e.g.:
  - ["KEY_LEFTSHIFT", "KEY_LEFTSHIFT"]
  - ["SHIFT", "SHIFT"]  (matches either Left or Right Shift)
  - ["KEY_LEFTCTRL", "KEY_LEFTCTRL", "KEY_LEFTCTRL"]

Any chord (holding another key simultaneously) or unrelated key press resets
the active sequence to avoid accidental triggers during normal typing.
"""
from __future__ import annotations

import asyncio
import os
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from evdev import InputDevice, ecodes, list_devices

from .kamvas_config import parse_binding_value, resolve_evdev_code
from .kamvas_core import KeyCombo

if TYPE_CHECKING:
    from .kamvas_core import KamvasDaemon

DEFAULT_CONFIG_PATH = Path.home() / ".config/kamvas-daemon/config.toml"

_ALIAS_GROUPS: dict[str, tuple[int, ...]] = {
    "SHIFT": (ecodes.KEY_LEFTSHIFT, ecodes.KEY_RIGHTSHIFT),
    "CTRL": (ecodes.KEY_LEFTCTRL, ecodes.KEY_RIGHTCTRL),
    "CONTROL": (ecodes.KEY_LEFTCTRL, ecodes.KEY_RIGHTCTRL),
    "ALT": (ecodes.KEY_LEFTALT, ecodes.KEY_RIGHTALT),
    "SUPER": (ecodes.KEY_LEFTMETA, ecodes.KEY_RIGHTMETA),
    "META": (ecodes.KEY_LEFTMETA, ecodes.KEY_RIGHTMETA),
}

_DEFAULT_EXCLUDE_KEYWORDS: tuple[str, ...] = (
    "kamvas",
    "huion",
    "opentabletdriver",
    "touchpad",
    "trackpad",
    "mouse",
    "consumer",
    "power button",
    "sleep button",
    "video bus",
)


def parse_sequence_token(token: str | int) -> frozenset[int]:
    if isinstance(token, int):
        return frozenset({token})
    norm = token.strip().upper()
    if norm in _ALIAS_GROUPS:
        return frozenset(_ALIAS_GROUPS[norm])
    return frozenset({resolve_evdev_code(norm)})


def parse_sequence_spec(raw: Any) -> tuple[frozenset[int], ...]:
    if isinstance(raw, str):
        tokens = [p.strip() for p in raw.split(",") if p.strip()]
    elif isinstance(raw, (list, tuple)):
        tokens = [str(p).strip() for p in raw if str(p).strip()]
    else:
        return ()
    return tuple(parse_sequence_token(t) for t in tokens)


@dataclass
class KeyboardSequenceRule:
    sequence_raw: list[str]
    steps: tuple[frozenset[int], ...]
    action: KeyCombo | list[str] | str | None
    profile: str = ""
    enabled: bool = True


@dataclass
class KeyboardSequencesConfig:
    enabled: bool = False
    target_device_keywords: tuple[str, ...] = ()
    exclude_device_keywords: tuple[str, ...] = _DEFAULT_EXCLUDE_KEYWORDS
    tap_max_ms: int = 260
    sequence_timeout_ms: int = 380
    debug_log: bool = False
    rules: list[KeyboardSequenceRule] = field(default_factory=list)


def _resolve_cfg_path(explicit_path: str | Path | None = None) -> Path:
    if explicit_path is not None:
        return Path(explicit_path).expanduser()
    env_path = os.environ.get("KAMVAS_CONFIG")
    if env_path:
        return Path(env_path).expanduser()
    return DEFAULT_CONFIG_PATH


def load_keyboard_sequences_config(
    explicit_path: str | Path | None = None,
) -> KeyboardSequencesConfig:
    cfg_path = _resolve_cfg_path(explicit_path)
    if not cfg_path.exists():
        return KeyboardSequencesConfig()
    with cfg_path.open("rb") as fh:
        raw = tomllib.load(fh)
    sec = raw.get("keyboard_sequences")
    if not isinstance(sec, dict):
        return KeyboardSequencesConfig()

    raw_kw = sec.get("target_device_keywords", [])
    raw_ex = sec.get("exclude_device_keywords", list(_DEFAULT_EXCLUDE_KEYWORDS))

    rules: list[KeyboardSequenceRule] = []
    for idx, item in enumerate(sec.get("rules", [])):
        if not isinstance(item, dict):
            continue
        seq_raw = item.get("sequence", [])
        if isinstance(seq_raw, str):
            seq_list = [p.strip() for p in seq_raw.split(",") if p.strip()]
        elif isinstance(seq_raw, list):
            seq_list = [str(p).strip() for p in seq_raw if str(p).strip()]
        else:
            continue
        if not seq_list:
            continue
        try:
            steps = parse_sequence_spec(seq_list)
            action = parse_binding_value(item.get("action"), label=f"kbd_seq_{idx}")
        except ValueError:
            continue
        if not steps or action is None:
            continue
        rules.append(
            KeyboardSequenceRule(
                sequence_raw=seq_list,
                steps=steps,
                action=action,
                profile=str(item.get("profile", "")).strip(),
                enabled=bool(item.get("enabled", True)),
            )
        )

    return KeyboardSequencesConfig(
        enabled=bool(sec.get("enabled", False)),
        target_device_keywords=tuple(str(k).strip().lower() for k in raw_kw if str(k).strip()),
        exclude_device_keywords=tuple(str(k).strip().lower() for k in raw_ex if str(k).strip()),
        tap_max_ms=max(60, int(sec.get("tap_max_ms", 260))),
        sequence_timeout_ms=max(100, int(sec.get("sequence_timeout_ms", 380))),
        debug_log=bool(sec.get("debug_log", False)),
        rules=rules,
    )


def is_target_keyboard_device(dev: InputDevice, cfg: KeyboardSequencesConfig) -> bool:
    name_lower = (dev.name or "").lower()
    if not name_lower:
        return False
    if name_lower.startswith("kamvas-virtual-"):
        return False

    caps = dev.capabilities(absinfo=False)
    key_codes = set(caps.get(ecodes.EV_KEY, []))
    if not key_codes:
        return False

    if cfg.target_device_keywords:
        return any(kw in name_lower for kw in cfg.target_device_keywords)

    # Always accept keyd's virtual keyboard when auto-detecting
    if "keyd virtual keyboard" in name_lower:
        return ecodes.KEY_SPACE in key_codes

    if any(ex in name_lower for ex in cfg.exclude_device_keywords):
        return False

    # Require standard typing keys so mice/tablets/buttons aren't matched
    is_keyboard = (
        ecodes.KEY_SPACE in key_codes
        and ecodes.KEY_ENTER in key_codes
        and ecodes.KEY_A in key_codes
    )
    is_pen = ecodes.BTN_TOOL_PEN in key_codes or ecodes.BTN_TOUCH in key_codes
    return is_keyboard and not is_pen


class KeyboardSequenceDetector:
    """State machine that detects multi-tap key sequences without blocking normal typing."""

    def __init__(self, cfg: KeyboardSequencesConfig, *, clock: Any = None) -> None:
        self.cfg = cfg
        self._clock = clock or time.monotonic
        self._held_keys: set[int] = set()
        self._down_ts: dict[int, float] = {}
        self._dirty_combo = False
        self._current_seq: list[int] = []
        self._last_tap_ts = 0.0
        self._pending_action: KeyCombo | list[str] | str | None = None
        self._pending_deadline: float | None = None

    def _active_rules(self, profile: str) -> list[KeyboardSequenceRule]:
        return [
            r
            for r in self.cfg.rules
            if r.enabled and r.steps and r.action is not None and (not r.profile or r.profile == profile)
        ]

    @staticmethod
    def _matches_prefix(seq: list[int], steps: tuple[frozenset[int], ...]) -> bool:
        if len(seq) > len(steps):
            return False
        return all(code in step for code, step in zip(seq, steps))

    def _evaluate_sequence(
        self, seq: list[int], profile: str, now: float
    ) -> tuple[list[KeyCombo | list[str] | str], float | None]:
        rules = self._active_rules(profile)
        exact_profile: KeyboardSequenceRule | None = None
        exact_global: KeyboardSequenceRule | None = None
        has_longer_prefix = False

        for r in rules:
            if not self._matches_prefix(seq, r.steps):
                continue
            if len(seq) == len(r.steps):
                if r.profile == profile and exact_profile is None:
                    exact_profile = r
                elif not r.profile and exact_global is None:
                    exact_global = r
            else:
                has_longer_prefix = True

        matched = exact_profile or exact_global
        if matched is not None and matched.action is not None:
            if not has_longer_prefix:
                self._current_seq.clear()
                self._pending_action = None
                self._pending_deadline = None
                return [matched.action], None
            # Wait up to sequence_timeout_ms to see if a longer sequence (e.g. 3x vs 2x) follows
            deadline = now + (self.cfg.sequence_timeout_ms / 1000.0)
            self._pending_action = matched.action
            self._pending_deadline = deadline
            return [], deadline

        if has_longer_prefix:
            deadline = now + (self.cfg.sequence_timeout_ms / 1000.0)
            self._pending_action = None
            self._pending_deadline = deadline
            return [], deadline

        return [], None

    def on_timeout(self, now: float | None = None) -> list[KeyCombo | list[str] | str]:
        cur_now = self._clock() if now is None else now
        if self._pending_deadline is None or cur_now < self._pending_deadline:
            return []
        action = self._pending_action
        self._current_seq.clear()
        self._pending_action = None
        self._pending_deadline = None
        if action is not None:
            if self.cfg.debug_log:
                print(f"[KBD_SEQ] Disambiguation timeout -> firing action {action!r}")
            return [action]
        return []

    def on_key_event(
        self, code: int, value: int, profile: str = "", now: float | None = None
    ) -> tuple[list[KeyCombo | list[str] | str], float | None]:
        cur_now = self._clock() if now is None else now

        # Ignore auto-repeat
        if value == 2:
            return [], self._pending_deadline

        if value == 1:
            self._down_ts[code] = cur_now
            if self._held_keys:
                # Chord/combo (e.g. Shift+A) -> invalidate any tap sequence
                self._dirty_combo = True
                self._current_seq.clear()
                self._pending_action = None
                self._pending_deadline = None
            elif self._current_seq and ((cur_now - self._last_tap_ts) * 1000.0 > self.cfg.sequence_timeout_ms):
                self._current_seq.clear()
                self._pending_action = None
                self._pending_deadline = None
            self._held_keys.add(code)
            return [], self._pending_deadline

        if value == 0:
            self._held_keys.discard(code)
            down_t = self._down_ts.pop(code, cur_now)

            if self._dirty_combo:
                if not self._held_keys:
                    self._dirty_combo = False
                return [], None

            dur_ms = (cur_now - down_t) * 1000.0
            if dur_ms > self.cfg.tap_max_ms:
                self._current_seq.clear()
                self._pending_action = None
                self._pending_deadline = None
                return [], None

            if self._current_seq and ((cur_now - self._last_tap_ts) * 1000.0 > self.cfg.sequence_timeout_ms):
                self._current_seq.clear()
                self._pending_action = None
                self._pending_deadline = None

            self._current_seq.append(code)
            self._last_tap_ts = cur_now

            actions, deadline = self._evaluate_sequence(self._current_seq, profile, cur_now)
            if actions or deadline is not None:
                return actions, deadline

            # Current sequence didn't match any rule; retry with just the latest tap
            # so typing normal text right before a sequence (e.g. "abc" then Shift, Shift) works.
            if len(self._current_seq) > 1:
                self._current_seq = [code]
                actions, deadline = self._evaluate_sequence(self._current_seq, profile, cur_now)
                if actions or deadline is not None:
                    return actions, deadline

            self._current_seq.clear()
            self._pending_action = None
            self._pending_deadline = None
            return [], None

        return [], self._pending_deadline


def _scan_keyboard_paths(cfg: KeyboardSequencesConfig, active_paths: set[str]) -> list[str]:
    found: list[str] = []
    for path in list_devices():
        if path in active_paths:
            continue
        try:
            dev = InputDevice(path)
            try:
                if is_target_keyboard_device(dev, cfg):
                    found.append(path)
            finally:
                dev.close()
        except OSError:
            continue
    return found


async def run_keyboard_sequence_watcher(
    daemon: KamvasDaemon,
    cfg: KeyboardSequencesConfig,
) -> None:
    """Continuously discover and watch keyboard devices for multi-tap sequences."""
    detector = KeyboardSequenceDetector(cfg)
    tasks: dict[str, asyncio.Task[None]] = {}
    timeout_handle: asyncio.TimerHandle | None = None
    loop = asyncio.get_running_loop()

    def _schedule_timeout(deadline: float | None) -> None:
        nonlocal timeout_handle
        if timeout_handle is not None:
            timeout_handle.cancel()
            timeout_handle = None
        if deadline is None:
            return
        delay = max(0.005, deadline - time.monotonic())

        def _fire() -> None:
            nonlocal timeout_handle
            timeout_handle = None
            for act in detector.on_timeout():
                asyncio.create_task(daemon.execute_binding(act))

        timeout_handle = loop.call_later(delay, _fire)

    async def _watch_kbd(path: str) -> None:
        dev: InputDevice | None = None
        try:
            dev = InputDevice(path)
            if cfg.debug_log or daemon.verbose:
                print(f"[KBD_SEQ] Watching {path} -> {dev.name}")
            async for ev in dev.async_read_loop():
                if ev.type != ecodes.EV_KEY:
                    continue
                profile = daemon.state.active_profile or ""
                actions, deadline = detector.on_key_event(ev.code, ev.value, profile=profile)
                _schedule_timeout(deadline)
                for act in actions:
                    if cfg.debug_log or daemon.verbose:
                        print(f"[KBD_SEQ] Triggered ({profile}): {act!r}")
                    await daemon.execute_binding(act)
        except OSError as exc:
            if cfg.debug_log or daemon.verbose:
                print(f"[KBD_SEQ] Detached {path}: {exc}")
        finally:
            if dev is not None:
                dev.close()
            tasks.pop(path, None)

    try:
        while True:
            new_paths = await asyncio.to_thread(_scan_keyboard_paths, cfg, set(tasks.keys()))
            for path in new_paths:
                if path not in tasks:
                    tasks[path] = asyncio.create_task(_watch_kbd(path))
            await asyncio.sleep(2.0)
    finally:
        if timeout_handle is not None:
            timeout_handle.cancel()
        for t in list(tasks.values()):
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks.values(), return_exceptions=True)


def install_keyboard_sequences(
    daemon: KamvasDaemon,
    config_path: str | Path | None = None,
) -> KeyboardSequencesConfig:
    """Load [keyboard_sequences] config and log status if enabled."""
    cfg = load_keyboard_sequences_config(config_path)
    if cfg.enabled and (daemon.verbose or cfg.debug_log):
        print(
            f"[KBD_SEQ] Enabled ({len(cfg.rules)} rules, tap_max={cfg.tap_max_ms}ms, "
            f"timeout={cfg.sequence_timeout_ms}ms)"
        )
    return cfg
