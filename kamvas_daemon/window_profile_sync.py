#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import json
import os
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .waybar_sync import PHYSICAL_TABLET_PREFIX, is_physical_tablet_connected

if TYPE_CHECKING:
    from .kamvas_config import AutoSwitchRule, DaemonAppConfig
    from .kamvas_core import KamvasDaemon

_IGNORED_APP_IDS = frozenset({"org.iacchus.kamvas_stroke_gui"})


@dataclass
class WindowContext:
    app_id: str | None = None
    win_class: str | None = None
    title: str | None = None
    workspace: str | None = None
    output: str | None = None
    tablet_connected: bool = False


def _find_focused_context(
    node: dict[str, Any],
    *,
    cur_output: str | None = None,
    cur_workspace: str | None = None,
) -> WindowContext | None:
    ntype = node.get("type")
    if ntype == "output":
        name = node.get("name")
        if name and name != "__i3":
            cur_output = str(name).strip()
    elif ntype == "workspace":
        name = node.get("name")
        if name and name != "__i3_scratch":
            cur_workspace = str(name).strip()

    if node.get("focused") is True:
        app_id, win_class = extract_container_identifiers(node)
        raw_title = node.get("name")
        title_str = str(raw_title).strip() if raw_title else None
        return WindowContext(
            app_id=app_id,
            win_class=win_class,
            title=title_str,
            workspace=cur_workspace,
            output=cur_output,
        )

    for key in ("nodes", "floating_nodes"):
        for child in node.get(key, []) or []:
            found = _find_focused_context(
                child,
                cur_output=cur_output,
                cur_workspace=cur_workspace,
            )
            if found is not None:
                return found
    return None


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


def _match_text(actual: str | None, pattern: str, match_type: str = "contains") -> bool:
    if not pattern:
        return False
    if not actual:
        return False
    mtype = (match_type or "contains").strip().lower()
    if mtype == "exact":
        return actual.casefold() == pattern.casefold()
    if mtype == "regex":
        try:
            return re.search(pattern, actual, re.IGNORECASE) is not None
        except re.error:
            return False
    return pattern.casefold() in actual.casefold()


def match_auto_switch_rules(
    ctx: WindowContext,
    rules: list[AutoSwitchRule],
) -> str | None:
    for rule in rules:
        if not getattr(rule, "enabled", True):
            continue
        target = str(getattr(rule, "profile", "")).strip()
        if not target:
            continue

        mode = str(getattr(rule, "match_mode", "all") or "all").strip().lower()
        mtype = str(getattr(rule, "match_type", "contains") or "contains").strip().lower()

        checks: list[bool] = []

        tc_req = str(getattr(rule, "tablet_connected", "any") or "any").strip().lower()
        if tc_req in ("true", "connected", "yes", "1"):
            checks.append(bool(ctx.tablet_connected))
        elif tc_req in ("false", "disconnected", "no", "0"):
            checks.append(not bool(ctx.tablet_connected))

        if rule.app_id:
            checks.append(_match_text(ctx.app_id, rule.app_id, mtype))
        if rule.win_class:
            checks.append(_match_text(ctx.win_class, rule.win_class, mtype))
        if rule.title:
            checks.append(_match_text(ctx.title, rule.title, mtype))
        if rule.workspace:
            checks.append(_match_text(ctx.workspace, rule.workspace, mtype))
        if rule.output:
            checks.append(_match_text(ctx.output, rule.output, mtype))
        if rule.keyword:
            kw = rule.keyword
            checks.append(
                _match_text(ctx.app_id, kw, mtype)
                or _match_text(ctx.win_class, kw, mtype)
                or _match_text(ctx.title, kw, mtype)
            )

        if not checks:
            continue

        if mode == "any":
            if any(checks):
                return target
        else:
            if all(checks):
                return target

    return None


def match_app_profile(
    app_id: str | None,
    win_class: str | None,
    app_profiles: dict[str, str],
    *,
    title: str | None = None,
    workspace: str | None = None,
    output: str | None = None,
    tablet_connected: bool | None = None,
) -> str | None:
    if not app_profiles:
        return None

    app_cf = app_id.casefold() if app_id else ""
    cls_cf = win_class.casefold() if win_class else ""
    title_cf = title.casefold() if title else ""
    ws_cf = workspace.casefold() if workspace else ""
    out_cf = output.casefold() if output else ""

    prefixes = ("app_id=", "class=", "title=", "workspace=", "output=", "tablet=")

    # 1. Prefixed rules take priority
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
        elif m_cf.startswith("title="):
            want = m_cf[len("title=") :].strip()
            if want and want in title_cf:
                return target
        elif m_cf.startswith("workspace="):
            want = m_cf[len("workspace=") :].strip()
            if want and ws_cf == want:
                return target
        elif m_cf.startswith("output="):
            want = m_cf[len("output=") :].strip()
            if want and want in out_cf:
                return target
        elif m_cf.startswith("tablet=") and tablet_connected is not None:
            want = m_cf[len("tablet=") :].strip()
            if want in ("true", "1", "yes", "connected") and tablet_connected:
                return target
            if want in ("false", "0", "no", "disconnected") and not tablet_connected:
                return target

    # 2. Substring keyword rules (without known prefix)
    for matcher, target in app_profiles.items():
        m = matcher.strip()
        m_cf = m.casefold()
        if m_cf.startswith(prefixes) or not m_cf:
            continue
        if (
            (app_cf and m_cf in app_cf)
            or (cls_cf and m_cf in cls_cf)
            or (title_cf and m_cf in title_cf)
        ):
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
    *,
    ctx: WindowContext | None = None,
) -> str | None:
    if not cfg.auto_switch_by_window:
        return None

    eff_ctx = ctx or WindowContext(app_id=app_id, win_class=win_class)
    if eff_ctx.app_id and eff_ctx.app_id in _IGNORED_APP_IDS:
        return None

    if cfg.auto_switch_require_tablet and not eff_ctx.tablet_connected:
        return None

    target = match_auto_switch_rules(eff_ctx, getattr(cfg, "auto_switch_rules", []))
    if target is None:
        target = match_app_profile(
            eff_ctx.app_id,
            eff_ctx.win_class,
            cfg.app_profiles,
            title=eff_ctx.title,
            workspace=eff_ctx.workspace,
            output=eff_ctx.output,
            tablet_connected=eff_ctx.tablet_connected,
        )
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
            print(
                f"[AUTO-PROFILE] ctx=(app_id={eff_ctx.app_id}, class={eff_ctx.win_class}, "
                f"title={eff_ctx.title!r}, ws={eff_ctx.workspace}, out={eff_ctx.output}, "
                f"tablet={eff_ctx.tablet_connected}) -> '{resolved}'"
            )
        return resolved
    except KeyError:
        return None


async def _query_sway_focused_context() -> WindowContext | None:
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
            return None
        tree = json.loads(stdout.decode("utf-8", errors="ignore"))
        ctx = _find_focused_context(tree)
        if ctx is None:
            return None
        ctx.tablet_connected = await asyncio.to_thread(
            is_physical_tablet_connected, PHYSICAL_TABLET_PREFIX
        )
        return ctx
    except Exception:
        return None


async def _sync_initial_focused_window(
    daemon: KamvasDaemon,
    bridge: Any,
    cfg: DaemonAppConfig,
) -> None:
    ctx = await _query_sway_focused_context()
    if ctx is not None:
        apply_window_profile(daemon, bridge, cfg, ctx.app_id, ctx.win_class, ctx=ctx)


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
                '["window", "workspace"]',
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
                    change = event.get("change")
                    if change not in ("focus", "title", "move"):
                        continue
                    ctx = await _query_sway_focused_context()
                    if ctx is not None:
                        apply_window_profile(
                            daemon, bridge, cfg, ctx.app_id, ctx.win_class, ctx=ctx
                        )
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
