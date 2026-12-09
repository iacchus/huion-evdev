from evdev import ecodes
from kamvas_core import KeyCombo, ProfileConfig, WheelMode

PROFILES: dict[str, ProfileConfig] = {
    "krita_sketch": ProfileConfig(
        name="krita_sketch",
        keys={
            (ecodes.BTN_STYLUS, "HOVER"): KeyCombo(ecodes.KEY_P, label="Eyedropper"),
            (ecodes.BTN_STYLUS, "TOUCH"): KeyCombo(ecodes.KEY_E, label="Eraser"),
        },
        wheels={
            "wheel1": [
                WheelMode(
                    "brush_size",
                    cw=KeyCombo(ecodes.KEY_RIGHTBRACE),
                    ccw=KeyCombo(ecodes.KEY_LEFTBRACE),
                ),
                WheelMode(
                    "zoom",
                    cw=KeyCombo(ecodes.KEY_LEFTCTRL, ecodes.KEY_EQUAL),
                    ccw=KeyCombo(ecodes.KEY_LEFTCTRL, ecodes.KEY_MINUS),
                ),
            ],
        },
        wheel_rel_map={ecodes.REL_WHEEL: "wheel1"},
    ),
    "desktop_nav": ProfileConfig(
        name="desktop_nav",
        keys={
            ecodes.BTN_STYLUS: KeyCombo(ecodes.KEY_LEFTCTRL, ecodes.KEY_W, label="Close Tab"),
        },
        wheels={
            "wheel1": [
                WheelMode("scroll_v", cw=KeyCombo(ecodes.KEY_DOWN), ccw=KeyCombo(ecodes.KEY_UP)),
            ],
        },
        wheel_rel_map={ecodes.REL_WHEEL: "wheel1"},
    ),
}

PROFILE_ORDER: list[str] = ["krita_sketch", "desktop_nav"]
