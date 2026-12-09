#!/usr/bin/env python3

from __future__ import annotations

import asyncio
import json
import math
#  from dataclasses import dataclass, field
#  from pathlib import Path
#  from typing import Awaitable, Callable, Union

#  import evdev
#  from evdev import InputDevice, UInput, ecodes, list_devices

from kamvas_core import KamvasDaemon
from kamvas_handlers import register_handlers
from kamvas_profiles import PROFILE_ORDER, PROFILES

#  HandlerReturn = Union[None, Awaitable[None]]
#  EventCallback = Callable[..., HandlerReturn]

#  @dataclass(frozen=True)
#  class KeyCombo:
#      """Representa uma tecla única ou combinação (ex.: [KEY_LEFTCTRL, KEY_Z])."""
#      codes: tuple[int, ...]
#      label: str = ""
#
#      def __init__(self, *codes: int, label: str = "") -> None:
#          object.__setattr__(self, "codes", tuple(codes))
#          object.__setattr__(self, "label", label)
#
#
#  @dataclass
#  class WheelMode:
#      """Define o comportamento de uma roda (CW / CCW) dentro de um modo."""
#      name: str
#      cw: KeyCombo | str | None = None
#      ccw: KeyCombo | str | None = None
#
#
#  @dataclass
#  class ProfileConfig:
#      """Perfil declarativo baseado em dicts e lists."""
#      name: str
#      # Mapa: key_code -> KeyCombo | list[str] (comando) | None
#      # Pode usar chave (code, "TOUCH") ou (code, "HOVER") ou apenas code
#      keys: dict[int | tuple[int, str], KeyCombo | list[str]] = field(default_factory=dict)
#      # Mapa: wheel_id ("wheel1", "wheel2") -> lista de WheelMode
#      wheels: dict[str, list[WheelMode]] = field(default_factory=dict)
#      # Mapa: rel_code (ex.: REL_WHEEL, REL_HWHEEL) -> wheel_id ("wheel1", "wheel2")
#      wheel_rel_map: dict[int, str] = field(default_factory=dict)


#  @dataclass
#  class PenTelemetry:
#      """Estado em tempo real da caneta e dos botões."""
#      x: int = 0
#      y: int = 0
#      pressure_raw: int = 0
#      pressure_max: int = 8192
#      tilt_x: int = 0
#      tilt_y: int = 0
#      touch: bool = False
#      active_keys: set[int] = field(default_factory=set)
#      active_profile: str = ""
#      wheel_mode_indices: dict[str, int] = field(default_factory=dict)
#
#      @property
#      def pressure_ratio(self) -> float:
#          if self.pressure_max <= 0:
#              return 0.0
#          return max(0.0, min(1.0, self.pressure_raw / self.pressure_max))
#
#      @property
#      def tilt_magnitude(self) -> float:
#          return math.hypot(float(self.tilt_x), float(self.tilt_y))
#
#      @property
#      def context(self) -> str:
#          return "TOUCH" if self.touch else "HOVER"


#  @dataclass
#  class _KeyRule:
#      code: int
#      value: int
#      context: str | None
#      profile: str | None
#      func: EventCallback
#
#
#  @dataclass
#  class _WheelRule:
#      wheel_id: str | None
#      mode: str | None
#      profile: str | None
#      func: EventCallback
#
#
#  @dataclass
#  class _ThresholdRule:
#      threshold: float
#      reset_below: float
#      profile: str | None
#      func: EventCallback
#      armed: bool = True


def build_daemon() -> KamvasDaemon:
    daemon = KamvasDaemon(notify_enabled=True)
    for name in PROFILE_ORDER:
        daemon.register_profile(PROFILES[name], default=(name == PROFILE_ORDER[0]))
    register_handlers(daemon)
    return daemon


if __name__ == "__main__":
    try:
        asyncio.run(build_daemon().run())
    except KeyboardInterrupt:
        print("\nDaemon stopped.")

