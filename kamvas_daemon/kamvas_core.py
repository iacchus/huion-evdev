#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import json
import math
import os
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable, Iterable, Union

from evdev import InputDevice, InputEvent, UInput, ecodes, list_devices

CAPTURE_SOCK_PATH = "/tmp/kamvas_daemon_capture.sock"

HandlerReturn = Union[None, Awaitable[None]]
ContextCallback = Callable[["EventContext"], HandlerReturn]


@dataclass(frozen=True)
class KeyCombo:
    """Single key or multi-key chord emitted via UInput."""

    codes: tuple[int, ...]
    label: str = ""

    def __init__(self, *codes: int, label: str = "") -> None:
        object.__setattr__(self, "codes", tuple(codes))
        object.__setattr__(self, "label", label)


@dataclass
class WheelModifierBinding:
    """Modifier-conditional override for a WheelMode."""

    spec: str
    groups: tuple[frozenset[int], ...]
    cw: KeyCombo | str | list[str] | None = None
    ccw: KeyCombo | str | list[str] | None = None


@dataclass
class WheelMode:
    """Defines clockwise (CW) and counter-clockwise (CCW) actions for a wheel mode."""

    name: str
    cw: KeyCombo | str | list[str] | None = None
    ccw: KeyCombo | str | list[str] | None = None
    icon: str = ""
    css_class: str = ""
    modifiers: list[WheelModifierBinding] = field(default_factory=list)


@dataclass(frozen=True)
class KeyModifierBinding:
    """Defines a modifier-conditioned key binding inside [profiles.<name>.keys]."""

    trigger_code: int
    context: str | None
    groups: tuple[frozenset[int], ...]
    action: KeyCombo | list[str] | str


@dataclass
class ProfileConfig:
    """Declarative profile holding static key bindings and wheel modes."""

    name: str
    keys: dict[int | tuple[int, str], KeyCombo | list[str] | str] = field(default_factory=dict)
    mod_keys: list[KeyModifierBinding] = field(default_factory=list)
    wheels: dict[str, list[WheelMode]] = field(default_factory=dict)
    wheel_rel_map: dict[int, str] = field(default_factory=dict)
    wheel_key_map: dict[int, tuple[str, str]] = field(default_factory=dict)
    icon: str = ""
    css_class: str = ""


@dataclass(frozen=True)
class GestureCombo:
    """Single declarative point combining held keys, gesture (x, y), touch, and predicates."""

    name: str
    held_keys: frozenset[int] = field(default_factory=frozenset)
    touch: bool | None = None
    profile: str | None = None
    min_dx: float | None = None
    max_dx: float | None = None
    min_dy: float | None = None
    max_dy: float | None = None
    min_distance: float | None = None
    max_distance: float | None = None
    predicate: Callable[["EventContext"], bool] | None = None
    cooldown: float = 0.35


@dataclass
class PenTelemetry:
    """Continuous state of stylus position, buttons, gesture origin, and active profile."""

    x: int = 0
    y: int = 0
    prev_x: int = 0
    prev_y: int = 0
    origin_x: int = 0
    origin_y: int = 0
    pressure_raw: int = 0
    pressure_max: int = 8192
    tilt_x: int = 0
    tilt_y: int = 0
    touch: bool = False
    active_keys: set[int] = field(default_factory=set)
    active_profile: str = ""
    wheel_mode_indices: dict[str, int] = field(default_factory=dict)

    @property
    def step_dx(self) -> int:
        return self.x - self.prev_x

    @property
    def step_dy(self) -> int:
        return self.y - self.prev_y

    @property
    def gesture_dx(self) -> int:
        return self.x - self.origin_x

    @property
    def gesture_dy(self) -> int:
        return self.y - self.origin_y

    @property
    def gesture_distance(self) -> float:
        return math.hypot(float(self.gesture_dx), float(self.gesture_dy))

    @property
    def pressure_ratio(self) -> float:
        if self.pressure_max <= 0:
            return 0.0
        return max(0.0, min(1.0, self.pressure_raw / self.pressure_max))

    @property
    def tilt_magnitude(self) -> float:
        return math.hypot(float(self.tilt_x), float(self.tilt_y))

    @property
    def context(self) -> str:
        return "TOUCH" if self.touch else "HOVER"

    def anchor_gesture_origin(self) -> None:
        self.origin_x = self.x
        self.origin_y = self.y


@dataclass
class EventContext:
    """Snapshot passed to decorated handlers containing co-occurring events and full state."""

    daemon: "KamvasDaemon"
    state: PenTelemetry
    events: tuple[InputEvent, ...]
    device_path: str
    device_name: str
    timestamp: float = field(default_factory=time.monotonic)


@dataclass
class _AnyRule:
    func: ContextCallback
    on_sync_only: bool
    profile: str | None


@dataclass
class _ComboRule:
    combo: GestureCombo
    func: ContextCallback
    last_fired: float = -999.0
    was_matching: bool = False


class KamvasDaemon:
    """Asynchronous evdev + UInput daemon with profiles, decorators, and hot-plug support."""

    BTN_NEAR_TIP = ecodes.BTN_STYLUS2
    BTN_MIDDLE = ecodes.BTN_STYLUS
    BTN_TOP = getattr(ecodes, "BTN_STYLUS3", 0x14B)

    def __init__(
        self,
        name_keywords: tuple[str, ...] = ("opentabletdriver", "huion", "kamvas", "stylus", "pen"),
        uinput_name: str = "Kamvas-Virtual-Macro-Keyboard",
        state_file: Path | None = None,
        notify_enabled: bool = True,
        rescan_interval: float = 2.0,
        btn_near_tip: int = ecodes.BTN_STYLUS2,
        btn_middle: int = ecodes.BTN_STYLUS,
        btn_top: int = 0x14B,
        verbose: bool = False,
    ) -> None:
        self.name_keywords = tuple(k.lower() for k in name_keywords)
        self.uinput_name = uinput_name
        self.state_file = state_file or (Path.home() / ".local/state/kamvas_daemon_state.json")
        self.notify_enabled = notify_enabled
        self.rescan_interval = rescan_interval
        self.btn_near_tip = btn_near_tip
        self.btn_middle = btn_middle
        self.btn_top = btn_top
        self.verbose = verbose
        self.profiles: dict[str, ProfileConfig] = {}
        self.profile_order: list[str] = []
        self.state = PenTelemetry()
        self._any_rules: list[_AnyRule] = []
        self._combo_rules: list[_ComboRule] = []
        self._uinput: UInput | None = None
        self._pointer_uinput: UInput | None = None
        self._pointer_held_buttons: set[int] = set()
        self._active_tasks: dict[str, asyncio.Task[None]] = {}
        self._capture_writers: set[asyncio.StreamWriter] = set()
        self._capture_server: asyncio.AbstractServer | None = None
        self._bg_tasks: set[asyncio.Task[int]] = set()
        self._radial_hold_keys: set[int] = set()

    def register_profile(self, profile: ProfileConfig, default: bool = False) -> None:
        self.profiles[profile.name] = profile
        if profile.name not in self.profile_order:
            self.profile_order.append(profile.name)
        for wheel_id in profile.wheels:
            self.state.wheel_mode_indices.setdefault(wheel_id, 0)
        if default or not self.state.active_profile:
            self.state.active_profile = profile.name
        self._persist_state()

    @property
    def current_profile(self) -> ProfileConfig | None:
        return self.profiles.get(self.state.active_profile)

    def set_profile(self, name: str, announce: bool = True) -> str:
        if name not in self.profiles:
            raise KeyError(f"Unknown profile: {name}")
        if self.state.active_profile == name:
            return name
        self.state.active_profile = name
        self._persist_state()
        if announce:
            asyncio.create_task(self.notify("Kamvas Profile", f"Active: {name}"))
        return name

    def cycle_profile(self, step: int = 1, announce: bool = True) -> str:
        if not self.profile_order:
            return ""
        cur = self.state.active_profile
        idx = self.profile_order.index(cur) if cur in self.profile_order else -1
        nxt = self.profile_order[(idx + step) % len(self.profile_order)]
        return self.set_profile(nxt, announce=announce)

    def _resolve_wheel_action(
        self,
        wm: WheelMode,
        direction: str,
    ) -> KeyCombo | str | list[str] | None:
        held = self.state.active_keys
        if wm.modifiers and held:
            for mod in sorted(wm.modifiers, key=lambda m: len(m.groups), reverse=True):
                if mod.groups and all(held & grp for grp in mod.groups):
                    override = mod.cw if direction == "cw" else mod.ccw
                    if override is not None:
                        return override
        return wm.cw if direction == "cw" else wm.ccw

    def _resolve_key_binding(
        self,
        prof: ProfileConfig,
        code: int,
    ) -> KeyCombo | list[str] | str | None:
        if prof.mod_keys:
            held = self.state.active_keys
            ctx_name = self.state.context
            candidates = [
                mk
                for mk in prof.mod_keys
                if mk.trigger_code == code and (mk.context is None or mk.context == ctx_name)
            ]
            for mk in sorted(
                candidates,
                key=lambda m: (len(m.groups), 1 if m.context is not None else 0),
                reverse=True,
            ):
                if mk.groups and all(held & grp for grp in mk.groups):
                    return mk.action
        return prof.keys.get((code, self.state.context)) or prof.keys.get(code)

    def current_wheel_mode(self, wheel_id: str) -> WheelMode | None:
        prof = self.current_profile
        if not prof or wheel_id not in prof.wheels or not prof.wheels[wheel_id]:
            return None
        modes = prof.wheels[wheel_id]
        idx = self.state.wheel_mode_indices.get(wheel_id, 0) % len(modes)
        return modes[idx]

    def cycle_wheel_mode(self, wheel_id: str, step: int = 1, announce: bool = True) -> str:
        prof = self.current_profile
        if not prof or wheel_id not in prof.wheels or not prof.wheels[wheel_id]:
            return ""
        modes = prof.wheels[wheel_id]
        idx = (self.state.wheel_mode_indices.get(wheel_id, 0) + step) % len(modes)
        self.state.wheel_mode_indices[wheel_id] = idx
        mode_name = modes[idx].name
        self._persist_state()
        if announce:
            asyncio.create_task(self.notify(f"Wheel ({wheel_id})", f"[{prof.name}] Mode: {mode_name}"))
        return mode_name

    def _persist_state(self) -> None:
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            prof = self.current_profile
            wheel_names = {
                w_id: wm.name
                for w_id in (prof.wheels if prof else {})
                if (wm := self.current_wheel_mode(w_id)) is not None
            }
            payload = {
                "profile": self.state.active_profile,
                "wheel_indices": self.state.wheel_mode_indices,
                "wheel_modes": wheel_names,
            }
            self.state_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except OSError:
            pass

    def _collect_uinput_keys(self) -> list[int]:
        keys: set[int] = {
            ecodes.KEY_ESC,
            ecodes.KEY_LEFTCTRL,
            ecodes.KEY_LEFTSHIFT,
            ecodes.KEY_LEFTALT,
            ecodes.KEY_LEFTMETA,
        }
        for prof in self.profiles.values():
            for binding in prof.keys.values():
                if isinstance(binding, KeyCombo):
                    keys.update(binding.codes)
            for mk in prof.mod_keys:
                if isinstance(mk.action, KeyCombo):
                    keys.update(mk.action.codes)
            for modes in prof.wheels.values():
                for wm in modes:
                    for act in (wm.cw, wm.ccw):
                        if isinstance(act, KeyCombo):
                            keys.update(act.codes)
        for path in list_devices():
            try:
                dev = InputDevice(path)
                if dev.name == "OpenTabletDriver Virtual Keyboard":
                    keys.update(dev.capabilities().get(ecodes.EV_KEY, []))
                    dev.close()
                    break
                dev.close()
            except OSError:
                continue
        return sorted(keys)

    def _ensure_uinput(self) -> UInput:
        if self._uinput is None:
            self._uinput = UInput(
                {ecodes.EV_KEY: self._collect_uinput_keys()},
                name=self.uinput_name,
            )
        return self._uinput

    def send_combo(self, combo: KeyCombo) -> None:
        ui = self._ensure_uinput()
        for code in combo.codes:
            ui.write(ecodes.EV_KEY, code, 1)
        ui.syn()
        for code in reversed(combo.codes):
            ui.write(ecodes.EV_KEY, code, 0)
        ui.syn()

    def _ensure_pointer_uinput(self) -> UInput:
        if self._pointer_uinput is None:
            self._pointer_uinput = UInput(
                {
                    ecodes.EV_REL: [
                        ecodes.REL_X,
                        ecodes.REL_Y,
                        ecodes.REL_WHEEL,
                        ecodes.REL_HWHEEL,
                    ],
                    ecodes.EV_KEY: [
                        ecodes.BTN_LEFT,
                        ecodes.BTN_RIGHT,
                        ecodes.BTN_MIDDLE,
                    ],
                },
                name=f"{self.uinput_name}-Pointer",
            )
        return self._pointer_uinput

    @staticmethod
    def _resolve_pointer_button(name: str) -> int:
        key = name.strip().lower()
        if key in ("", "left", "btn_left", "1"):
            return ecodes.BTN_LEFT
        if key in ("right", "btn_right", "3"):
            return ecodes.BTN_RIGHT
        if key in ("middle", "btn_middle", "2"):
            return ecodes.BTN_MIDDLE
        raise ValueError(f"Unknown pointer button: {name!r}")

    def send_pointer_move(self, dx: int = 0, dy: int = 0) -> None:
        if dx == 0 and dy == 0:
            return
        ui = self._ensure_pointer_uinput()
        if dx != 0:
            ui.write(ecodes.EV_REL, ecodes.REL_X, int(dx))
        if dy != 0:
            ui.write(ecodes.EV_REL, ecodes.REL_Y, int(dy))
        ui.syn()

    def send_pointer_scroll(self, dx: int = 0, dy: int = 0) -> None:
        if dx == 0 and dy == 0:
            return
        ui = self._ensure_pointer_uinput()
        if dx != 0:
            ui.write(ecodes.EV_REL, ecodes.REL_HWHEEL, int(dx))
        if dy != 0:
            ui.write(ecodes.EV_REL, ecodes.REL_WHEEL, int(dy))
        ui.syn()

    def send_pointer_click(self, button: str = "left", count: int = 1) -> None:
        code = self._resolve_pointer_button(button)
        ui = self._ensure_pointer_uinput()
        for _ in range(max(1, int(count))):
            ui.write(ecodes.EV_KEY, code, 1)
            ui.syn()
            ui.write(ecodes.EV_KEY, code, 0)
            ui.syn()
        self._pointer_held_buttons.discard(code)

    def toggle_pointer_hold(self, button: str = "left") -> bool:
        code = self._resolve_pointer_button(button)
        ui = self._ensure_pointer_uinput()
        if code in self._pointer_held_buttons:
            ui.write(ecodes.EV_KEY, code, 0)
            ui.syn()
            self._pointer_held_buttons.discard(code)
            return False
        ui.write(ecodes.EV_KEY, code, 1)
        ui.syn()
        self._pointer_held_buttons.add(code)
        return True

    @staticmethod
    def _parse_pointer_delta(arg: str) -> tuple[int, int]:
        parts = [p.strip() for p in arg.split(":") if p.strip()]
        if not parts:
            return 0, 0
        if len(parts) == 2 and parts[0].lower() in ("x", "y", "h", "v"):
            axis = parts[0].lower()
            val = int(float(parts[1]))
            return (val, 0) if axis in ("x", "h") else (0, val)
        if len(parts) >= 2:
            return int(float(parts[0])), int(float(parts[1]))
        return int(float(parts[0])), 0

    @staticmethod
    def _extra_bin_dirs() -> list[Path]:
        dirs: list[Path] = [
            Path(sys.executable).parent,
            Path(sys.prefix) / "bin",
            Path.home() / ".venv" / "bin",
            Path.home() / ".local" / "bin",
        ]
        unique: list[Path] = []
        seen: set[str] = set()
        for d in dirs:
            s = str(d)
            if s and s not in seen:
                seen.add(s)
                unique.append(d)
        return unique

    @classmethod
    def _build_subprocess_env(cls) -> dict[str, str]:
        env = os.environ.copy()
        path_parts = [p for p in env.get("PATH", "").split(os.pathsep) if p]
        for extra_dir in reversed(cls._extra_bin_dirs()):
            extra = str(extra_dir)
            if extra not in path_parts:
                path_parts.insert(0, extra)
        env["PATH"] = os.pathsep.join(path_parts)
        return env

    @staticmethod
    def _parse_radial_menu_action(action: Any) -> tuple[str, str, bool] | None:
        if not isinstance(action, str) or not action.startswith("action:"):
            return None
        _, _, rest = action.partition(":")
        op, _, arg = rest.partition(":")
        if op not in ("radial_menu", "radial_menu_hold"):
            return None
        parts = [p.strip() for p in arg.split(":")] if arg else []
        profile = parts[0] if parts and parts[0] else "default"
        is_hold = op == "radial_menu_hold"
        transport = "auto"
        for extra in parts[1:]:
            if not extra:
                continue
            if extra.lower() == "hold":
                is_hold = True
            else:
                transport = extra
        return profile, transport, is_hold

    @staticmethod
    def _swaypie_socket_path() -> Path:
        runtime = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
        return Path(runtime) / "swaypie.sock"

    async def _activate_swaypie_menu(self) -> None:
        sock_path = self._swaypie_socket_path()
        if sock_path.exists():
            try:
                _reader, writer = await asyncio.open_unix_connection(str(sock_path))
                writer.write(b'{"cmd": "activate"}\n')
                await writer.drain()
                writer.close()
                await writer.wait_closed()
                return
            except OSError:
                pass
        await self.run_shell([self._resolve_swaypie_bin(), "activate"], wait=False)

    @classmethod
    def _resolve_swaypie_bin(cls) -> str:
        for bin_dir in cls._extra_bin_dirs():
            candidate = bin_dir / "swaypie"
            if candidate.is_file():
                return str(candidate)
        return shutil.which("swaypie") or "swaypie"

    async def run_shell(self, cmd: list[str], *, wait: bool = False) -> None:
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                start_new_session=True,
                env=self._build_subprocess_env(),
            )
            if wait:
                await proc.wait()
            else:
                task = asyncio.create_task(proc.wait())
                self._bg_tasks.add(task)
                task.add_done_callback(self._bg_tasks.discard)
        except FileNotFoundError as exc:
            print(f"[ERR] Command not found: {exc}")

    async def notify(self, title: str, body: str) -> None:
        if not self.notify_enabled:
            return
        await self.run_shell(["notify-send", "-t", "900", "-a", "KamvasDaemon", title, body], wait=False)

    async def execute_binding(self, action: KeyCombo | list[str] | str | None) -> None:
        if action is None:
            return
        if isinstance(action, KeyCombo):
            self.send_combo(action)
        elif isinstance(action, list):
            await self.run_shell(action, wait=False)
        elif isinstance(action, str):
            if action.startswith("action:"):
                _, _, rest = action.partition(":")
                op, _, arg = rest.partition(":")
                if op == "cycle_profile":
                    self.cycle_profile(announce=True)
                elif op == "cycle_profile_prev":
                    self.cycle_profile(step=-1, announce=True)
                elif op == "set_profile" and arg:
                    self.set_profile(arg, announce=True)
                elif op == "cycle_wheel_mode":
                    wheel_id = arg or "wheel1"
                    self.cycle_wheel_mode(wheel_id, announce=True)
                elif op == "cycle_wheel_mode_prev":
                    wheel_id = arg or "wheel1"
                    self.cycle_wheel_mode(wheel_id, step=-1, announce=True)
                elif op == "pointer_move":
                    try:
                        dx, dy = self._parse_pointer_delta(arg)
                        self.send_pointer_move(dx, dy)
                    except ValueError as exc:
                        print(f"[ERR] Invalid pointer_move '{arg}': {exc}")
                elif op == "pointer_scroll":
                    try:
                        dx, dy = self._parse_pointer_delta(arg)
                        self.send_pointer_scroll(dx, dy)
                    except ValueError as exc:
                        print(f"[ERR] Invalid pointer_scroll '{arg}': {exc}")
                elif op == "pointer_click":
                    try:
                        self.send_pointer_click(arg or "left", count=1)
                    except ValueError as exc:
                        print(f"[ERR] Invalid pointer_click '{arg}': {exc}")
                elif op == "pointer_double_click":
                    try:
                        self.send_pointer_click(arg or "left", count=2)
                    except ValueError as exc:
                        print(f"[ERR] Invalid pointer_double_click '{arg}': {exc}")
                elif op == "pointer_toggle_drag":
                    try:
                        self.toggle_pointer_hold(arg or "left")
                    except ValueError as exc:
                        print(f"[ERR] Invalid pointer_toggle_drag '{arg}': {exc}")
                elif op in ("radial_menu", "radial_menu_hold"):
                    parsed = self._parse_radial_menu_action(action)
                    if parsed is not None:
                        profile, transport, _is_hold = parsed
                        await self.run_shell(
                            [
                                self._resolve_swaypie_bin(),
                                "open",
                                "--profile",
                                profile,
                                "--transport",
                                transport,
                            ],
                            wait=False,
                        )
            else:
                await self.run_shell(["sh", "-c", action], wait=False)

    def on_any(
        self,
        *,
        on_sync_only: bool = False,
        profile: str | None = None,
    ) -> Callable[[ContextCallback], ContextCallback]:
        def decorator(func: ContextCallback) -> ContextCallback:
            self._any_rules.append(_AnyRule(func=func, on_sync_only=on_sync_only, profile=profile))
            return func

        return decorator

    def on_combo(self, combo: GestureCombo) -> Callable[[ContextCallback], ContextCallback]:
        def decorator(func: ContextCallback) -> ContextCallback:
            self._combo_rules.append(_ComboRule(combo=combo, func=func))
            return func

        return decorator

    def _combo_matches(self, combo: GestureCombo, ctx: EventContext) -> bool:
        st = ctx.state
        if combo.profile and combo.profile != st.active_profile:
            return False
        if combo.touch is not None and st.touch != combo.touch:
            return False
        if combo.held_keys and not combo.held_keys.issubset(st.active_keys):
            return False
        dx = float(st.gesture_dx)
        dy = float(st.gesture_dy)
        if combo.min_dx is not None and dx < combo.min_dx:
            return False
        if combo.max_dx is not None and dx > combo.max_dx:
            return False
        if combo.min_dy is not None and dy < combo.min_dy:
            return False
        if combo.max_dy is not None and dy > combo.max_dy:
            return False
        if combo.min_distance is not None and st.gesture_distance < combo.min_distance:
            return False
        if combo.max_distance is not None and st.gesture_distance > combo.max_distance:
            return False
        if combo.predicate is not None and not combo.predicate(ctx):
            return False
        return True

    async def _invoke_ctx(self, func: ContextCallback, ctx: EventContext) -> None:
        res = func(ctx)
        if asyncio.iscoroutine(res) or isinstance(res, Awaitable):
            await res

    def _resolve_capture_key_name(self, code: int) -> str | None:
        fallback = {
            0x149: "BTN_STYLUS3",
            0x14A: "BTN_TOUCH",
            0x14B: "BTN_STYLUS",
            0x14C: "BTN_STYLUS2",
        }
        raw = ecodes.KEY.get(code) or ecodes.BTN.get(code)
        if isinstance(raw, (list, tuple)) and raw:
            return str(raw[0])
        if isinstance(raw, str):
            return raw
        if code in fallback:
            return fallback[code]
        if code == self.btn_middle:
            return "BTN_STYLUS"
        if code == self.btn_near_tip:
            return "BTN_STYLUS2"
        if code == self.btn_top:
            return "BTN_STYLUS3"
        return None

    def _broadcast_capture_event(self, code: int) -> None:
        if not self._capture_writers:
            return
        name = self._resolve_capture_key_name(code)
        if not name or name in {"BTN_TOUCH", "BTN_LEFT", "BTN_RIGHT"} or name.startswith("BTN_TOOL_"):
            return
        payload = (json.dumps({"code": int(code), "name": name, "touch": bool(self.state.touch)}) + "\n").encode("utf-8")
        dead: list[asyncio.StreamWriter] = []
        for writer in list(self._capture_writers):
            try:
                writer.write(payload)
            except Exception:
                dead.append(writer)
        for writer in dead:
            self._capture_writers.discard(writer)
            try:
                writer.close()
            except Exception:
                pass

    async def _handle_capture_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        self._capture_writers.add(writer)
        try:
            while not reader.at_eof():
                data = await reader.read(256)
                if not data:
                    break
        except Exception:
            pass
        finally:
            self._capture_writers.discard(writer)
            try:
                writer.close()
            except Exception:
                pass

    async def _start_capture_server(self) -> None:
        sock = Path(CAPTURE_SOCK_PATH)
        try:
            sock.unlink(missing_ok=True)
            self._capture_server = await asyncio.start_unix_server(
                self._handle_capture_client,
                path=str(sock),
            )
            sock.chmod(0o600)
        except OSError as exc:
            if self.verbose:
                print(f"[CAPTURE_SOCK] Could not start {CAPTURE_SOCK_PATH}: {exc}")

    async def _stop_capture_server(self) -> None:
        for writer in list(self._capture_writers):
            try:
                writer.close()
            except Exception:
                pass
        self._capture_writers.clear()
        if self._capture_server is not None:
            self._capture_server.close()
            try:
                await self._capture_server.wait_closed()
            except Exception:
                pass
            self._capture_server = None
        try:
            Path(CAPTURE_SOCK_PATH).unlink(missing_ok=True)
        except OSError:
            pass

    def _apply_raw_event(self, ev: InputEvent) -> None:
        st = self.state
        if ev.type == ecodes.EV_ABS:
            if ev.code == ecodes.ABS_X:
                st.prev_x = st.x
                st.x = ev.value
            elif ev.code == ecodes.ABS_Y:
                st.prev_y = st.y
                st.y = ev.value
            elif ev.code == ecodes.ABS_PRESSURE:
                st.pressure_raw = ev.value
            elif ev.code == ecodes.ABS_TILT_X:
                st.tilt_x = ev.value
            elif ev.code == ecodes.ABS_TILT_Y:
                st.tilt_y = ev.value
        elif ev.type == ecodes.EV_KEY:
            if ev.code == ecodes.BTN_TOOL_PEN and ev.value == 0:
                st.touch = False
                st.pressure_raw = 0
                for btn in (self.btn_near_tip, self.btn_middle, self.btn_top):
                    st.active_keys.discard(btn)
            elif ev.code == ecodes.BTN_TOUCH:
                st.touch = ev.value != 0
                if ev.value == 1:
                    st.anchor_gesture_origin()
            elif ev.value == 1:
                st.active_keys.add(ev.code)
                st.anchor_gesture_origin()
                self._broadcast_capture_event(ev.code)
            elif ev.value == 0:
                st.active_keys.discard(ev.code)

    async def _dispatch_batch(
        self,
        batch: Iterable[InputEvent],
        device_path: str,
        device_name: str,
        is_sync: bool,
    ) -> None:
        ctx = EventContext(
            daemon=self,
            state=self.state,
            events=tuple(batch),
            device_path=device_path,
            device_name=device_name,
        )
        for rule in self._any_rules:
            if rule.profile and rule.profile != self.state.active_profile:
                continue
            if rule.on_sync_only and not is_sync:
                continue
            await self._invoke_ctx(rule.func, ctx)

        now = ctx.timestamp
        for crule in self._combo_rules:
            matched = self._combo_matches(crule.combo, ctx)
            if matched:
                if not crule.was_matching and (now - crule.last_fired) >= crule.combo.cooldown:
                    crule.last_fired = now
                    crule.was_matching = True
                    self.state.anchor_gesture_origin()
                    await self._invoke_ctx(crule.func, ctx)
            else:
                crule.was_matching = False

        prof = self.current_profile
        if prof:
            for ev in ctx.events:
                if ev.type == ecodes.EV_KEY and ev.value == 1 and ev.code != ecodes.BTN_TOUCH:
                    if ev.code in prof.wheel_key_map:
                        wheel_id, direction = prof.wheel_key_map[ev.code]
                        wm = self.current_wheel_mode(wheel_id)
                        if wm:
                            action = self._resolve_wheel_action(wm, direction)
                            await self.execute_binding(action)
                        continue
                    binding = self._resolve_key_binding(prof, ev.code)
                    if binding is not None:
                        parsed_rm = self._parse_radial_menu_action(binding)
                        if parsed_rm is not None and parsed_rm[2]:
                            self._radial_hold_keys.add(ev.code)
                        await self.execute_binding(binding)
                elif ev.type == ecodes.EV_KEY and ev.value == 0:
                    if ev.code in self._radial_hold_keys:
                        self._radial_hold_keys.discard(ev.code)
                        await self._activate_swaypie_menu()
                    elif ev.code == ecodes.BTN_TOOL_PEN:
                        pen_held = [
                            b for b in (self.btn_near_tip, self.btn_middle, self.btn_top)
                            if b in self._radial_hold_keys
                        ]
                        if pen_held:
                            for b in pen_held:
                                self._radial_hold_keys.discard(b)
                            await self._activate_swaypie_menu()
                elif ev.type == ecodes.EV_REL and ev.value != 0:
                    wheel_id = prof.wheel_rel_map.get(ev.code)
                    if wheel_id:
                        wm = self.current_wheel_mode(wheel_id)
                        if wm:
                            direction = "cw" if ev.value > 0 else "ccw"
                            action = self._resolve_wheel_action(wm, direction)
                            await self.execute_binding(action)

    def _discover_matching_paths(self) -> list[str]:
        matched: list[str] = []
        for path in list_devices():
            try:
                dev = InputDevice(path)
                name = (dev.name or "").lower()
                if name == self.uinput_name.lower():
                    dev.close()
                    continue
                caps = dev.capabilities(absinfo=True)
                has_caps = any(t in caps for t in (ecodes.EV_KEY, ecodes.EV_ABS, ecodes.EV_REL))
                if any(k in name for k in self.name_keywords) and has_caps:
                    matched.append(path)
                    abs_map = dict(caps.get(ecodes.EV_ABS, []))
                    if ecodes.ABS_PRESSURE in abs_map:
                        info = abs_map[ecodes.ABS_PRESSURE]
                        if getattr(info, "max", 0) > 0:
                            self.state.pressure_max = info.max
                dev.close()
            except OSError:
                continue
        return matched

    async def _watch_path(self, path: str) -> None:
        dev: InputDevice | None = None
        pending_events: list[InputEvent] = []
        try:
            dev = InputDevice(path)
            dev_name = dev.name or path
            if self.verbose:
                print(f"[ATTACH] {path} -> {dev_name}")
            async for event in dev.async_read_loop():
                self._apply_raw_event(event)
                pending_events.append(event)
                if event.type == ecodes.EV_SYN and event.code == ecodes.SYN_REPORT:
                    batch = pending_events
                    pending_events = []
                    await self._dispatch_batch(batch, path, dev_name, is_sync=True)
        except OSError as exc:
            if self.verbose:
                print(f"[DETACH] {path}: {exc}")
        finally:
            if dev is not None:
                dev.close()
            self._active_tasks.pop(path, None)

    async def run(self) -> None:
        self._ensure_uinput()
        await self._start_capture_server()
        print(f"[READY] UInput '{self.uinput_name}' | Initial profile: '{self.state.active_profile}'")
        try:
            while True:
                for path in await asyncio.to_thread(self._discover_matching_paths):
                    if path not in self._active_tasks:
                        self._active_tasks[path] = asyncio.create_task(self._watch_path(path))
                await asyncio.sleep(self.rescan_interval)
        finally:
            for task in list(self._active_tasks.values()):
                task.cancel()
            await asyncio.gather(*self._active_tasks.values(), return_exceptions=True)
            await self._stop_capture_server()
            if self._uinput is not None:
                self._uinput.close()
            if self._pointer_uinput is not None:
                for btn_code in list(self._pointer_held_buttons):
                    try:
                        self._pointer_uinput.write(ecodes.EV_KEY, btn_code, 0)
                    except Exception:
                        pass
                try:
                    self._pointer_uinput.syn()
                except Exception:
                    pass
                self._pointer_held_buttons.clear()
                self._pointer_uinput.close()
