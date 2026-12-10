#!/usr/bin/env python3

import asyncio
import math
from dataclasses import dataclass, field
import evdev
from evdev import InputDevice, ecodes, list_devices

NAME_KEYWORDS = ("opentabletdriver", "huion", "kamvas", "stylus", "pen")

# Mapeamento real da caneta da Huion Kamvas 13 (Gen 3)
BTN_NEAR_TIP = ecodes.BTN_STYLUS2
BTN_MIDDLE = ecodes.BTN_STYLUS
BTN_TOP = getattr(ecodes, "BTN_STYLUS3", 0x14B)

# Limiares para pressão e tilt
PRESSURE_HIGH_THRESHOLD = 0.75
PRESSURE_RESET_THRESHOLD = 0.40
TILT_HIGH_THRESHOLD = 28.0
TILT_RESET_THRESHOLD = 16.0
ENABLE_NOTIFY = True


async def notify(title: str, body: str) -> None:
    if not ENABLE_NOTIFY:
        return
    try:
        proc = await asyncio.create_subprocess_exec(
            "notify-send", "-t", "900", "-a", "KamvasAsyncDeck", title, body,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await proc.wait()
    except FileNotFoundError:
        pass


async def trigger_action(label: str, cmd: list[str] | None = None) -> None:
    print(f"  -> [TRIGGER] {label}" + (f" | cmd={' '.join(cmd)}" if cmd else ""))
    asyncio.create_task(notify("Kamvas Async Deck", label))
    if cmd:
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await proc.wait()
        except FileNotFoundError as exc:
            print(f"  -> [ERR] Comando não encontrado: {exc}")


@dataclass
class PenState:
    x: int = 0
    y: int = 0
    pressure_raw: int = 0
    pressure_max: int = 8192
    tilt_x: int = 0
    tilt_y: int = 0
    touch: bool = False
    active_keys: set[int] = field(default_factory=set)
    pressure_triggered: bool = False
    tilt_triggered: bool = False

    @property
    def pressure_ratio(self) -> float:
        if self.pressure_max <= 0:
            return 0.0
        return max(0.0, min(1.0, self.pressure_raw / self.pressure_max))

    @property
    def tilt_magnitude(self) -> float:
        return math.hypot(float(self.tilt_x), float(self.tilt_y))

    def status_line(self) -> str:
        ctx = "TOUCH" if self.touch else "HOVER"
        return (
            f"[{ctx}] pos=({self.x}, {self.y}) "
            f"p={self.pressure_ratio:.2f} tilt=({self.tilt_x}, {self.tilt_y})"
        )


def find_devices() -> tuple[list[InputDevice], int]:
    devices: list[InputDevice] = []
    max_pressure = 8192

    for path in list_devices():
        dev = InputDevice(path)
        name = dev.name or ""
        caps = dev.capabilities(absinfo=True)
        has_caps = (ecodes.EV_KEY in caps) or (ecodes.EV_ABS in caps)

        if any(k in name.lower() for k in NAME_KEYWORDS) and has_caps:
            devices.append(dev)
            abs_map = dict(caps.get(ecodes.EV_ABS, []))
            if ecodes.ABS_PRESSURE in abs_map:
                info = abs_map[ecodes.ABS_PRESSURE]
                if getattr(info, "max", 0) > 0:
                    max_pressure = info.max
        else:
            dev.close()

    return devices, max_pressure


def key_name(code: int) -> str:
    if code == BTN_NEAR_TIP:
        return "BTN_STYLUS2(ponta)"
    if code == BTN_MIDDLE:
        return "BTN_STYLUS(meio)"
    if code == BTN_TOP:
        return "BTN_STYLUS3(topo)"
    return ecodes.BTN.get(code) or ecodes.KEY.get(code) or f"CODE_{code}"


async def on_key_event(code: int, value: int, state: PenState) -> None:
    if code == ecodes.BTN_TOUCH:
        state.touch = value != 0
        print(f"[TOUCH] {'DOWN' if state.touch else 'UP'} | {state.status_line()}")
        return

    name = key_name(code)
    if value == 1:
        state.active_keys.add(code)
        print(f"[KEY DOWN] {name} ({code}) | {state.status_line()}")

        if code == BTN_NEAR_TIP:
            if state.touch:
                await trigger_action(f"Ponta/BTN_STYLUS2 encostando (p={state.pressure_ratio:.2f})")
            else:
                await trigger_action("Ponta/BTN_STYLUS2 no ar")
        elif code == BTN_MIDDLE:
            await trigger_action(f"Meio/BTN_STYLUS ({'encostando' if state.touch else 'no ar'})")
        elif code == BTN_TOP:
            await trigger_action(f"Topo/BTN_STYLUS3 ({'encostando' if state.touch else 'no ar'})")

    elif value == 0:
        state.active_keys.discard(code)
        print(f"[KEY UP]   {name} ({code}) | {state.status_line()}")


async def on_sync(state: PenState) -> None:
    p = state.pressure_ratio
    if not state.pressure_triggered and p >= PRESSURE_HIGH_THRESHOLD:
        state.pressure_triggered = True
        await trigger_action(f"Pressão alta ({p * 100:.0f}%)")
    elif state.pressure_triggered and p <= PRESSURE_RESET_THRESHOLD:
        state.pressure_triggered = False

    mag = state.tilt_magnitude
    if not state.tilt_triggered and mag >= TILT_HIGH_THRESHOLD:
        state.tilt_triggered = True
        await trigger_action(f"Tilt alto ({mag:.1f} | x={state.tilt_x}, y={state.tilt_y})")
    elif state.tilt_triggered and mag <= TILT_RESET_THRESHOLD:
        state.tilt_triggered = False


async def watch_device(dev: InputDevice, state: PenState) -> None:
    try:
        async for event in dev.async_read_loop():
            if event.type == ecodes.EV_ABS:
                if event.code == ecodes.ABS_X:
                    state.x = event.value
                elif event.code == ecodes.ABS_Y:
                    state.y = event.value
                elif event.code == ecodes.ABS_PRESSURE:
                    state.pressure_raw = event.value
                elif event.code == ecodes.ABS_TILT_X:
                    state.tilt_x = event.value
                elif event.code == ecodes.ABS_TILT_Y:
                    state.tilt_y = event.value
            elif event.type == ecodes.EV_KEY:
                await on_key_event(event.code, event.value, state)
            elif event.type == ecodes.EV_SYN and event.code == ecodes.SYN_REPORT:
                await on_sync(state)
    except OSError as exc:
        print(f"[INFO] Dispositivo desconectado ({dev.path}): {exc}")
    finally:
        dev.close()


async def main() -> None:
    devices, max_pressure = find_devices()
    if not devices:
        print("Nenhum dispositivo de caneta/mesa encontrado.")
        return

    state = PenState(pressure_max=max_pressure)
    print("Monitorando (asyncio):")
    for d in devices:
        print(f"  - {d.path}: {d.name}")
    print(f"pressão_máx={state.pressure_max} | Ctrl+C para sair.\n")

    tasks = [asyncio.create_task(watch_device(dev, state)) for dev in devices]
    try:
        await asyncio.gather(*tasks)
    finally:
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nEncerrado.")
