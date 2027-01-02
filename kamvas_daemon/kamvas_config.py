#!/usr/bin/env python3
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from evdev import ecodes

from .kamvas_core import KeyCombo, KeyModifierBinding, ProfileConfig, WheelMode, WheelModifierBinding

DEFAULT_CONFIG_PATH = Path.home() / ".config/kamvas-daemon/config.toml"

_FALLBACK_CODES: dict[str, int] = {
    "BTN_STYLUS3": 0x14B,
}


_MODIFIER_ALIASES: dict[str, frozenset[int]] = {
    "ALT": frozenset({ecodes.KEY_LEFTALT, ecodes.KEY_RIGHTALT}),
    "SHIFT": frozenset({ecodes.KEY_LEFTSHIFT, ecodes.KEY_RIGHTSHIFT}),
    "CTRL": frozenset({ecodes.KEY_LEFTCTRL, ecodes.KEY_RIGHTCTRL}),
    "CONTROL": frozenset({ecodes.KEY_LEFTCTRL, ecodes.KEY_RIGHTCTRL}),
    "META": frozenset({ecodes.KEY_LEFTMETA, ecodes.KEY_RIGHTMETA}),
    "SUPER": frozenset({ecodes.KEY_LEFTMETA, ecodes.KEY_RIGHTMETA}),
}


def parse_modifier_groups(spec: str) -> tuple[frozenset[int], ...]:
    groups: list[frozenset[int]] = []
    for part in str(spec).split("+"):
        token = part.strip().upper()
        if not token:
            continue
        if token in _MODIFIER_ALIASES:
            groups.append(_MODIFIER_ALIASES[token])
        else:
            groups.append(frozenset({resolve_evdev_code(token)}))
    return tuple(groups)


def resolve_evdev_code(value: int | str) -> int:
    """Resolve an evdev key/button/rel name (e.g. 'BTN_STYLUS2') or integer to its numeric code."""
    if isinstance(value, int):
        return value
    name = value.strip().upper()
    if name.startswith("0X"):
        return int(name, 16)
    if name.isdigit():
        return int(name, 10)
    if hasattr(ecodes, name):
        return int(getattr(ecodes, name))
    if name in _FALLBACK_CODES:
        return _FALLBACK_CODES[name]
    raise ValueError(f"Unknown evdev code name: {value!r}")


def parse_binding_value(raw: Any, label: str = "") -> KeyCombo | list[str] | str | None:
    """Convert a TOML binding specification into KeyCombo, shell arg list, or action string."""
    if raw is None:
        return None
    if isinstance(raw, list):
        if not raw:
            return None
        return KeyCombo(*(resolve_evdev_code(item) for item in raw), label=label)
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        if text.startswith("sh:"):
            return text[3:].strip()
        if text.startswith("action:"):
            return text
        return KeyCombo(resolve_evdev_code(text), label=label)
    raise ValueError(f"Unsupported binding format: {raw!r}")


@dataclass
class PenButtonsConfig:
    near_tip: int = ecodes.BTN_STYLUS2
    middle: int = ecodes.BTN_STYLUS
    top: int = 0x14B


@dataclass
class ThresholdsConfig:
    tip_tap_max_distance: float = 25.0
    pressure_peak_ratio: float = 0.88
    pressure_cooldown: float = 0.6
    tilt_peak_magnitude: float = 34.0
    tilt_cooldown: float = 0.6


@dataclass
class DirectionalGesturesConfig:
    enabled: bool = True
    held_keys: frozenset[int] = field(default_factory=lambda: frozenset({ecodes.BTN_STYLUS2}))
    touch: bool | None = False
    profile: str | None = None
    min_delta: float = 120.0
    orth_tolerance: float = 80.0
    cooldown: float = 0.4
    bindings: dict[str, KeyCombo | list[str] | str] = field(default_factory=dict)


@dataclass
class AutoSwitchRule:
    profile: str
    enabled: bool = True
    match_mode: str = "all"
    match_type: str = "contains"
    app_id: str = ""
    win_class: str = ""
    title: str = ""
    workspace: str = ""
    output: str = ""
    keyword: str = ""
    tablet_connected: str = "any"


@dataclass
class DebugConfig:
    verbose: bool = False
    log_sync_events: bool = False


@dataclass
class DaemonAppConfig:
    name_keywords: tuple[str, ...] = ("opentabletdriver", "huion", "kamvas", "stylus", "pen")
    uinput_name: str = "Kamvas-Virtual-Macro-Keyboard"
    state_file: Path = field(default_factory=lambda: Path.home() / ".local/state/kamvas_daemon_state.json")
    notify_enabled: bool = True
    rescan_interval: float = 2.0
    profile_order: list[str] = field(default_factory=list)
    default_profile: str = ""
    auto_switch_by_window: bool = False
    auto_switch_fallback_default: bool = True
    auto_switch_require_tablet: bool = False
    app_profiles: dict[str, str] = field(default_factory=dict)
    auto_switch_rules: list[AutoSwitchRule] = field(default_factory=list)
    pen_buttons: PenButtonsConfig = field(default_factory=PenButtonsConfig)
    thresholds: ThresholdsConfig = field(default_factory=ThresholdsConfig)
    directional_gestures: DirectionalGesturesConfig = field(default_factory=DirectionalGesturesConfig)
    debug: DebugConfig = field(default_factory=DebugConfig)
    profiles: dict[str, ProfileConfig] = field(default_factory=dict)


def resolve_config_path(explicit_path: str | Path | None = None) -> Path:
    if explicit_path is not None:
        return Path(explicit_path).expanduser()
    env_path = os.environ.get("KAMVAS_CONFIG")
    if env_path:
        return Path(env_path).expanduser()
    return DEFAULT_CONFIG_PATH


def load_toml_config(path: str | Path | None = None) -> DaemonAppConfig:
    cfg_path = resolve_config_path(path)
    if not cfg_path.exists():
        raise FileNotFoundError(f"Configuration file not found: {cfg_path}")
    with cfg_path.open("rb") as fh:
        raw = tomllib.load(fh)

    d_sec = raw.get("daemon", {})
    b_sec = raw.get("pen_buttons", {})
    t_sec = raw.get("thresholds", {})
    g_sec = raw.get("directional_gestures", {})
    dbg_sec = raw.get("debug", {})
    p_sec = raw.get("profiles", {})

    pen_buttons = PenButtonsConfig(
        near_tip=resolve_evdev_code(b_sec.get("near_tip", "BTN_STYLUS2")),
        middle=resolve_evdev_code(b_sec.get("middle", "BTN_STYLUS")),
        top=resolve_evdev_code(b_sec.get("top", "BTN_STYLUS3")),
    )

    thresholds = ThresholdsConfig(
        tip_tap_max_distance=float(t_sec.get("tip_tap_max_distance", 25.0)),
        pressure_peak_ratio=float(t_sec.get("pressure_peak_ratio", 0.88)),
        pressure_cooldown=float(t_sec.get("pressure_cooldown", 0.6)),
        tilt_peak_magnitude=float(t_sec.get("tilt_peak_magnitude", 34.0)),
        tilt_cooldown=float(t_sec.get("tilt_cooldown", 0.6)),
    )

    raw_touch = g_sec.get("touch", False)
    parsed_touch: bool | None = None if raw_touch == "any" else bool(raw_touch)
    raw_profile = str(g_sec.get("profile", "")).strip()
    raw_held = g_sec.get("held_keys", [pen_buttons.near_tip])
    parsed_bindings: dict[str, KeyCombo | list[str] | str] = {}
    for direction, bind_val in g_sec.get("bindings", {}).items():
        parsed = parse_binding_value(bind_val, label=f"gesture_{direction}")
        if parsed is not None:
            parsed_bindings[direction.lower()] = parsed

    directional = DirectionalGesturesConfig(
        enabled=bool(g_sec.get("enabled", True)),
        held_keys=frozenset(resolve_evdev_code(k) for k in raw_held),
        touch=parsed_touch,
        profile=raw_profile or None,
        min_delta=float(g_sec.get("min_delta", 120.0)),
        orth_tolerance=float(g_sec.get("orth_tolerance", 80.0)),
        cooldown=float(g_sec.get("cooldown", 0.4)),
        bindings=parsed_bindings,
    )

    profiles: dict[str, ProfileConfig] = {}
    for prof_name, prof_data in p_sec.items():
        keys_map: dict[int | tuple[int, str], KeyCombo | list[str] | str] = {}
        mod_keys_list: list[KeyModifierBinding] = []
        for raw_key, raw_bind in prof_data.get("keys", {}).items():
            parsed_bind = parse_binding_value(raw_bind, label=f"{prof_name}:{raw_key}")
            if parsed_bind is None:
                continue
            key_part = raw_key
            ctx_name: str | None = None
            if ":" in raw_key:
                key_part, ctx_raw = raw_key.split(":", 1)
                ctx_name = ctx_raw.strip().upper() or None
            if "+" in key_part:
                parts = [p.strip() for p in key_part.split("+") if p.strip()]
                if len(parts) >= 2:
                    mod_spec = "+".join(parts[:-1])
                    trig_name = parts[-1]
                    groups = parse_modifier_groups(mod_spec)
                    if groups:
                        mod_keys_list.append(
                            KeyModifierBinding(
                                trigger_code=resolve_evdev_code(trig_name),
                                context=ctx_name,
                                groups=groups,
                                action=parsed_bind,
                            )
                        )
                        continue
            if ctx_name is not None:
                keys_map[(resolve_evdev_code(key_part), ctx_name)] = parsed_bind
            else:
                keys_map[resolve_evdev_code(key_part)] = parsed_bind

        rel_map: dict[int, str] = {}
        for rel_name, wheel_id in prof_data.get("wheel_rel_map", {}).items():
            rel_map[resolve_evdev_code(rel_name)] = str(wheel_id)

        key_wheel_map: dict[int, tuple[str, str]] = {}
        for key_name, target in prof_data.get("wheel_key_map", {}).items():
            if isinstance(target, list) and len(target) == 2:
                w_id, direction = target
                key_wheel_map[resolve_evdev_code(key_name)] = (
                    str(w_id).strip(),
                    str(direction).strip().lower(),
                )
            elif isinstance(target, str) and ":" in target:
                w_id, direction = target.split(":", 1)
                key_wheel_map[resolve_evdev_code(key_name)] = (
                    w_id.strip(),
                    direction.strip().lower(),
                )

        wheels_map: dict[str, list[WheelMode]] = {}
        for wheel_id, mode_list in prof_data.get("wheels", {}).items():
            modes: list[WheelMode] = []
            for m in mode_list:
                m_name = str(m["name"])
                mod_list: list[WheelModifierBinding] = []
                raw_mods = m.get("modifiers", {})
                if isinstance(raw_mods, dict):
                    for mod_spec, mod_data in raw_mods.items():
                        if not isinstance(mod_data, dict):
                            continue
                        groups = parse_modifier_groups(str(mod_spec))
                        if not groups:
                            continue
                        mod_list.append(
                            WheelModifierBinding(
                                spec=str(mod_spec),
                                groups=groups,
                                cw=parse_binding_value(mod_data.get("cw"), label=f"{m_name}:{mod_spec}:cw"),
                                ccw=parse_binding_value(mod_data.get("ccw"), label=f"{m_name}:{mod_spec}:ccw"),
                            )
                        )
                modes.append(
                    WheelMode(
                        name=m_name,
                        cw=parse_binding_value(m.get("cw"), label=f"{m_name}:cw"),
                        ccw=parse_binding_value(m.get("ccw"), label=f"{m_name}:ccw"),
                        icon=str(m.get("icon", "")),
                        css_class=str(m.get("class", "")),
                        modifiers=mod_list,
                    )
                )
            wheels_map[str(wheel_id)] = modes

        profiles[prof_name] = ProfileConfig(
            name=prof_name,
            keys=keys_map,
            mod_keys=mod_keys_list,
            wheels=wheels_map,
            wheel_rel_map=rel_map,
            wheel_key_map=key_wheel_map,
            icon=str(prof_data.get("icon", "")),
            css_class=str(prof_data.get("class", "")),
        )

    ap_sec = raw.get("app_profiles", {})
    app_profiles: dict[str, str] = {}
    if isinstance(ap_sec, dict):
        for k, v in ap_sec.items():
            ks = str(k).strip()
            vs = str(v).strip()
            if ks and vs:
                app_profiles[ks] = vs

    auto_switch_rules: list[AutoSwitchRule] = []
    raw_rules = raw.get("auto_switch_rules", [])
    if isinstance(raw_rules, list):
        for item in raw_rules:
            if not isinstance(item, dict):
                continue
            prof_target = str(item.get("profile", "")).strip()
            if not prof_target:
                continue
            auto_switch_rules.append(
                AutoSwitchRule(
                    profile=prof_target,
                    enabled=bool(item.get("enabled", True)),
                    match_mode=str(item.get("match_mode", "all")).strip().lower() or "all",
                    match_type=str(item.get("match_type", "contains")).strip().lower() or "contains",
                    app_id=str(item.get("app_id", "")).strip(),
                    win_class=str(item.get("win_class", item.get("class", ""))).strip(),
                    title=str(item.get("title", "")).strip(),
                    workspace=str(item.get("workspace", "")).strip(),
                    output=str(item.get("output", "")).strip(),
                    keyword=str(item.get("keyword", "")).strip(),
                    tablet_connected=str(item.get("tablet_connected", "any")).strip().lower() or "any",
                )
            )

    profile_order = list(d_sec.get("profile_order", list(profiles.keys())))
    first_profile = next(iter(profile_order), "")
    default_profile = str(d_sec.get("default_profile", first_profile))

    return DaemonAppConfig(
        name_keywords=tuple(str(k) for k in d_sec.get("name_keywords", ("opentabletdriver", "huion", "kamvas", "stylus", "pen"))),
        uinput_name=str(d_sec.get("uinput_name", "Kamvas-Virtual-Macro-Keyboard")),
        state_file=Path(str(d_sec.get("state_file", "~/.local/state/kamvas_daemon_state.json"))).expanduser(),
        notify_enabled=bool(d_sec.get("notify_enabled", True)),
        rescan_interval=float(d_sec.get("rescan_interval", 2.0)),
        profile_order=profile_order,
        default_profile=default_profile,
        auto_switch_by_window=bool(d_sec.get("auto_switch_by_window", False)),
        auto_switch_fallback_default=bool(d_sec.get("auto_switch_fallback_default", True)),
        auto_switch_require_tablet=bool(d_sec.get("auto_switch_require_tablet", False)),
        app_profiles=app_profiles,
        auto_switch_rules=auto_switch_rules,
        pen_buttons=pen_buttons,
        thresholds=thresholds,
        directional_gestures=directional,
        debug=DebugConfig(
            verbose=bool(dbg_sec.get("verbose", False)),
            log_sync_events=bool(dbg_sec.get("log_sync_events", False)),
        ),
        profiles=profiles,
    )
