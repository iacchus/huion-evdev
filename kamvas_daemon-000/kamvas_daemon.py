#!/usr/bin/env python3

from __future__ import annotations

import asyncio
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable, Union

import evdev
from evdev import InputDevice, UInput, ecodes, list_devices

HandlerReturn = Union[None, Awaitable[None]]
EventCallback = Callable[..., HandlerReturn]


@dataclass(frozen=True)
class KeyCombo:
    """Representa uma tecla única ou combinação (ex.: [KEY_LEFTCTRL, KEY_Z])."""
    codes: tuple[int, ...]
    label: str = ""

    def __init__(self, *codes: int, label: str = "") -> None:
        object.__setattr__(self, "codes", tuple(codes))
        object.__setattr__(self, "label", label)


@dataclass
class WheelMode:
    """Define o comportamento de uma roda (CW / CCW) dentro de um modo."""
    name: str
    cw: KeyCombo | str | None = None
    ccw: KeyCombo | str | None = None


@dataclass
class ProfileConfig:
    """Perfil declarativo baseado em dicts e lists."""
    name: str
    # Mapa: key_code -> KeyCombo | list[str] (comando) | None
    # Pode usar chave (code, "TOUCH") ou (code, "HOVER") ou apenas code
    keys: dict[int | tuple[int, str], KeyCombo | list[str]] = field(default_factory=dict)
    # Mapa: wheel_id ("wheel1", "wheel2") -> lista de WheelMode
    wheels: dict[str, list[WheelMode]] = field(default_factory=dict)
    # Mapa: rel_code (ex.: REL_WHEEL, REL_HWHEEL) -> wheel_id ("wheel1", "wheel2")
    wheel_rel_map: dict[int, str] = field(default_factory=dict)


@dataclass
class PenTelemetry:
    """Estado em tempo real da caneta e dos botões."""
    x: int = 0
    y: int = 0
    pressure_raw: int = 0
    pressure_max: int = 8192
    tilt_x: int = 0
    tilt_y: int = 0
    touch: bool = False
    active_keys: set[int] = field(default_factory=set)
    active_profile: str = ""
    wheel_mode_indices: dict[str, int] = field(default_factory=dict)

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


@dataclass
class _KeyRule:
    code: int
    value: int
    context: str | None
    profile: str | None
    func: EventCallback


@dataclass
class _WheelRule:
    wheel_id: str | None
    mode: str | None
    profile: str | None
    func: EventCallback


@dataclass
class _ThresholdRule:
    threshold: float
    reset_below: float
    profile: str | None
    func: EventCallback
    armed: bool = True


class KamvasDaemon:
    """Daemon assíncrono com UInput, perfis dinâmicos e decoradores de eventos."""

    # Mapeamento real da caneta Huion Kamvas 13 (Gen 3)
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

        self._key_rules: list[_KeyRule] = []
        self._wheel_rules: list[_WheelRule] = []
        self._pressure_rules: list[_ThresholdRule] = []
        self._tilt_rules: list[_ThresholdRule] = []
        self._sync_rules: list[tuple[str | None, EventCallback]] = []

        self._uinput: UInput | None = None
        self._active_tasks: dict[str, asyncio.Task[None]] = {}

    # ------------------------------------------------------------------
    # Gerenciamento de Perfis e Modos de Roda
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
            asyncio.create_task(
                self.notify(f"Roda ({wheel_id})", f"[{prof.name}] Modo: {mode_name}")
            )
        return mode_name

    def _persist_state(self) -> None:
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            prof = self.current_profile
            wheel_names = {}
            if prof:
                for w_id in prof.wheels:
                    wm = self.current_wheel_mode(w_id)
                    if wm:
                        wheel_names[w_id] = wm.name
            payload = {
                "profile": self.state.active_profile,
                "wheel_indices": self.state.wheel_mode_indices,
                "wheel_modes": wheel_names,
            }
            self.state_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except OSError:
            pass

    # ------------------------------------------------------------------
    # Emissão de Teclas via UInput e Comandos
    # ------------------------------------------------------------------
    def _ensure_uinput(self) -> UInput:
        if self._uinput is None:
            # Habilita todas as teclas padrão de teclado (1..248) para combos arbitrários
            all_keys = list(range(1, 249))
            self._uinput = UInput(
                {ecodes.EV_KEY: all_keys},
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
    # Decoradores Públicos
    # ------------------------------------------------------------------
    def on_key(
        self,
        code: int,
        *,
        value: int = 1,
        context: str | None = None,
        profile: str | None = None,
    ) -> Callable[[EventCallback], EventCallback]:
        """Decora função disparada por botão/tecla (context='TOUCH'|'HOVER'|None)."""
        def decorator(func: EventCallback) -> EventCallback:
            self._key_rules.append(
                _KeyRule(
                    code=code,
                    value=value,
                    context=context.upper() if context else None,
                    profile=profile,
                    func=func,
                )
            )
            return func
        return decorator

    def on_wheel(
        self,
        wheel_id: str | None = None,
        *,
        mode: str | None = None,
        profile: str | None = None,
    ) -> Callable[[EventCallback], EventCallback]:
        """Decora função disparada ao girar uma roda (recebe daemon, wheel_id, delta)."""
        def decorator(func: EventCallback) -> EventCallback:
            self._wheel_rules.append(
                _WheelRule(wheel_id=wheel_id, mode=mode, profile=profile, func=func)
            )
            return func
        return decorator

    def on_pressure(
        self,
        threshold: float = 0.75,
        *,
        reset_below: float = 0.40,
        profile: str | None = None,
    ) -> Callable[[EventCallback], EventCallback]:
        """Decora função disparada com histerese ao cruzar limiar de pressão."""
        def decorator(func: EventCallback) -> EventCallback:
            self._pressure_rules.append(
                _ThresholdRule(
                    threshold=threshold,
                    reset_below=reset_below,
                    profile=profile,
                    func=func,
                )
            )
            return func
        return decorator

    def on_tilt(
        self,
        threshold: float = 28.0,
        *,
        reset_below: float = 16.0,
        profile: str | None = None,
    ) -> Callable[[EventCallback], EventCallback]:
        """Decora função disparada com histerese ao cruzar limiar de tilt."""
        def decorator(func: EventCallback) -> EventCallback:
            self._tilt_rules.append(
                _ThresholdRule(
                    threshold=threshold,
                    reset_below=reset_below,
                    profile=profile,
                    func=func,
                )
            )
            return func
        return decorator

    def on_sync(self, *, profile: str | None = None) -> Callable[[EventCallback], EventCallback]:
        """Decora função chamada a cada SYN_REPORT (para lógica contínua)."""
        def decorator(func: EventCallback) -> EventCallback:
            self._sync_rules.append((profile, func))
            return func
        return decorator

    # ------------------------------------------------------------------
    # Despacho de Eventos
    # ------------------------------------------------------------------
    async def _invoke(self, func: EventCallback, *args: object) -> None:
        res = func(self, *args)
        if asyncio.iscoroutine(res) or isinstance(res, Awaitable):
            await res

    async def _handle_key(self, code: int, value: int) -> None:
        if code == ecodes.BTN_TOUCH:
            self.state.touch = value != 0
            return

        if value == 1:
            self.state.active_keys.add(code)
        elif value == 0:
            self.state.active_keys.discard(code)

        # 1. Executa decoradores @daemon.on_key compatíveis
        matched_decorator = False
        for rule in self._key_rules:
            if rule.code != code or rule.value != value:
                continue
            if rule.profile and rule.profile != self.state.active_profile:
                continue
            if rule.context and rule.context != self.state.context:
                continue
            matched_decorator = True
            await self._invoke(rule.func, code, value)

        # 2. Se não foi tratado por decorador e value == 1, consulta tabela do perfil
        if not matched_decorator and value == 1 and self.current_profile:
            prof = self.current_profile
            binding = prof.keys.get((code, self.state.context)) or prof.keys.get(code)
            if binding is not None:
                await self.execute_binding(binding)

    async def _handle_rel(self, code: int, value: int) -> None:
        prof = self.current_profile
        wheel_id = prof.wheel_rel_map.get(code, "wheel1") if prof else "wheel1"
        active_mode = self.current_wheel_mode(wheel_id)
        mode_name = active_mode.name if active_mode else None

        # 1. Executa decoradores @daemon.on_wheel compatíveis
        matched_decorator = False
        for rule in self._wheel_rules:
            if rule.profile and rule.profile != self.state.active_profile:
                continue
            if rule.wheel_id and rule.wheel_id != wheel_id:
                continue
            if rule.mode and rule.mode != mode_name:
                continue
            matched_decorator = True
            await self._invoke(rule.func, wheel_id, value)

        # 2. Se não foi sobrescrito por decorador, executa ação CW/CCW do WheelMode
        if not matched_decorator and active_mode:
            action = active_mode.cw if value > 0 else active_mode.ccw
            await self.execute_binding(action)

    async def _handle_sync(self) -> None:
        p = self.state.pressure_ratio
        for rule in self._pressure_rules:
            if rule.profile and rule.profile != self.state.active_profile:
                continue
            if rule.armed and p >= rule.threshold:
                rule.armed = False
                await self._invoke(rule.func, p)
            elif not rule.armed and p <= rule.reset_below:
                rule.armed = True

        mag = self.state.tilt_magnitude
        for rule in self._tilt_rules:
            if rule.profile and rule.profile != self.state.active_profile:
                continue
            if rule.armed and mag >= rule.threshold:
                rule.armed = False
                await self._invoke(rule.func, mag, self.state.tilt_x, self.state.tilt_y)
            elif not rule.armed and mag <= rule.reset_below:
                rule.armed = True

        for prof_filter, func in self._sync_rules:
            if prof_filter and prof_filter != self.state.active_profile:
                continue
            await self._invoke(func)

    # ------------------------------------------------------------------
    # Descoberta e Loop de Leitura Hot-Plug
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
                has_caps = (ecodes.EV_KEY in caps) or (ecodes.EV_ABS in caps) or (ecodes.EV_REL in caps)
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
        try:
            dev = InputDevice(path)
            print(f"[ATTACH] {path} -> {dev.name}")
            async for event in dev.async_read_loop():
                if event.type == ecodes.EV_ABS:
                    if event.code == ecodes.ABS_X:
                        self.state.x = event.value
                    elif event.code == ecodes.ABS_Y:
                        self.state.y = event.value
                    elif event.code == ecodes.ABS_PRESSURE:
                        self.state.pressure_raw = event.value
                    elif event.code == ecodes.ABS_TILT_X:
                        self.state.tilt_x = event.value
                    elif event.code == ecodes.ABS_TILT_Y:
                        self.state.tilt_y = event.value
                elif event.type == ecodes.EV_KEY:
                    await self._handle_key(event.code, event.value)
                elif event.type == ecodes.EV_REL:
                    await self._handle_rel(event.code, event.value)
                elif event.type == ecodes.EV_SYN and event.code == ecodes.SYN_REPORT:
                    await self._handle_sync()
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
