
import asyncio
from evdev import ecodes
from kamvas_core import EventContext, GestureCombo, KamvasDaemon, KeyCombo, ProfileConfig, WheelMode

daemon = KamvasDaemon(notify_enabled=True)

daemon.register_profile(
    ProfileConfig(
        name="krita",
        keys={(KamvasDaemon.BTN_MIDDLE, "HOVER"): KeyCombo(ecodes.KEY_P, label="Eyedropper")},
        wheels={
            "wheel1": [
                WheelMode("brush_size", cw=KeyCombo(ecodes.KEY_RIGHTBRACE), ccw=KeyCombo(ecodes.KEY_LEFTBRACE)),
                WheelMode("zoom", cw=KeyCombo(ecodes.KEY_LEFTCTRL, ecodes.KEY_EQUAL), ccw=KeyCombo(ecodes.KEY_LEFTCTRL, ecodes.KEY_MINUS)),
            ]
        },
        wheel_rel_map={ecodes.REL_WHEEL: "wheel1"},
    ),
    default=True,
)


# 1. Ponto único de combinação:
# (a) segurando BTN_STYLUS2 (próximo da ponta)
# (b) gesto para cima (gesture_dy <= -120)
# (c) sem encostar na tela (touch=False)
UPWARD_SWIPE_WHILE_HOLDING_TIP = GestureCombo(
    name="upward_swipe_hover_tip",
    held_keys=frozenset({KamvasDaemon.BTN_NEAR_TIP}),
    touch=False,
    max_dy=-120.0,   # sobe pelo menos 120 unidades (y diminui ao subir)
    max_dx=80.0,     # opcional: mantém movimento relativamente vertical
    min_dx=-80.0,
    cooldown=0.4,
)


@daemon.on_combo(UPWARD_SWIPE_WHILE_HOLDING_TIP)
async def on_upward_swipe_hover_tip(ctx: EventContext) -> None:
    st = ctx.state
    print(
        f"[COMBO] {UPWARD_SWIPE_WHILE_HOLDING_TIP.name} | "
        f"de=({st.origin_x}, {st.origin_y}) para=({st.x}, {st.y}) "
        f"dy={st.gesture_dy} touch={st.touch} keys={st.active_keys}"
    )
    ctx.daemon.cycle_wheel_mode("wheel1", announce=True)


# 2. Decorador universal: dispara em qualquer evento e recebe tudo
@daemon.on_any(on_sync_only=True)
async def on_every_frame(ctx: EventContext) -> None:
    st = ctx.state
    if st.active_keys or st.touch:
        ev_names = [f"{ecodes.EV.get(e.type, e.type)}:{e.code}={e.value}" for e in ctx.events]
        print(
            f"[ANY] n_events={len(ctx.events)} touch={st.touch} "
            f"pos=({st.x},{st.y}) g_delta=({st.gesture_dx},{st.gesture_dy}) "
            f"p={st.pressure_ratio:.2f} tilt=({st.tilt_x},{st.tilt_y}) | {ev_names[:4]}"
        )


if __name__ == "__main__":
    asyncio.run(daemon.run())
