from evdev import ecodes
from kamvas_core import KamvasDaemon, KeyCombo


def register_handlers(daemon: KamvasDaemon) -> None:
    @daemon.on_key(KamvasDaemon.BTN_TOP, value=1)
    async def on_top_button(d: KamvasDaemon, code: int, value: int) -> None:
        d.cycle_profile(announce=True)

    @daemon.on_key(KamvasDaemon.BTN_NEAR_TIP, value=1, context="HOVER")
    async def on_tip_hover(d: KamvasDaemon, code: int, value: int) -> None:
        d.cycle_wheel_mode("wheel1", announce=True)

    @daemon.on_key(KamvasDaemon.BTN_NEAR_TIP, value=1, context="TOUCH")
    async def on_tip_touch(d: KamvasDaemon, code: int, value: int) -> None:
        d.send_combo(KeyCombo(ecodes.KEY_LEFTCTRL, ecodes.KEY_Z, label="Undo"))

    @daemon.on_pressure(threshold=0.88, reset_below=0.45, profile="krita_sketch")
    async def on_high_pressure(d: KamvasDaemon, ratio: float) -> None:
        print(f"[PRESSURE] {ratio * 100:.1f}% at ({d.state.x}, {d.state.y})")

    @daemon.on_tilt(threshold=34.0, reset_below=18.0, profile="krita_sketch")
    async def on_high_tilt(d: KamvasDaemon, mag: float, tx: int, ty: int) -> None:
        print(f"[TILT] {mag:.1f} (tx={tx}, ty={ty})")
