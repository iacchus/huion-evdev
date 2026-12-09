from evdev import ecodes
from kamvas_config import DaemonAppConfig
from kamvas_core import EventContext, GestureCombo, KamvasDaemon, KeyCombo


def register_handlers(daemon: KamvasDaemon, cfg: DaemonAppConfig) -> None:
    btns = cfg.pen_buttons
    thr = cfg.thresholds

    # Top stylus button (BTN_STYLUS3) cycles active profile
    @daemon.on_combo(GestureCombo(name="top_button_cycle_profile", held_keys=frozenset({btns.top})))
    async def on_top_button(ctx: EventContext) -> None:
        new_profile = ctx.daemon.cycle_profile(announce=True)
        print(f"[PROFILE] Active: {new_profile}")

    # Tip-near stylus button (BTN_STYLUS2) in HOVER cycles wheel1 mode
    @daemon.on_combo(
        GestureCombo(
            name="tip_hover_cycle_wheel1",
            held_keys=frozenset({btns.near_tip}),
            touch=False,
            max_distance=thr.tip_tap_max_distance,
        )
    )
    async def on_tip_hover_tap(ctx: EventContext) -> None:
        mode = ctx.daemon.cycle_wheel_mode("wheel1", announce=True)
        print(f"[WHEEL1] Mode: {mode}")

    # Tip-near stylus button (BTN_STYLUS2) in TOUCH sends Undo
    @daemon.on_combo(
        GestureCombo(
            name="tip_touch_undo",
            held_keys=frozenset({btns.near_tip}),
            touch=True,
            max_distance=thr.tip_tap_max_distance,
        )
    )
    async def on_tip_touch_tap(ctx: EventContext) -> None:
        ctx.daemon.send_combo(KeyCombo(ecodes.KEY_LEFTCTRL, ecodes.KEY_Z, label="Undo"))
        print("[ACTION] Undo via BTN_STYLUS2 + TOUCH")

    # High pressure peak trigger
    @daemon.on_combo(
        GestureCombo(
            name="high_pressure_peak",
            profile="krita_sketch",
            predicate=lambda c: c.state.pressure_ratio >= thr.pressure_peak_ratio,
            cooldown=thr.pressure_cooldown,
        )
    )
    async def on_high_pressure(ctx: EventContext) -> None:
        print(f"[PRESSURE] {ctx.state.pressure_ratio * 100:.1f}% at ({ctx.state.x}, {ctx.state.y})")

    # Steep tilt trigger
    @daemon.on_combo(
        GestureCombo(
            name="steep_tilt_peak",
            profile="krita_sketch",
            predicate=lambda c: c.state.tilt_magnitude >= thr.tilt_peak_magnitude,
            cooldown=thr.tilt_cooldown,
        )
    )
    async def on_high_tilt(ctx: EventContext) -> None:
        st = ctx.state
        print(f"[TILT] mag={st.tilt_magnitude:.1f} (tx={st.tilt_x}, ty={st.tilt_y})")

    # Universal observer for debugging live telemetry and batched events
    if cfg.debug.log_sync_events:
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

    #  _was_drawing = False
    #
    #  @daemon.on_any(on_sync_only=True)
    #  async def forward_stroke_points(ctx: EventContext) -> None:
    #      nonlocal _was_drawing
    #      st = ctx.state
    #      drawing_now = (btns.near_tip in st.active_keys) and (not st.touch)
    #
    #      if drawing_now and not _was_drawing:
    #          _was_drawing = True
    #          _send_stroke_msg(f"START:{st.active_profile}:{st.x},{st.y}")
    #      elif drawing_now and _was_drawing:
    #          _send_stroke_msg(f"PT:{st.x},{st.y}")
    #      elif not drawing_now and _was_drawing:
    #          _was_drawing = False
    #          _send_stroke_msg(f"END:{st.active_profile}")

    #  # alteração tocando
    #  _was_drawing = False
    #
    #  @daemon.on_any(on_sync_only=True)
    #  async def forward_stroke_points(ctx: EventContext) -> None:
    #      nonlocal _was_drawing
    #      st = ctx.state
    #      # Inicia e mantém o traço enquanto o botão escolhido estiver segurado E a ponta tocar a tela
    #      drawing_now = (btns.near_tip in st.active_keys) and st.touch
    #
    #      if drawing_now and not _was_drawing:
    #          _was_drawing = True
    #          _send_stroke_msg(f"START:{st.active_profile}:{st.x},{st.y}")
    #      elif drawing_now and _was_drawing:
    #          _send_stroke_msg(f"PT:{st.x},{st.y}")
    #      elif not drawing_now and _was_drawing:
    #          _was_drawing = False
    #          _send_stroke_msg(f"END:{st.active_profile}")

    # alteração tocando + alteração de botão (os nomes dos botões estão em
    #                                         `kamvas_daemon.py`)

    _was_drawing = False

    @daemon.on_any(on_sync_only=True)
    async def forward_stroke_points(ctx: EventContext) -> None:
        nonlocal _was_drawing
        st = ctx.state
        # Inicia e mantém o traço enquanto o botão escolhido estiver segurado E a ponta tocar a tela
        #  drawing_now = (btns.near_tip in st.active_keys) and st.touch
        drawing_now = (btns.middle in st.active_keys) and st.touch

        if drawing_now and not _was_drawing:
            _was_drawing = True
            _send_stroke_msg(f"START:{st.active_profile}:{st.x},{st.y}")
        elif drawing_now and _was_drawing:
            _send_stroke_msg(f"PT:{st.x},{st.y}")
        elif not drawing_now and _was_drawing:
            _was_drawing = False
            _send_stroke_msg(f"END:{st.active_profile}")

import socket

STROKE_SOCK = "/tmp/kamvas_stroke.sock"


def _send_stroke_msg(msg: str) -> None:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(msg.encode("utf-8"), STROKE_SOCK)
    except OSError:
        pass
