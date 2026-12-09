#!/usr/bin/env python3

from __future__ import annotations

import asyncio
import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable, Iterable, Union

import evdev
from evdev import InputDevice, InputEvent, UInput, ecodes, list_devices

HandlerReturn = Union[None, Awaitable[None]]
ContextCallback = Callable[["EventContext"], HandlerReturn]


@dataclass(frozen=True)
class KeyCombo:
    """Tecla única ou combinação emitida via UInput."""
    codes: tuple[int, ...]
    label: str = ""

    def __init__(self, *codes: int, label: str = "") -> None:
        object.__setattr__(self, "codes", tuple(codes))
        object.__setattr__(self, "label", label)


@dataclass
class WheelMode:
    name: str
    cw: KeyCombo | str | list[str] | None = None
    ccw: KeyCombo | str | list[str] | None = None


@dataclass
class ProfileConfig:
    name: str
    keys: dict[int | tuple[int, str], KeyCombo | list[str] | str] = field(default_factory=dict)
    wheels: dict[str, list[WheelMode]] = field(default_factory=dict)
    wheel_rel_map: dict[int, str] = field(default_factory=dict)


@dataclass(frozen=True)
class GestureCombo:
    """
    Ponto único para combinar múltiplos eventos e estados.
    Exemplo: segurando BTN_STYLUS2, gesto para cima (dy <= -80) sem encostar na tela (touch=False).
    """
    name: str
    held_keys: frozenset[int] = field(default_factory=frozenset)
    touch: bool | None = None
    profile: str | None = None
    # Gesto relativo desde o início do movimento/segurar:
    # dx e dy medem (x_atual - x_origem) e (y_atual - y_origem).
    # Em coordenadas de tela, subir é dy negativo (ex.: min_dy=-80.0).
    min_dx: float | None = None
    max_dx: float | None = None
    min_dy: float | None = None
    max_dy: float | None = None
    min_distance: float | None = None
    # Predicado livre recebendo EventContext para condições extras (pressão, tilt, modo, etc.)
    predicate: Callable[["EventContext"], bool] | None = None
    cooldown: float = 0.35


@dataclass
class PenTelemetry:
    """Estado completo e contínuo da caneta, botões, gesto e perfis."""
    x: int = 0
    y: int = 0
    prev_x: int = 0
    prev_y: int = 0
    # Origem de referência para gestos (atualizada ao iniciar toque/botão ou resetar gesto)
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
    """Pacote entregue às funções decoradas com eventos juntos + estado completo."""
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
    """Daemon assíncrono evdev + UInput com contexto completo, @on_any e @on_combo."""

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
    ) -> None:
        self.name_keywords = tuple(k.lower() for k in name_keywords)
        self.uinput_name = uinput_name
        self.state_file = state_file or (Path.home() / ".local/state/kamvas_daemon_state.json")
        self.notify_enabled = notify_enabled
        self.rescan_interval = rescan_interval

        self.profiles: dict[str, ProfileConfig] = {}
        self.profile_order: list[str] = []
        self.state = PenTelemetry()

        self._any_rules: list[_AnyRule] = []
        self._combo_rules: list[_ComboRule] = []

        self._uinput: UInput | None = None
        self._active_tasks: dict[str, asyncio.Task[None]] = {}

    # ------------------------------------------------------------------
    # Perfis e Modos de Roda
    # ------------------------------------------------------------------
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
            raise KeyError(f"Perfil desconhecido: {name}")
        self.state.active_profile = name
        self._persist_state()
        if announce:
            asyncio.create_task(self.notify("Perfil Kamvas", f"Ativo: {name}"))
        return name

    def cycle_profile(self, announce: bool = True) -> str:
        if not self.profile_order:
            return ""
        cur = self.state.active_profile
        idx = self.profile_order.index(cur) if cur in self.profile_order else -1
        nxt = self.profile_order[(idx + 1) % len(self.profile_order)]
        return self.set_profile(nxt, announce=announce)

    def current_wheel_mode(self, wheel_id: str) -> WheelMode | None:
        prof = self.current_profile
        if not prof or wheel_id not in prof.wheels or not prof.wheels[wheel_id]:
            return None
        modes = prof.wheels[wheel_id]
        idx = self.state.wheel_mode_indices.get(wheel_id, 0) % len(modes)
        return modes[idx]

    def cycle_wheel_mode(self, wheel_id: str, announce: bool = True) -> str:
        prof = self.current_profile
        if not prof or wheel_id not in prof.wheels or not prof.wheels[wheel_id]:
            return ""
        modes = prof.wheels[wheel_id]
        idx = (self.state.wheel_mode_indices.get(wheel_id, 0) + 1) % len(modes)
        self.state.wheel_mode_indices[wheel_id] = idx
        mode_name = modes[idx].name
        self._persist_state()
        if announce:
            asyncio.create_task(self.notify(f"Roda ({wheel_id})", f"[{prof.name}] Modo: {mode_name}"))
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

    # ------------------------------------------------------------------
    # Saída: UInput e Comandos
    # ------------------------------------------------------------------
    def _ensure_uinput(self) -> UInput:
        if self._uinput is None:
            self._uinput = UInput(
                {ecodes.EV_KEY: list(range(1, 249))},
                name=self.uinput_name,
                vendor=0x256C,
                product=0x006E,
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

    async def run_shell(self, cmd: list[str]) -> None:
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await proc.wait()
        except FileNotFoundError as exc:
            print(f"[ERR] Comando não encontrado: {exc}")

    async def notify(self, title: str, body: str) -> None:
        if not self.notify_enabled:
            return
        await self.run_shell(["notify-send", "-t", "900", "-a", "KamvasDaemon", title, body])

    async def execute_binding(self, action: KeyCombo | list[str] | str | None) -> None:
        if action is None:
            return
        if isinstance(action, KeyCombo):
            self.send_combo(action)
        elif isinstance(action, list):
            await self.run_shell(action)
        elif isinstance(action, str):
            await self.run_shell(["sh", "-c", action])

    # ------------------------------------------------------------------
    # Decoradores: @on_any e @on_combo
    # ------------------------------------------------------------------
    def on_any(
        self,
        *,
        on_sync_only: bool = False,
        profile: str | None = None,
    ) -> Callable[[ContextCallback], ContextCallback]:
        """Engatilha em qualquer evento (ou a cada SYN_REPORT se on_sync_only=True)."""
        def decorator(func: ContextCallback) -> ContextCallback:
            self._any_rules.append(_AnyRule(func=func, on_sync_only=on_sync_only, profile=profile))
            return func
        return decorator

    def on_combo(
        self,
        combo: GestureCombo,
    ) -> Callable[[ContextCallback], ContextCallback]:
        """Ponto único de combinação de teclas seguradas, gesto (x,y) e estados."""
        def decorator(func: ContextCallback) -> ContextCallback:
            self._combo_rules.append(_ComboRule(combo=combo, func=func))
            return func
        return decorator

    # ------------------------------------------------------------------
    # Avaliação de Combos e Despacho
    # ------------------------------------------------------------------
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
        if combo.predicate is not None and not combo.predicate(ctx):
            return False
        return True

    async def _invoke_ctx(self, func: ContextCallback, ctx: EventContext) -> None:
        res = func(ctx)
        if asyncio.iscoroutine(res) or isinstance(res, Awaitable):
            await res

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
            if ev.code == ecodes.BTN_TOUCH:
                st.touch = ev.value != 0
                if ev.value == 1:
                    st.anchor_gesture_origin()
            elif ev.value == 1:
                st.active_keys.add(ev.code)
                st.anchor_gesture_origin()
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

        # 1. Decoradores @on_any
        for rule in self._any_rules:
            if rule.profile and rule.profile != self.state.active_profile:
                continue
            if rule.on_sync_only and not is_sync:
                continue
            await self._invoke_ctx(rule.func, ctx)

        # 2. Decoradores @on_combo (combinação de estados, botões e gesto)
        now = ctx.timestamp
        for crule in self._combo_rules:
            matched = self._combo_matches(crule.combo, ctx)
            if matched:
                if not crule.was_matching and (now - crule.last_fired) >= crule.combo.cooldown:
                    crule.last_fired = now
                    crule.was_matching = True
                    # Ancora nova origem após disparar gesto para permitir repetir sem soltar
                    self.state.anchor_gesture_origin()
                    await self._invoke_ctx(crule.func, ctx)
            else:
                crule.was_matching = False

        # 3. Tabela de teclas do perfil ativo (quando não tratado por @on_combo)
        if self.current_profile:
            for ev in ctx.events:
                if ev.type == ecodes.EV_KEY and ev.value == 1 and ev.code != ecodes.BTN_TOUCH:
                    binding = self.current_profile.keys.get(
                        (ev.code, self.state.context)
                    ) or self.current_profile.keys.get(ev.code)
                    if binding is not None:
                        await self.execute_binding(binding)

    # ------------------------------------------------------------------
    # Descoberta e Loop Hot-Plug
    # ------------------------------------------------------------------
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
            print(f"[ATTACH] {path} -> {dev_name}")
            async for event in dev.async_read_loop():
                self._apply_raw_event(event)
                pending_events.append(event)
                if event.type == ecodes.EV_SYN and event.code == ecodes.SYN_REPORT:
                    batch = pending_events
                    pending_events = []
                    await self._dispatch_batch(batch, path, dev_name, is_sync=True)
        except OSError as exc:
            print(f"[DETACH] {path}: {exc}")
        finally:
            if dev is not None:
                dev.close()
            self._active_tasks.pop(path, None)

    async def run(self) -> None:
        self._ensure_uinput()
        print(f"[READY] UInput '{self.uinput_name}' | Perfil inicial: '{self.state.active_profile}'")
        try:
            while True:
                for path in self._discover_matching_paths():
                    if path not in self._active_tasks:
                        self._active_tasks[path] = asyncio.create_task(self._watch_path(path))
                await asyncio.sleep(self.rescan_interval)
        finally:
            for task in list(self._active_tasks.values()):
                task.cancel()
            await asyncio.gather(*self._active_tasks.values(), return_exceptions=True)
            if self._uinput is not None:
                self._uinput.close()
