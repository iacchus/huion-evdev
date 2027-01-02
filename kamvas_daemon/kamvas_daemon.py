#!/usr/bin/env python3
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import click

from .directional_gestures import register_directional_gestures
from .kamvas_config import DaemonAppConfig, load_toml_config
from .kamvas_core import KamvasDaemon
from .kamvas_handlers import register_handlers
from .keyboard_sequences import (
    KeyboardSequencesConfig,
    install_keyboard_sequences,
    run_keyboard_sequence_watcher,
)
from .mouse_grab import MouseGrabConfig, install_mouse_grab, run_mouse_grab_watcher
from .tablet_grab import install_tablet_grab, load_tablet_grab_config
from .touchpad_grab import TouchpadGrabConfig, install_touchpad_grab, run_touchpad_grab_watcher
from .waybar_sync import WaybarStateSync
from .window_profile_sync import run_window_profile_watcher

_DEFAULT_PROFILE_ICONS: dict[str, str] = {
    "Krita": "🎨",
    "Desktop": "🖥️",
    "krita_sketch": "🎨",
    "desktop_nav": "🖥️",
}

_DEFAULT_MODE_ICONS: dict[str, str] = {
    "brush_size": "🖌️",
    "zoom": "🔍",
    "rotate": "🔄",
    "opacity": "💧",
    "scroll_v": "↕️",
    "workspace": "🪟",
    "volume": "🔊",
}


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
        icon = str(profile.get("icon") or _DEFAULT_PROFILE_ICONS.get(name, "✏️"))
        css_class = _slug_class(profile.get("class"), name)
        return {"name": name, "icon": icon, "class": css_class}
    name = str(getattr(profile, "name", None) or getattr(profile, "label", None) or "Default")
    icon = str(getattr(profile, "icon", None) or _DEFAULT_PROFILE_ICONS.get(name, "✏️"))
    raw_class = getattr(profile, "css_class", None) or getattr(profile, "style_class", None) or name
    return {"name": name, "icon": icon, "class": _slug_class(raw_class, name)}


def _extract_mode_payload(mode: Any, default_icon: str = "⚙️") -> dict[str, str] | None:
    if mode is None:
        return None
    if isinstance(mode, dict):
        name = str(mode.get("name") or mode.get("title") or "Mode")
        icon = str(mode.get("icon") or _DEFAULT_MODE_ICONS.get(name, default_icon))
        css_class = _slug_class(mode.get("class"), name)
        return {"name": name, "icon": icon, "class": css_class}
    name = str(getattr(mode, "name", None) or getattr(mode, "label", None) or "Mode")
    icon = str(getattr(mode, "icon", None) or _DEFAULT_MODE_ICONS.get(name, default_icon))
    raw_class = getattr(mode, "css_class", None) or getattr(mode, "style_class", None) or name
    return {"name": name, "icon": icon, "class": _slug_class(raw_class, name)}


class WheelWaybarBridge:
    def __init__(self, daemon: KamvasDaemon, waybar: WaybarStateSync) -> None:
        self.daemon = daemon
        self.waybar = waybar
        self._last_sig: tuple[Any, ...] | None = None

    def handle_command(self, cmd: str) -> None:
        if cmd == "cycle_profile":
            self.daemon.cycle_profile(step=1)
        elif cmd == "cycle_profile_prev":
            self.daemon.cycle_profile(step=-1)
        elif cmd.startswith("set_profile:"):
            _, _, raw_name = cmd.partition(":")
            resolved = _resolve_profile_name(self.daemon, raw_name.strip())
            if resolved is not None:
                try:
                    self.daemon.set_profile(resolved)
                except KeyError:
                    pass
        elif cmd == "cycle_top":
            self.daemon.cycle_wheel_mode("wheel1", step=1)
        elif cmd == "cycle_top_prev":
            self.daemon.cycle_wheel_mode("wheel1", step=-1)
        elif cmd == "cycle_bottom":
            self.daemon.cycle_wheel_mode("wheel2", step=1)
        elif cmd == "cycle_bottom_prev":
            self.daemon.cycle_wheel_mode("wheel2", step=-1)
        elif cmd == "cycle_knob":
            self.daemon.cycle_wheel_mode("wheel3", step=1)
        elif cmd == "cycle_knob_prev":
            self.daemon.cycle_wheel_mode("wheel3", step=-1)
        elif cmd.startswith("cycle_wheel:"):
            _, _, wid = cmd.partition(":")
            if wid.strip():
                self.daemon.cycle_wheel_mode(wid.strip(), step=1)
        elif cmd.startswith("cycle_wheel_prev:"):
            _, _, wid = cmd.partition(":")
            if wid.strip():
                self.daemon.cycle_wheel_mode(wid.strip(), step=-1)
        self.sync(force=True)

    def sync(self, force: bool = False) -> None:
        profile = self.daemon.current_profile
        profile_payload = _extract_profile_payload(profile)
        top_payload = _extract_mode_payload(self.daemon.current_wheel_mode("wheel1"), "🎛️")
        bottom_payload = _extract_mode_payload(self.daemon.current_wheel_mode("wheel2"), "⚙️")
        knob_payload = _extract_mode_payload(self.daemon.current_wheel_mode("wheel3"), "🎛️")
        sig = (
            tuple(profile_payload.items()),
            tuple(top_payload.items()) if top_payload else None,
            tuple(bottom_payload.items()) if bottom_payload else None,
            tuple(knob_payload.items()) if knob_payload else None,
        )
        if force or sig != self._last_sig:
            self._last_sig = sig
            self.waybar.set_state(
                profile=profile_payload,
                top_mode=top_payload,
                bottom_mode=bottom_payload,
                knob_mode=knob_payload,
            )


async def _watch_daemon_state(bridge: WheelWaybarBridge) -> None:
    while True:
        bridge.sync(force=False)
        await asyncio.sleep(0.05)


def build_daemon(
    config_path: str | Path | None = None,
    *,
    state_file: Path | None = None,
    verbose: bool = False,
) -> tuple[KamvasDaemon, DaemonAppConfig, MouseGrabConfig, TouchpadGrabConfig, KeyboardSequencesConfig]:
    cfg = load_toml_config(str(config_path) if config_path is not None else None)
    if state_file is not None:
        cfg.state_file = state_file.expanduser()
    eff_verbose = bool(verbose or cfg.debug.verbose)
    cfg.debug.verbose = eff_verbose
    daemon = KamvasDaemon(
        name_keywords=cfg.name_keywords,
        uinput_name=cfg.uinput_name,
        state_file=cfg.state_file,
        notify_enabled=cfg.notify_enabled,
        rescan_interval=cfg.rescan_interval,
        btn_near_tip=cfg.pen_buttons.near_tip,
        btn_middle=cfg.pen_buttons.middle,
        btn_top=cfg.pen_buttons.top,
        verbose=eff_verbose,
    )
    for name in cfg.profile_order:
        if name in cfg.profiles:
            daemon.register_profile(cfg.profiles[name], default=(name == cfg.default_profile))
    for name, prof in cfg.profiles.items():
        if name not in daemon.profiles:
            daemon.register_profile(prof, default=(name == cfg.default_profile))

    grab_cfg = load_tablet_grab_config(config_path)
    register_handlers(
        daemon,
        cfg,
        gesture_buttons=grab_cfg.gesture_buttons if grab_cfg.enabled else None,
        pointer_scope=grab_cfg.pointer_scope,
        tablet_output=grab_cfg.tablet_output,
    )
    register_directional_gestures(daemon, cfg.directional_gestures)
    install_tablet_grab(daemon, config_path)
    mouse_cfg = install_mouse_grab(daemon, config_path)
    touchpad_cfg = install_touchpad_grab(daemon, config_path)
    kbd_seq_cfg = install_keyboard_sequences(daemon, config_path)
    return daemon, cfg, mouse_cfg, touchpad_cfg, kbd_seq_cfg


async def _run_with_waybar(
    daemon: KamvasDaemon,
    cfg: DaemonAppConfig,
    mouse_cfg: MouseGrabConfig,
    touchpad_cfg: TouchpadGrabConfig,
    kbd_seq_cfg: KeyboardSequencesConfig,
) -> None:
    loop = asyncio.get_running_loop()
    waybar = WaybarStateSync()
    bridge = WheelWaybarBridge(daemon, waybar)
    waybar.on_command = bridge.handle_command
    waybar.attach_to_loop(loop)
    bridge.sync(force=True)
    watcher_task = asyncio.create_task(_watch_daemon_state(bridge))
    window_task = (
        asyncio.create_task(run_window_profile_watcher(daemon, bridge, cfg))
        if cfg.auto_switch_by_window
        else None
    )
    mouse_task = (
        asyncio.create_task(run_mouse_grab_watcher(daemon, mouse_cfg))
        if mouse_cfg.enabled
        else None
    )
    touchpad_task = (
        asyncio.create_task(run_touchpad_grab_watcher(daemon, touchpad_cfg))
        if touchpad_cfg.enabled
        else None
    )
    kbd_seq_task = (
        asyncio.create_task(run_keyboard_sequence_watcher(daemon, kbd_seq_cfg))
        if kbd_seq_cfg.enabled
        else None
    )
    try:
        await daemon.run()
    finally:
        watcher_task.cancel()
        if window_task is not None:
            window_task.cancel()
        if mouse_task is not None:
            mouse_task.cancel()
        if touchpad_task is not None:
            touchpad_task.cancel()
        if kbd_seq_task is not None:
            kbd_seq_task.cancel()
        for t in (watcher_task, window_task, mouse_task, touchpad_task, kbd_seq_task):
            if t is not None:
                try:
                    await t
                except asyncio.CancelledError:
                    pass
        waybar.detach_from_loop(loop)


@click.command(context_settings={"help_option_names": ["-h", "--help"]})
@click.option(
    "-c",
    "--config",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Path to config.toml.",
)
@click.option(
    "-s",
    "--state-file",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Override kamvas_daemon_state.json path.",
)
@click.option(
    "-v",
    "--verbose",
    is_flag=True,
    default=False,
    help="Enable detailed event and device logging.",
)
def main(config: Path | None, state_file: Path | None, verbose: bool) -> None:
    """Kamvas 13 (Gen 3) Async Event & Profile Daemon."""
    try:
        daemon, cfg, mouse_cfg, touchpad_cfg, kbd_seq_cfg = build_daemon(config, state_file=state_file, verbose=verbose)
        asyncio.run(_run_with_waybar(daemon, cfg, mouse_cfg, touchpad_cfg, kbd_seq_cfg))
    except KeyboardInterrupt:
        click.echo("\nDaemon stopped.")


if __name__ == "__main__":
    main()
