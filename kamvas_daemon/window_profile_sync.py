#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import json
import os
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kamvas_config import DaemonAppConfig
    from kamvas_core import KamvasDaemon

_IGNORED_APP_IDS = frozenset({"org.iacchus.kamvas_stroke_gui"})


def _find_focused_node(node: dict[str, Any]) -> dict[str, Any] | None:
    if node.get("focused") is True:
        return node
    for key in ("nodes", "floating_nodes"):
        for child in node.get(key, []) or []:
            found = _find_focused_node(child)
            if found is not None:
                return found
    return None


def extract_container_identifiers(container: dict[str, Any]) -> tuple[str | None, str | None]:
    app_id = container.get("app_id")
    app_id_str = str(app_id).strip() if app_id else None
    win_props = container.get("window_properties") or {}
    x11_class = win_props.get("class")
    class_str = str(x11_class).strip() if x11_class else None
    return app_id_str, class_str


def match_app_profile(
    app_id: str | None,
    win_class: str | None,
    app_profiles: dict[str, str],
) -> str | None:
    if not app_profiles:
        return None

    app_cf = app_id.casefold() if app_id else ""
    cls_cf = win_class.casefold() if win_class else ""

    # 1. Exact prefixed rules (app_id=... / class=...) take priority
    for matcher, target in app_profiles.items():
        m = matcher.strip()
        m_cf = m.casefold()
        if m_cf.startswith("app_id="):
            want = m_cf[len("app_id=") :].strip()
            if want and app_cf == want:
                return target
        elif m_cf.startswith("class="):
            want = m_cf[len("class=") :].strip()
            if want and cls_cf == want:
                return target

    # 2. Substring keyword rules (without app_id= / class= prefix)
    for matcher, target in app_profiles.items():
        m = matcher.strip()
        m_cf = m.casefold()
        if m_cf.startswith(("app_id=", "class=")) or not m_cf:
            continue
        if (app_cf and m_cf in app_cf) or (cls_cf and m_cf in cls_cf):
            return target

    return None


def resolve_profile_name(daemon: KamvasDaemon, requested: str) -> str | None:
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


def apply_window_profile(
    daemon: KamvasDaemon,
    bridge: Any,
    cfg: DaemonAppConfig,
    app_id: str | None,
    win_class: str | None,
) -> str | None:
    if app_id and app_id in _IGNORED_APP_IDS:
        return None

    target = match_app_profile(app_id, win_class, cfg.app_profiles)
    if target is None:
        if not cfg.auto_switch_fallback_default or not cfg.default_profile:
            return None
        target = cfg.default_profile

    resolved = resolve_profile_name(daemon, target)
    if resolved is None or daemon.state.active_profile == resolved:
        return resolved

    try:
        daemon.set_profile(resolved, announce=False)
        if bridge is not None:
            bridge.sync(force=True)
        if getattr(daemon, "verbose", False):
            print(f"[AUTO-PROFILE] window=({app_id}, {win_class}) -> '{resolved}'")
        return resolved
    except KeyError:
        return None


async def _sync_initial_focused_window(
    daemon: KamvasDaemon,
    bridge: Any,
    cfg: DaemonAppConfig,
) -> None:
    try:
        proc = await asyncio.create_subprocess_exec(
            "swaymsg",
            "-t",
            "get_tree",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=2.0)
        if proc.returncode != 0 or not stdout:
            return
        tree = json.loads(stdout.decode("utf-8", errors="ignore"))
        focused = _find_focused_node(tree)
        if focused:
            app_id, win_class = extract_container_identifiers(focused)
            apply_window_profile(daemon, bridge, cfg, app_id, win_class)
    except Exception:
        pass


async def run_window_profile_watcher(
    daemon: KamvasDaemon,
    bridge: Any,
    cfg: DaemonAppConfig,
) -> None:
    if not cfg.auto_switch_by_window:
        return
    if not os.environ.get("SWAYSOCK"):
        return

    await _sync_initial_focused_window(daemon, bridge, cfg)

    while True:
        proc: asyncio.subprocess.Process | None = None
        try:
            proc = await asyncio.create_subprocess_exec(
                "swaymsg",
                "-t",
                "subscribe",
                "-m",
                '["window"]',
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            if proc.stdout is not None:
                while True:
                    raw_line = await proc.stdout.readline()
                    if not raw_line:
                        break
                    line = raw_line.decode("utf-8", errors="ignore").strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if event.get("change") != "focus":
                        continue
                    container = event.get("container") or {}
                    app_id, win_class = extract_container_identifiers(container)
                    apply_window_profile(daemon, bridge, cfg, app_id, win_class)
            await proc.wait()
        except asyncio.CancelledError:
            if proc is not None and proc.returncode is None:
                proc.terminate()
                try:
                    await proc.wait()
                except Exception:
                    pass
            raise
        except Exception:
            if proc is not None and proc.returncode is None:
                proc.terminate()
        await asyncio.sleep(2.0)
