from evdev import ecodes
from kamvas_core import EventContext, GestureCombo, KamvasDaemon, KeyCombo


def register_handlers(daemon: KamvasDaemon) -> None:
    # Botão de cima da caneta (BTN_STYLUS3) alterna perfil
    @daemon.on_combo(GestureCombo(name="top_button_cycle_profile", held_keys=frozenset({KamvasDaemon.BTN_TOP})))
    async def on_top_button(ctx: EventContext) -> None:
        new_profile = ctx.daemon.cycle_profile(announce=True)
        print(f"[PROFILE] Ativo: {new_profile}")

    # Botão próximo da ponta (BTN_STYLUS2) no ar (touch=False) alterna modo da roda 1
    @daemon.on_combo(
        GestureCombo(
            name="tip_hover_cycle_wheel1",
            held_keys=frozenset({KamvasDaemon.BTN_NEAR_TIP}),
            touch=False,
            max_distance=25.0,
        )
    )
    async def on_tip_hover_tap(ctx: EventContext) -> None:
        mode = ctx.daemon.cycle_wheel_mode("wheel1", announce=True)
        print(f"[WHEEL1] Modo: {mode}")

    # Botão próximo da ponta (BTN_STYLUS2) encostando (touch=True) dispara Undo
    @daemon.on_combo(
        GestureCombo(
            name="tip_touch_undo",
            held_keys=frozenset({KamvasDaemon.BTN_NEAR_TIP}),
            touch=True,
            max_distance=25.0,
        )
    )
    async def on_tip_touch_tap(ctx: EventContext) -> None:
        ctx.daemon.send_combo(KeyCombo(ecodes.KEY_LEFTCTRL, ecodes.KEY_Z, label="Undo"))
        print("[ACTION] Undo via BTN_STYLUS2 + TOUCH")

    # Pressão alta com histerese
    @daemon.on_combo(
        GestureCombo(
            name="high_pressure_peak",
            profile="krita_sketch",
            predicate=lambda c: c.state.pressure_ratio >= 0.88,
            cooldown=0.6,
        )
    )
    async def on_high_pressure(ctx: EventContext) -> None:
        print(f"[PRESSURE] {ctx.state.pressure_ratio * 100:.1f}% em ({ctx.state.x}, {ctx.state.y})")

    # Inclinação forte (tilt) com histerese
    @daemon.on_combo(
        GestureCombo(
            name="steep_tilt_peak",
            profile="krita_sketch",
            predicate=lambda c: c.state.tilt_magnitude >= 34.0,
            cooldown=0.6,
        )
    )
    async def on_high_tilt(ctx: EventContext) -> None:
        st = ctx.state
        print(f"[TILT] mag={st.tilt_magnitude:.1f} (tx={st.tilt_x}, ty={st.tilt_y})")

    # Decorador universal: recebe todos os eventos do batch e o estado completo
    @daemon.on_any(on_sync_only=True)
    async def on_every_sync(ctx: EventContext) -> None:
        st = ctx.state
        if st.active_keys or st.touch:
            ev_summary = [f"{ecodes.EV.get(e.type, e.type)}:{e.code}={e.value}" for e in ctx.events]
            print(
                f"[ANY] n={len(ctx.events)} touch={st.touch} pos=({st.x},{st.y}) "
                f"g=({st.gesture_dx},{st.gesture_dy}) p={st.pressure_ratio:.2f} "
                f"tilt=({st.tilt_x},{st.tilt_y}) | {ev_summary[:4]}"
            )
