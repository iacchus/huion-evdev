#!/usr/bin/env python3

import asyncio
from evdev import ecodes
from kamvas_daemon import KamvasDaemon, KeyCombo, ProfileConfig, WheelMode

daemon = KamvasDaemon(
    notify_enabled=True,
)

# ----------------------------------------------------------------------
# 1. Perfis Declarativos (basta adicionar itens aos dicts e lists)
# ----------------------------------------------------------------------
PROFILE_KRITA_SKETCH = ProfileConfig(
    name="krita_sketch",
    keys={
        # Botão do meio (BTN_STYLUS): no ar = Eyedropper (P), encostando = Eraser (E)
        (KamvasDaemon.BTN_MIDDLE, "HOVER"): KeyCombo(ecodes.KEY_P, label="Eyedropper"),
        (KamvasDaemon.BTN_MIDDLE, "TOUCH"): KeyCombo(ecodes.KEY_E, label="Eraser Toggle"),
        # Teclas físicas da mesa (ajuste os KEY_* conforme o seu OTD / evdev)
        ecodes.KEY_F13: KeyCombo(ecodes.KEY_LEFTCTRL, ecodes.KEY_Z, label="Undo"),
        ecodes.KEY_F14: KeyCombo(ecodes.KEY_LEFTCTRL, ecodes.KEY_LEFTSHIFT, ecodes.KEY_Z, label="Redo"),
        ecodes.KEY_F15: KeyCombo(ecodes.KEY_B, label="Brush Tool"),
        ecodes.KEY_F16: KeyCombo(ecodes.KEY_M, label="Mirror Canvas"),
    },
    wheels={
        "wheel1": [
            WheelMode("brush_size", cw=KeyCombo(ecodes.KEY_RIGHTBRACE), ccw=KeyCombo(ecodes.KEY_LEFTBRACE)),
            WheelMode("zoom", cw=KeyCombo(ecodes.KEY_LEFTCTRL, ecodes.KEY_EQUAL), ccw=KeyCombo(ecodes.KEY_LEFTCTRL, ecodes.KEY_MINUS)),
            WheelMode("rotate", cw=KeyCombo(ecodes.KEY_5), ccw=KeyCombo(ecodes.KEY_4)),
        ],
        "wheel2": [
            WheelMode("zoom", cw=KeyCombo(ecodes.KEY_LEFTCTRL, ecodes.KEY_EQUAL), ccw=KeyCombo(ecodes.KEY_LEFTCTRL, ecodes.KEY_MINUS)),
            WheelMode("opacity", cw=KeyCombo(ecodes.KEY_O), ccw=KeyCombo(ecodes.KEY_I)),
        ],
    },
    wheel_rel_map={
        ecodes.REL_WHEEL: "wheel1",
        ecodes.REL_HWHEEL: "wheel2",
    },
)

PROFILE_DESKTOP = ProfileConfig(
    name="desktop_nav",
    keys={
        KamvasDaemon.BTN_MIDDLE: KeyCombo(ecodes.KEY_LEFTCTRL, ecodes.KEY_W, label="Close Tab"),
    },
    wheels={
        "wheel1": [
            WheelMode("scroll_v", cw=KeyCombo(ecodes.KEY_DOWN), ccw=KeyCombo(ecodes.KEY_UP)),
            WheelMode("workspace", cw=["swaymsg", "workspace", "next_on_output"], ccw=["swaymsg", "workspace", "prev_on_output"]),
        ],
    },
    wheel_rel_map={
        ecodes.REL_WHEEL: "wheel1",
    },
)

daemon.register_profile(PROFILE_KRITA_SKETCH, default=True)
daemon.register_profile(PROFILE_DESKTOP)


# ----------------------------------------------------------------------
# 2. Funções Decoradas por Eventos Específicos
# ----------------------------------------------------------------------
@daemon.on_key(KamvasDaemon.BTN_TOP, value=1)
async def on_pen_top_button(d: KamvasDaemon, code: int, value: int) -> None:
    """Botão de cima da caneta (BTN_STYLUS3) alterna entre os perfis cadastrados."""
    new_profile = d.cycle_profile(announce=True)
    print(f"[PROFILE] Trocado para: {new_profile}")


@daemon.on_key(KamvasDaemon.BTN_NEAR_TIP, value=1, context="HOVER")
async def on_pen_tip_button_hover(d: KamvasDaemon, code: int, value: int) -> None:
    """Botão perto da ponta (BTN_STYLUS2) no ar alterna o modo da Roda 1."""
    mode = d.cycle_wheel_mode("wheel1", announce=True)
    print(f"[WHEEL1] Novo modo: {mode}")


@daemon.on_key(KamvasDaemon.BTN_NEAR_TIP, value=1, context="TOUCH")
async def on_pen_tip_button_touch(d: KamvasDaemon, code: int, value: int) -> None:
    """Botão perto da ponta (BTN_STYLUS2) encostando na tela envia Undo (Ctrl+Z)."""
    d.send_combo(KeyCombo(ecodes.KEY_LEFTCTRL, ecodes.KEY_Z))
    print("[ACTION] Undo rápido via BTN_STYLUS2 + TOUCH")


@daemon.on_pressure(threshold=0.88, reset_below=0.45, profile="krita_sketch")
async def on_heavy_pressure(d: KamvasDaemon, ratio: float) -> None:
    """Exemplo de gatilho por pressão firme (>= 88%)."""
    print(f"[PRESSURE] Pico detectado: {ratio * 100:.1f}% em ({d.state.x}, {d.state.y})")


@daemon.on_tilt(threshold=34.0, reset_below=18.0, profile="krita_sketch")
async def on_steep_tilt(d: KamvasDaemon, magnitude: float, tx: int, ty: int) -> None:
    """Exemplo de gatilho ao inclinar bastante a caneta."""
    print(f"[TILT] Inclinação forte: mag={magnitude:.1f} (tx={tx}, ty={ty})")


if __name__ == "__main__":
    try:
        asyncio.run(daemon.run())
    except KeyboardInterrupt:
        print("\nDaemon encerrado.")
