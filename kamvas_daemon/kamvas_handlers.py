from __future__ import annotations

import socket

from evdev import InputDevice, ecodes

from .kamvas_config import DaemonAppConfig
from .kamvas_core import EventContext, GestureCombo, KamvasDaemon, KeyCombo

STROKE_SOCK = "/tmp/kamvas_stroke.sock"

_CODE_NAME_FALLBACK: dict[int, str] = {
    ecodes.BTN_STYLUS: "BTN_STYLUS",
    ecodes.BTN_STYLUS2: "BTN_STYLUS2",
    0x14B: "BTN_STYLUS3",
    ecodes.BTN_LEFT: "BTN_LEFT",
    ecodes.BTN_RIGHT: "BTN_RIGHT",
}


def _code_to_name(code: int) -> str:
    if code in _CODE_NAME_FALLBACK:
        return _CODE_NAME_FALLBACK[code]
    raw = ecodes.BTN.get(code)
    if isinstance(raw, list) and raw:
        return str(raw[0])
    if isinstance(raw, str):
        return raw
    return f"BTN_{code}"


def _send_stroke_msg(msg: str) -> None:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(msg.encode("utf-8"), STROKE_SOCK)
    except OSError:
        pass


def register_handlers(
    daemon: KamvasDaemon,
    cfg: DaemonAppConfig,
    gesture_buttons: frozenset[int] | None = None,
    *,
    pointer_scope: str = "",
    tablet_output: str = "",
) -> None:
    btns = cfg.pen_buttons
    thr = cfg.thresholds
    stroke_buttons = gesture_buttons if gesture_buttons else frozenset({btns.middle})

    # Top stylus button (BTN_STYLUS3) cycles active profile
    @daemon.on_combo(GestureCombo(name="top_button_cycle_profile", held_keys=frozenset({btns.top})))
    async def on_top_button(ctx: EventContext) -> None:
        new_profile = ctx.daemon.cycle_profile(announce=True)
        if ctx.daemon.verbose:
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
        if ctx.daemon.verbose:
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
        if ctx.daemon.verbose:
            print("[ACTION] Undo via BTN_STYLUS2 + TOUCH")

    # High pressure peak trigger (matches Krita or legacy krita_sketch)
    @daemon.on_combo(
        GestureCombo(
            name="high_pressure_peak",
            predicate=lambda c: (
                c.state.active_profile.casefold() in ("krita", "krita_sketch")
                and c.state.pressure_ratio >= thr.pressure_peak_ratio
            ),
            cooldown=thr.pressure_cooldown,
        )
    )
    async def on_high_pressure(ctx: EventContext) -> None:
        if ctx.daemon.verbose:
            print(f"[PRESSURE] {ctx.state.pressure_ratio * 100:.1f}% at ({ctx.state.x}, {ctx.state.y})")

    # Steep tilt trigger (matches Krita or legacy krita_sketch)
    @daemon.on_combo(
        GestureCombo(
            name="steep_tilt_peak",
            predicate=lambda c: (
                c.state.active_profile.casefold() in ("krita", "krita_sketch")
                and c.state.tilt_magnitude >= thr.tilt_peak_magnitude
            ),
            cooldown=thr.tilt_cooldown,
        )
    )
    async def on_high_tilt(ctx: EventContext) -> None:
        st = ctx.state
        if ctx.daemon.verbose:
            print(f"[TILT] mag={st.tilt_magnitude:.1f} (tx={st.tilt_x}, ty={st.tilt_y})")

    # Universal observer for debugging live telemetry and batched events
    if cfg.debug.verbose and cfg.debug.log_sync_events:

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

    _was_drawing = False
    _active_btn_name = ""
    _abs_bounds_cache: dict[str, tuple[int, int, int, int]] = {}

    def _get_device_abs_bounds(device_path: str) -> tuple[int, int, int, int] | None:
        if not device_path:
            return None
        cached = _abs_bounds_cache.get(device_path)
        if cached is not None:
            return cached
        try:
            dev = InputDevice(device_path)
            try:
                ax = dev.absinfo(ecodes.ABS_X)
                ay = dev.absinfo(ecodes.ABS_Y)
            finally:
                dev.close()
            if ax is not None and ay is not None and ax.max > ax.min and ay.max > ay.min:
                bounds = (int(ax.min), int(ax.max), int(ay.min), int(ay.max))
                _abs_bounds_cache[device_path] = bounds
                return bounds
        except OSError:
            pass
        return None

    @daemon.on_any(on_sync_only=True)
    async def forward_stroke_points(ctx: EventContext) -> None:
        nonlocal _was_drawing, _active_btn_name
        st = ctx.state

        left_proximity = any(
            ev.type == ecodes.EV_KEY and ev.code == ecodes.BTN_TOOL_PEN and ev.value == 0
            for ev in ctx.events
        )
        if left_proximity:
            st.touch = False
            for btn_code in stroke_buttons:
                st.active_keys.discard(btn_code)

        held_stroke_btns = sorted(st.active_keys & stroke_buttons)
        drawing_now = bool(held_stroke_btns) and st.touch and (not left_proximity)

        if drawing_now and not _was_drawing:
            _was_drawing = True
            _active_btn_name = _code_to_name(held_stroke_btns[0])
            meta_parts: list[str] = []
            bounds = _get_device_abs_bounds(ctx.device_path)
            if bounds is not None:
                min_x, max_x, min_y, max_y = bounds
                meta_parts.append(f"abs={min_x},{max_x},{min_y},{max_y}")
            if pointer_scope:
                meta_parts.append(f"scope={pointer_scope}")
            if tablet_output:
                meta_parts.append(f"output={tablet_output}")
            if meta_parts:
                _send_stroke_msg("META:" + "|".join(meta_parts))
            _send_stroke_msg(f"START:{st.active_profile}@{_active_btn_name}:{st.x},{st.y}")
        elif drawing_now and _was_drawing:
            _send_stroke_msg(f"PT:{st.x},{st.y}")
        elif not drawing_now and _was_drawing:
            _was_drawing = False
            btn_suffix = f"@{_active_btn_name}" if _active_btn_name else ""
            _active_btn_name = ""
            _send_stroke_msg(f"END:{st.active_profile}{btn_suffix}")
