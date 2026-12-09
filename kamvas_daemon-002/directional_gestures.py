from __future__ import annotations

from typing import Callable, Union
from evdev import ecodes
from kamvas_core import EventContext, GestureCombo, KamvasDaemon, KeyCombo

ActionLike = Union[KeyCombo, list[str], str, Callable[[EventContext], None]]


def directional_combo(
    name: str,
    direction: str,
    *,
    held_keys: frozenset[int] = frozenset({KamvasDaemon.BTN_NEAR_TIP}),
    touch: bool | None = False,
    profile: str | None = None,
    min_delta: float = 120.0,
    orth_tolerance: float = 80.0,
    cooldown: float = 0.4,
) -> GestureCombo:
    """Gera um GestureCombo para gestos em 4 direções a partir da origem."""
    d = direction.lower()
    if d == "up":
        return GestureCombo(
            name=name,
            held_keys=held_keys,
            touch=touch,
            profile=profile,
            max_dy=-abs(min_delta),
            min_dx=-abs(orth_tolerance),
            max_dx=abs(orth_tolerance),
            cooldown=cooldown,
        )
    if d == "down":
        return GestureCombo(
            name=name,
            held_keys=held_keys,
            touch=touch,
            profile=profile,
            min_dy=abs(min_delta),
            min_dx=-abs(orth_tolerance),
            max_dx=abs(orth_tolerance),
            cooldown=cooldown,
        )
    if d == "left":
        return GestureCombo(
            name=name,
            held_keys=held_keys,
            touch=touch,
            profile=profile,
            max_dx=-abs(min_delta),
            min_dy=-abs(orth_tolerance),
            max_dy=abs(orth_tolerance),
            cooldown=cooldown,
        )
    if d == "right":
        return GestureCombo(
            name=name,
            held_keys=held_keys,
            touch=touch,
            profile=profile,
            min_dx=abs(min_delta),
            min_dy=-abs(orth_tolerance),
            max_dy=abs(orth_tolerance),
            cooldown=cooldown,
        )
    raise ValueError(f"Direção inválida: {direction!r}")


DIRECTIONAL_BINDINGS: dict[str, ActionLike] = {
    "up": KeyCombo(ecodes.KEY_LEFTCTRL, ecodes.KEY_Z, label="Undo"),
    "down": KeyCombo(ecodes.KEY_LEFTCTRL, ecodes.KEY_LEFTSHIFT, ecodes.KEY_Z, label="Redo"),
    "left": lambda ctx: ctx.daemon.cycle_wheel_mode("wheel1", announce=True),
    "right": lambda ctx: ctx.daemon.cycle_profile(announce=True),
}


def register_directional_gestures(
    daemon: KamvasDaemon,
    bindings: dict[str, ActionLike] = DIRECTIONAL_BINDINGS,
    *,
    held_keys: frozenset[int] = frozenset({KamvasDaemon.BTN_NEAR_TIP}),
    touch: bool | None = False,
    profile: str | None = None,
    min_delta: float = 120.0,
    orth_tolerance: float = 80.0,
    cooldown: float = 0.4,
) -> None:
    """Registra todos os gestos da tabela em uma única passagem."""
    for direction, action in bindings.items():
        combo = directional_combo(
            name=f"stylus2_{direction}",
            direction=direction,
            held_keys=held_keys,
            touch=touch,
            profile=profile,
            min_delta=min_delta,
            orth_tolerance=orth_tolerance,
            cooldown=cooldown,
        )

        @daemon.on_combo(combo)
        async def _handler(
            ctx: EventContext,
            _action: ActionLike = action,
            _dir: str = direction,
        ) -> None:
            print(f"[GESTURE] {_dir} -> ({ctx.state.gesture_dx}, {ctx.state.gesture_dy})")
            if callable(_action):
                res = _action(ctx)
                if hasattr(res, "__await__"):
                    await res
            else:
                await ctx.daemon.execute_binding(_action)
