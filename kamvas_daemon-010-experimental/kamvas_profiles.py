from evdev import ecodes
from kamvas_core import KeyCombo, ProfileConfig, WheelMode

PROFILES: dict[str, ProfileConfig] = {
    "krita_sketch": ProfileConfig(
        name="krita_sketch",
        keys={
            (ecodes.BTN_STYLUS, "HOVER"): KeyCombo(ecodes.KEY_P, label="Eyedropper"),
            (ecodes.BTN_STYLUS, "TOUCH"): KeyCombo(ecodes.KEY_E, label="Eraser"),
            ecodes.KEY_F13: KeyCombo(ecodes.KEY_LEFTCTRL, ecodes.KEY_Z, label="Undo"),
            ecodes.KEY_F14: KeyCombo(ecodes.KEY_LEFTCTRL, ecodes.KEY_LEFTSHIFT, ecodes.KEY_Z, label="Redo"),
            ecodes.KEY_F15: KeyCombo(ecodes.KEY_B, label="Brush Tool"),
            ecodes.KEY_F16: KeyCombo(ecodes.KEY_M, label="Mirror Canvas"),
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
                WheelMode(
                    "rotate",
                    cw=KeyCombo(ecodes.KEY_5),
                    ccw=KeyCombo(ecodes.KEY_4),
                ),
            ],
            "wheel2": [
                WheelMode(
                    "zoom",
                    cw=KeyCombo(ecodes.KEY_LEFTCTRL, ecodes.KEY_EQUAL),
                    ccw=KeyCombo(ecodes.KEY_LEFTCTRL, ecodes.KEY_MINUS),
                ),
                WheelMode(
                    "opacity",
                    cw=KeyCombo(ecodes.KEY_O),
                    ccw=KeyCombo(ecodes.KEY_I),
                ),
            ],
        },
        wheel_rel_map={
            ecodes.REL_WHEEL: "wheel1",
            ecodes.REL_HWHEEL: "wheel2",
        },
    ),
    "desktop_nav": ProfileConfig(
        name="desktop_nav",
        keys={
            ecodes.BTN_STYLUS: KeyCombo(ecodes.KEY_LEFTCTRL, ecodes.KEY_W, label="Close Tab"),
        },
        wheels={
            "wheel1": [
                WheelMode("scroll_v", cw=KeyCombo(ecodes.KEY_DOWN), ccw=KeyCombo(ecodes.KEY_UP)),
                WheelMode(
                    "workspace",
                    cw=["swaymsg", "workspace", "next_on_output"],
                    ccw=["swaymsg", "workspace", "prev_on_output"],
                ),
            ],
        },
        wheel_rel_map={
            ecodes.REL_WHEEL: "wheel1",
        },
    ),
}

PROFILE_ORDER: list[str] = ["krita_sketch", "desktop_nav"]
