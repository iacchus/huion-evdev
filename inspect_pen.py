#!/usr/bin/env python

from dataclasses import dataclass
from select import select
import evdev
from evdev import InputDevice, ecodes, list_devices

# Mude para True se também quiser ver cada mudança contínua de X, Y, pressão e tilt
SHOW_ABS = False

# Palavras-chave para localizar os dispositivos da caneta / OpenTabletDriver / Huion
NAME_KEYWORDS = ("opentabletdriver", "huion", "kamvas", "stylus", "pen")


@dataclass
class PenState:
    x: int = 0
    y: int = 0
    pressure: int = 0
    tilt_x: int = 0
    tilt_y: int = 0
    touch: int = 0

    def summary(self) -> str:
        return (
            f"touch={self.touch} | pos=({self.x}, {self.y}) | "
            f"pressure={self.pressure} | tilt=({self.tilt_x}, {self.tilt_y})"
        )


def find_devices() -> list[InputDevice]:
    found: list[InputDevice] = []
    for path in list_devices():
        dev = InputDevice(path)
        name = dev.name or ""
        caps = dev.capabilities()
        has_relevant_caps = (ecodes.EV_KEY in caps) or (ecodes.EV_ABS in caps)
        if any(k in name.lower() for k in NAME_KEYWORDS) and has_relevant_caps:
            found.append(dev)
        else:
            dev.close()
    return found


def code_label(code: int) -> str:
    return (
        ecodes.BTN.get(code)
        or ecodes.KEY.get(code)
        or f"CODE_{code}"
    )


def main() -> None:
    devices = find_devices()
    if not devices:
        print("Nenhum dispositivo de caneta/mesa encontrado.")
        print("Dispositivos disponíveis no sistema:")
        for path in list_devices():
            d = InputDevice(path)
            print(f"  {d.path}: {d.name}")
            d.close()
        return

    print("Dispositivos monitorados:")
    for dev in devices:
        print(f"  - {dev.path}: {dev.name}")
    print("Pressione os 3 botões (com e sem encostar na tela) e mova a caneta. Ctrl+C para sair.\n")

    state = PenState()
    by_fd = {dev.fd: dev for dev in devices}

    try:
        while True:
            readable, _, _ = select(by_fd.keys(), [], [])
            for fd in readable:
                dev = by_fd[fd]
                for event in dev.read():
                    if event.type == ecodes.EV_ABS:
                        if event.code == ecodes.ABS_X:
                            state.x = event.value
                        elif event.code == ecodes.ABS_Y:
                            state.y = event.value
                        elif event.code == ecodes.ABS_PRESSURE:
                            state.pressure = event.value
                        elif event.code == ecodes.ABS_TILT_X:
                            state.tilt_x = event.value
                        elif event.code == ecodes.ABS_TILT_Y:
                            state.tilt_y = event.value

                        if SHOW_ABS:
                            abs_name = ecodes.ABS.get(event.code, f"ABS_{event.code}")
                            print(f"[ABS] {abs_name} ({event.code}) = {event.value}  ||  {state.summary()}")

                    elif event.type == ecodes.EV_KEY:
                        if event.code == ecodes.BTN_TOUCH:
                            state.touch = event.value

                        label = code_label(event.code)
                        print(
                            f"[KEY] {label} (code={event.code}, val={event.value})  ||  "
                            f"{state.summary()}  [{dev.name}]"
                        )
    except KeyboardInterrupt:
        print("\nEncerrado.")
    finally:
        for dev in devices:
            dev.close()


if __name__ == "__main__":
    main()
