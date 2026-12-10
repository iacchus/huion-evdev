from __future__ import annotations

from typing import Callable, Union

from .kamvas_config import DirectionalGesturesConfig
from .kamvas_core import EventContext, GestureCombo, KamvasDaemon, KeyCombo

ActionLike = Union[KeyCombo, list[str], str, Callable[[EventContext], None]]


def directional_combo(
    name: str,
    direction: str,
    *,
    held_keys: frozenset[int],
    touch: bool | None = False,
    profile: str | None = None,
    min_delta: float = 120.0,
    orth_tolerance: float = 80.0,
    cooldown: float = 0.4,
) -> GestureCombo:
    """Create a directional GestureCombo relative to gesture origin."""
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
    raise ValueError(f"Invalid gesture direction: {direction!r}")


def register_directional_gestures(
    daemon: KamvasDaemon,
    cfg: DirectionalGesturesConfig,
) -> None:
    """Register all configured directional gestures from TOML config."""
    if not cfg.enabled or not cfg.bindings:
        return

    for direction, action in cfg.bindings.items():
        combo = directional_combo(
            name=f"gesture_{direction}",
            direction=direction,
            held_keys=cfg.held_keys,
            touch=cfg.touch,
            profile=cfg.profile,
            min_delta=cfg.min_delta,
            orth_tolerance=cfg.orth_tolerance,
            cooldown=cfg.cooldown,
        )

        @daemon.on_combo(combo)
        async def _handler(
            ctx: EventContext,
            _action: ActionLike = action,
            _dir: str = direction,
        ) -> None:
            if ctx.daemon.verbose:
                print(f"[GESTURE] {_dir} -> ({ctx.state.gesture_dx}, {ctx.state.gesture_dy})")
            if callable(_action):
                res = _action(ctx)
                if hasattr(res, "__await__"):
                    await res
            else:
                await ctx.daemon.execute_binding(_action)
