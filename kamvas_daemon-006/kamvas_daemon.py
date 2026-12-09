#!/usr/bin/env python3

from __future__ import annotations

import argparse
import asyncio
from typing import Any

from directional_gestures import register_directional_gestures
from kamvas_config import load_toml_config
from kamvas_core import KamvasDaemon
from kamvas_handlers import register_handlers
from waybar_sync import WaybarStateSync


def _slug_class(raw: Any, fallback: str) -> str:
    val = str(raw or fallback).strip().lower().replace(" ", "-")
    return val or "default"


def _resolve_profile_name(daemon: KamvasDaemon, requested: str) -> str | None:
    profiles = getattr(daemon, "profiles", None)
    if not isinstance(profiles, dict) or not profiles:
        return None
    if requested in profiles:
        return requested
    target = requested.strip().casefold()
    normalized = target.replace(" ", "_")
    for key in profiles:
        k_cf = key.casefold()
        if k_cf == target or k_cf.replace(" ", "_") == normalized:
            return key
    return None


def _extract_profile_payload(profile: Any) -> dict[str, str]:
    if profile is None:
        return {"name": "Default", "icon": "✏️", "class": "default"}
    if isinstance(profile, dict):
        name = str(profile.get("name") or profile.get("title") or "Default")
        icon = str(profile.get("icon") or "✏️")
        css_class = _slug_class(profile.get("class"), name)
        return {"name": name, "icon": icon, "class": css_class}

    name = str(getattr(profile, "name", None) or getattr(profile, "label", None) or "Default")
    icon = str(getattr(profile, "icon", None) or "✏️")
    raw_class = getattr(profile, "css_class", None) or getattr(profile, "style_class", None) or name
    return {"name": name, "icon": icon, "class": _slug_class(raw_class, name)}


def _extract_mode_payload(mode: Any, default_icon: str = "⚙️") -> dict[str, str] | None:
    if mode is None:
        return None
    if isinstance(mode, dict):
        name = str(mode.get("name") or mode.get("title") or "Mode")
        icon = str(mode.get("icon") or default_icon)
        css_class = _slug_class(mode.get("class"), name)
        return {"name": name, "icon": icon, "class": css_class}

    name = str(getattr(mode, "name", None) or getattr(mode, "label", None) or "Mode")
    icon = str(getattr(mode, "icon", None) or default_icon)
    raw_class = getattr(mode, "css_class", None) or getattr(mode, "style_class", None) or name
    return {"name": name, "icon": icon, "class": _slug_class(raw_class, name)}


def _extract_wheel_modes(profile: Any, wheel_key: str) -> list[Any]:
    if profile is None:
        return []
    if isinstance(profile, dict):
        modes = profile.get(wheel_key)
    else:
        modes = getattr(profile, wheel_key, None)
    return modes if isinstance(modes, list) else []


class WheelWaybarBridge:
    def __init__(self, daemon: KamvasDaemon, waybar: WaybarStateSync) -> None:
        self.daemon = daemon
        self.waybar = waybar
        self.top_indices: dict[str, int] = {}
        self.bottom_indices: dict[str, int] = {}
        self._last_profile_key: str | None = None
        self._last_sig: tuple[Any, ...] | None = None

    def _profile_key(self, profile: Any) -> str:
        return _extract_profile_payload(profile)["name"]

    def _current_wheel_mode(
        self,
        profile: Any,
        wheel_key: str,
        index_map: dict[str, int],
        default_icon: str,
    ) -> dict[str, str] | None:
        modes = _extract_wheel_modes(profile, wheel_key)
        if not modes:
            return None
        pkey = self._profile_key(profile)
        idx = index_map.get(pkey, 0) % len(modes)
        index_map[pkey] = idx
        return _extract_mode_payload(modes[idx], default_icon=default_icon)

    def cycle_wheel(self, wheel_key: str, step: int = 1) -> None:
        profile = getattr(self.daemon, "active_profile", None)
        modes = _extract_wheel_modes(profile, wheel_key)
        if not modes:
            return
        pkey = self._profile_key(profile)
        index_map = self.top_indices if wheel_key == "top_wheel" else self.bottom_indices
        current_idx = index_map.get(pkey, 0)
        index_map[pkey] = (current_idx + step) % len(modes)
        self.sync(force=True)

    def handle_command(self, cmd: str) -> None:
        if cmd == "cycle_profile" and hasattr(self.daemon, "cycle_profile"):
            self.daemon.cycle_profile(1)
        elif cmd == "cycle_profile_prev" and hasattr(self.daemon, "cycle_profile"):
            self.daemon.cycle_profile(-1)
        elif cmd.startswith("set_profile:") and hasattr(self.daemon, "set_profile"):
            raw_name = cmd.split(":", 1)[1].strip()
            resolved = _resolve_profile_name(self.daemon, raw_name)
            if resolved is not None:
                try:
                    self.daemon.set_profile(resolved)
                except KeyError:
                    pass
        elif cmd == "cycle_top":
            self.cycle_wheel("top_wheel", 1)
        elif cmd == "cycle_top_prev":
            self.cycle_wheel("top_wheel", -1)
        elif cmd == "cycle_bottom":
            self.cycle_wheel("bottom_wheel", 1)
        elif cmd == "cycle_bottom_prev":
            self.cycle_wheel("bottom_wheel", -1)
        self.sync(force=True)

    def sync(self, force: bool = False) -> None:
        profile = getattr(self.daemon, "active_profile", None)
        pkey = self._profile_key(profile)
        if pkey != self._last_profile_key:
            self._last_profile_key = pkey
            self.top_indices.setdefault(pkey, 0)
            self.bottom_indices.setdefault(pkey, 0)

        profile_payload = _extract_profile_payload(profile)
        top_payload = (
            _extract_mode_payload(getattr(self.daemon, "active_top_mode", None), "🎛️")
            or self._current_wheel_mode(profile, "top_wheel", self.top_indices, "🎛️")
        )
        bottom_payload = (
            _extract_mode_payload(getattr(self.daemon, "active_bottom_mode", None), "⚙️")
            or self._current_wheel_mode(profile, "bottom_wheel", self.bottom_indices, "⚙️")
        )

        sig = (
            tuple(profile_payload.items()),
            tuple(top_payload.items()) if top_payload else None,
            tuple(bottom_payload.items()) if bottom_payload else None,
        )
        if force or sig != self._last_sig:
            self._last_sig = sig
            self.waybar.set_state(
                profile=profile_payload,
                top_mode=top_payload,
                bottom_mode=bottom_payload,
            )


async def _watch_daemon_state(bridge: WheelWaybarBridge) -> None:
    while True:
        bridge.sync(force=False)
        await asyncio.sleep(0.05)


def build_daemon(config_path: str | None = None) -> KamvasDaemon:
    cfg = load_toml_config(config_path)
    daemon = KamvasDaemon(
        name_keywords=cfg.name_keywords,
        uinput_name=cfg.uinput_name,
        state_file=cfg.state_file,
        notify_enabled=cfg.notify_enabled,
        rescan_interval=cfg.rescan_interval,
        btn_near_tip=cfg.pen_buttons.near_tip,
        btn_middle=cfg.pen_buttons.middle,
        btn_top=cfg.pen_buttons.top,
    )

    for name in cfg.profile_order:
        if name in cfg.profiles:
            daemon.register_profile(cfg.profiles[name], default=(name == cfg.default_profile))
    for name, prof in cfg.profiles.items():
        if name not in daemon.profiles:
            daemon.register_profile(prof, default=(name == cfg.default_profile))

    register_handlers(daemon, cfg)
    register_directional_gestures(daemon, cfg.directional_gestures)
    return daemon


async def _run_with_waybar(daemon: KamvasDaemon) -> None:
    loop = asyncio.get_running_loop()
    waybar = WaybarStateSync()
    bridge = WheelWaybarBridge(daemon, waybar)

    waybar.on_command = bridge.handle_command
    waybar.attach_to_loop(loop)
    bridge.sync(force=True)

    watcher_task = asyncio.create_task(_watch_daemon_state(bridge))
    try:
        await daemon.run()
    finally:
        watcher_task.cancel()
        try:
            await watcher_task
        except asyncio.CancelledError:
            pass
        waybar.detach_from_loop(loop)


def main() -> None:
    parser = argparse.ArgumentParser(description="Kamvas 13 (Gen 3) Async Event & Profile Daemon")
    parser.add_argument("-c", "--config", help="Path to config.toml", default=None)
    args = parser.parse_args()

    try:
        daemon = build_daemon(args.config)
        asyncio.run(_run_with_waybar(daemon))
    except KeyboardInterrupt:
        print("\nDaemon stopped.")


if __name__ == "__main__":
    main()
