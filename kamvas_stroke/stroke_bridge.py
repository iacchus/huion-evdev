#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import datetime
import json
import os
import socket
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .dollar_one import DollarOneRecognizer, Point, StrokeTemplate, path_length
from .stroke_config import StrokeConfig
from .stroke_overlay import StrokeOverlayController
from .stroke_storage import StrokeStorage, append_history

_WTYPE_MOD_ALIASES: dict[str, str] = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "lctrl": "ctrl",
    "rctrl": "ctrl",
    "key_leftctrl": "ctrl",
    "key_rightctrl": "ctrl",
    "alt": "alt",
    "lalt": "alt",
    "ralt": "altgr",
    "altgr": "altgr",
    "key_leftalt": "alt",
    "key_rightalt": "altgr",
    "shift": "shift",
    "lshift": "shift",
    "rshift": "shift",
    "key_leftshift": "shift",
    "key_rightshift": "shift",
    "super": "logo",
    "win": "logo",
    "meta": "logo",
    "logo": "logo",
    "key_leftmeta": "logo",
    "key_rightmeta": "logo",
}

_WTYPE_KEY_ALIASES: dict[str, str] = {
    "esc": "Escape",
    "escape": "Escape",
    "enter": "Return",
    "return": "Return",
    "ret": "Return",
    "space": "space",
    "tab": "Tab",
    "backspace": "BackSpace",
    "del": "Delete",
    "delete": "Delete",
    "ins": "Insert",
    "insert": "Insert",
    "home": "Home",
    "end": "End",
    "pageup": "Prior",
    "page_up": "Prior",
    "prior": "Prior",
    "pagedown": "Next",
    "page_down": "Next",
    "next": "Next",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "plus": "plus",
    "minus": "minus",
    "equal": "equal",
    "bracketleft": "bracketleft",
    "bracketright": "bracketright",
}


def _normalize_wtype_mod(token: str) -> str:
    low = token.strip().lower()
    return _WTYPE_MOD_ALIASES.get(low, token.strip())


def _normalize_wtype_key(token: str) -> str:
    raw = token.strip()
    low = raw.lower()
    if low.startswith("key_"):
        low = low[4:]
        raw = raw[4:]
    return _WTYPE_KEY_ALIASES.get(low, raw)


def _resolve_ydotool_keycode(token: str) -> int | None:
    try:
        from evdev import ecodes
    except ImportError:
        return None
    raw = token.strip().upper()
    aliases = {
        "CTRL": "KEY_LEFTCTRL",
        "CONTROL": "KEY_LEFTCTRL",
        "LCTRL": "KEY_LEFTCTRL",
        "RCTRL": "KEY_RIGHTCTRL",
        "ALT": "KEY_LEFTALT",
        "LALT": "KEY_LEFTALT",
        "RALT": "KEY_RIGHTALT",
        "SHIFT": "KEY_LEFTSHIFT",
        "LSHIFT": "KEY_LEFTSHIFT",
        "RSHIFT": "KEY_RIGHTSHIFT",
        "SUPER": "KEY_LEFTMETA",
        "WIN": "KEY_LEFTMETA",
        "META": "KEY_LEFTMETA",
        "LOGO": "KEY_LEFTMETA",
        "RETURN": "KEY_ENTER",
        "ESCAPE": "KEY_ESC",
        "PRIOR": "KEY_PAGEUP",
        "NEXT": "KEY_PAGEDOWN",
    }
    name = aliases.get(raw, raw if raw.startswith("KEY_") else f"KEY_{raw}")
    code = getattr(ecodes, name, None)
    return int(code) if isinstance(code, int) else None


def _find_focused_node(node: dict[str, Any]) -> dict[str, Any] | None:
    if node.get("focused") is True:
        return node
    for key in ("nodes", "floating_nodes"):
        for child in node.get(key, []) or []:
            found = _find_focused_node(child)
            if found is not None:
                return found
    return None


def _get_focused_window_identifiers() -> tuple[str | None, str | None]:
    """Return (app_id, x11_class) of the currently focused Sway window."""
    try:
        out = subprocess.check_output(
            ["swaymsg", "-t", "get_tree"],
            stderr=subprocess.DEVNULL,
            timeout=1.0,
        )
        tree = json.loads(out.decode("utf-8", errors="ignore"))
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return None, None

    focused = _find_focused_node(tree)
    if focused is None:
        return None, None
    app_id = focused.get("app_id")
    app_id_str = str(app_id).strip() if app_id else None
    win_props = focused.get("window_properties") or {}
    x11_class = win_props.get("class")
    class_str = str(x11_class).strip() if x11_class else None
    return app_id_str, class_str


def _match_app_template(
    profile_rule: str,
    focused_app_id: str | None,
    focused_class: str | None,
) -> bool:
    if focused_app_id and profile_rule.startswith("app_id="):
        target = profile_rule[len("app_id=") :].strip()
        return bool(target) and target.casefold() == focused_app_id.casefold()
    if focused_class and profile_rule.startswith("class="):
        target = profile_rule[len("class=") :].strip()
        return bool(target) and target.casefold() == focused_class.casefold()
    return False


def execute_stroke_action(match: StrokeTemplate, *, key_backend: str = "wtype") -> None:
    if not match.command:
        return
    if match.action_type == "command":
        subprocess.Popen(match.command, shell=True)
    elif match.action_type == "text":
        subprocess.Popen(["wtype", match.command])
    elif match.action_type == "key":
        keys = [k.strip() for k in match.command.split("+") if k.strip()]
        if not keys:
            return

        if key_backend == "ydotool":
            codes = [_resolve_ydotool_keycode(k) for k in keys]
            if all(c is not None for c in codes):
                seq: list[str] = [f"{c}:1" for c in codes if c is not None]
                seq.extend(f"{c}:0" for c in reversed(codes) if c is not None)
                subprocess.Popen(["ydotool", "key", *seq])
                return

        args = ["wtype"]
        for mod in keys[:-1]:
            args.extend(["-M", _normalize_wtype_mod(mod)])
        args.extend(["-k", _normalize_wtype_key(keys[-1])])
        for mod in reversed(keys[:-1]):
            args.extend(["-m", _normalize_wtype_mod(mod)])
        subprocess.Popen(args)


def _split_profile_button(raw: str) -> tuple[str, str | None]:
    raw = raw.strip()
    if "@" in raw:
        prof, maybe_btn = raw.rsplit("@", 1)
        btn_up = maybe_btn.strip().upper()
        if btn_up.startswith(("BTN_", "KEY_")):
            return prof.strip(), btn_up
    return raw, None


@dataclass
class PendingRecording:
    name: str
    action_type: str
    command: str
    profile: str | None
    replace: bool = False
    target_id: int | None = None
    button: str | None = None


@dataclass
class StrokeServerState:
    points: list[Point] = field(default_factory=list)
    active_profile: str = ""
    active_button: str | None = None
    pending_record: PendingRecording | None = None


class StrokeDatagramProtocol:
    def __init__(
        self,
        cfg: StrokeConfig,
        storage: StrokeStorage,
        overlay: StrokeOverlayController | None = None,
    ) -> None:
        self.cfg = cfg
        self.storage = storage
        self.overlay = overlay
        self.state = StrokeServerState()

    def _notify(self, title: str, body: str) -> None:
        if not self.cfg.notify_enabled:
            return
        subprocess.Popen(["notify-send", "-t", "1000", "-a", "KamvasStroke", title, body])

    def _parse_xy(self, raw: str) -> Point | None:
        try:
            xs, ys = raw.split(",", 1)
            return (float(xs), float(ys))
        except ValueError:
            return None

    def datagram_received(self, data: bytes, addr: tuple[str, int] | str) -> None:
        msg = data.decode("utf-8", errors="ignore").strip()
        if not msg:
            return

        # RECORD_ARM:<name>|<action_type>|<profile>|<command>[|<button>]
        # RECORD_REPLACE:<name>|<action_type>|<profile>|<command>[|<id>[|<button>]]
        if msg.startswith("RECORD_ARM:") or msg.startswith("RECORD_REPLACE:"):
            replace = msg.startswith("RECORD_REPLACE:")
            prefix = "RECORD_REPLACE:" if replace else "RECORD_ARM:"
            payload = msg[len(prefix) :]
            parts = payload.split("|", 5 if replace else 4)
            if len(parts) >= 4:
                name, a_type, prof, cmd = parts[0], parts[1], parts[2], parts[3]
                target_id = None
                rec_button: str | None = None
                if replace:
                    if len(parts) >= 5 and parts[4].isdigit():
                        target_id = int(parts[4])
                    if len(parts) >= 6 and parts[5].strip():
                        rec_button = parts[5].strip().upper()
                else:
                    if len(parts) >= 5 and parts[4].strip():
                        rec_button = parts[4].strip().upper()
                self.state.pending_record = PendingRecording(
                    name=name,
                    action_type=a_type,
                    command=cmd,
                    profile=prof or None,
                    replace=replace,
                    target_id=target_id,
                    button=rec_button,
                )
                mode_lbl = "replace" if replace else "add example"
                btn_lbl = f" [{rec_button}]" if rec_button else ""
                if self.cfg.verbose:
                    print(f"[RECORD ARMED ({mode_lbl})] Draw '{name}'{btn_lbl} now...")
                self._notify("Kamvas Stroke", f"Armed ({mode_lbl}): {name}{btn_lbl}")
            return

        if msg.startswith("META:"):
            if self.overlay is not None:
                payload = msg[len("META:") :]
                abs_bounds: tuple[float, float, float, float] | None = None
                pointer_scope: str | None = None
                tablet_output: str | None = None
                for field_item in payload.split("|"):
                    if "=" not in field_item:
                        continue
                    k, v = field_item.split("=", 1)
                    k = k.strip().lower()
                    v = v.strip()
                    if k == "abs":
                        nums = [p.strip() for p in v.split(",")]
                        if len(nums) == 4:
                            try:
                                abs_bounds = (
                                    float(nums[0]),
                                    float(nums[1]),
                                    float(nums[2]),
                                    float(nums[3]),
                                )
                            except ValueError:
                                pass
                    elif k == "scope":
                        pointer_scope = v
                    elif k == "output":
                        tablet_output = v
                self.overlay.set_stylus_meta(
                    abs_bounds=abs_bounds,
                    pointer_scope=pointer_scope,
                    tablet_output=tablet_output,
                )
            return

        if msg.startswith(("START:", "MOUSE_START:")):
            is_mouse = msg.startswith("MOUSE_START:")
            _, prof_raw, xy = msg.split(":", 2)
            prof, btn = _split_profile_button(prof_raw)
            self.state.active_profile = prof
            self.state.active_button = btn
            self.state.points.clear()
            pt = self._parse_xy(xy)
            if pt:
                self.state.points.append(pt)
                if self.overlay is not None:
                    self.overlay.begin_stroke(pt, relative=is_mouse)
            return

        if msg.startswith(("PT:", "MOUSE_PT:")):
            raw_xy = msg.split(":", 1)[1]
            pt = self._parse_xy(raw_xy)
            if pt:
                if not self.state.points or self.state.points[-1] != pt:
                    self.state.points.append(pt)
                if self.overlay is not None:
                    self.overlay.append_point(pt)
            return

        if msg.startswith(("END:", "MOUSE_END:")):
            raw_prof = msg.split(":", 1)[1].strip()
            prof, btn = _split_profile_button(raw_prof) if raw_prof else (self.state.active_profile, self.state.active_button)
            if not prof:
                prof = self.state.active_profile
            if btn is None:
                btn = self.state.active_button
            pts = list(self.state.points)
            self.state.points.clear()
            self.state.active_button = None
            if self.overlay is not None:
                self.overlay.end_stroke()
            self._finalize_stroke(pts, prof, btn)

    def _finalize_stroke(self, pts: list[Point], profile: str, trigger_button: str | None = None) -> None:
        if len(pts) < self.cfg.min_raw_points:
            return
        if self.cfg.min_stroke_length > 0.0 and path_length(pts) < self.cfg.min_stroke_length:
            return

        if self.state.pending_record is not None:
            rec = self.state.pending_record
            self.state.pending_record = None
            saved = self.storage.save_gesture(
                StrokeTemplate(
                    id=rec.target_id,
                    name=rec.name,
                    points=pts,
                    action_type=rec.action_type,
                    command=rec.command,
                    profile=rec.profile,
                    button=rec.button,
                ),
                replace=rec.replace,
            )
            btn_info = f", button={saved.button}" if saved.button else ""
            if self.cfg.verbose:
                print(
                    f"[SAVED] Template #{saved.id} '{saved.name}' "
                    f"({len(pts)} pts, profile={saved.profile or 'global'}{btn_info})"
                )
            self._notify("Gesture Saved", f"'{saved.name}' #{saved.id} ({len(pts)} pts)")
            if self.overlay is not None:
                self.overlay.show_feedback(f"Saved: {saved.name}", matched=True)
            return

        all_templates = self.storage.load_all()
        has_app_rules = any(
            t.profile and t.profile.startswith(("app_id=", "class=")) for t in all_templates
        )
        focused_app_id, focused_class = (
            _get_focused_window_identifiers() if has_app_rules else (None, None)
        )

        app_templates = [
            t
            for t in all_templates
            if t.profile
            and t.profile.startswith(("app_id=", "class="))
            and _match_app_template(t.profile, focused_app_id, focused_class)
        ]

        prof_cf = profile.casefold()
        profile_templates = [
            t
            for t in all_templates
            if t.profile
            and not t.profile.startswith(("app_id=", "class="))
            and t.profile.casefold() == prof_cf
        ]
        global_templates = [t for t in all_templates if not t.profile]

        btn_up = trigger_button.upper() if trigger_button else None
        candidate_pools: list[list[StrokeTemplate]] = []
        for scope_pool in (app_templates, profile_templates, global_templates):
            if not scope_pool:
                continue
            if btn_up:
                btn_specific = [t for t in scope_pool if t.button and t.button.upper() == btn_up]
                if btn_specific:
                    candidate_pools.append(btn_specific)
            any_btn = [t for t in scope_pool if not t.button]
            if any_btn:
                candidate_pools.append(any_btn)

        match: StrokeTemplate | None = None
        best_score = 0.0
        for candidate_pool in candidate_pools:
            recognizer = DollarOneRecognizer(
                candidate_pool,
                num_points=self.cfg.num_points,
                square_size=self.cfg.square_size,
                match_threshold=self.cfg.match_threshold,
                rotation_invariant=self.cfg.rotation_invariant,
                angle_range=self.cfg.angle_range,
                angle_precision=self.cfg.angle_precision,
            )
            m, sc = recognizer.recognize(pts)
            if sc > best_score:
                best_score = sc
            if m is not None:
                match = m
                best_score = sc
                break

        append_history(
            self.cfg.history_file,
            {
                "timestamp": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "profile": profile,
                "button": btn_up or "",
                "raw_points": len(pts),
                "matched": match.name if match else "Unrecognized",
                "score": round(best_score, 4),
                "command": match.command if match else "",
            },
            limit=self.cfg.history_limit,
        )

        if match is not None:
            if self.cfg.verbose:
                print(
                    f"[MATCH] '{match.name}' (#{match.id}, score={best_score:.3f}, "
                    f"profile={profile}, target={match.profile or 'global'}) -> {match.command}"
                )
            self._notify("Gesture Recognized", f"{match.name} ({best_score:.2f})")
            if self.overlay is not None:
                self.overlay.show_feedback(f"✓ {match.name} ({best_score:.2f})", matched=True)
            execute_stroke_action(match, key_backend=self.cfg.key_backend)
        else:
            if self.cfg.verbose:
                print(
                    f"[MISS] No match (best_score={best_score:.3f}, "
                    f"pts={len(pts)}, profile={profile})"
                )
            if self.overlay is not None:
                self.overlay.show_feedback(f"✗ No match ({best_score:.2f})", matched=False)


async def run_stroke_server(cfg: StrokeConfig) -> None:
    sock_path = Path(cfg.socket_path)
    if sock_path.exists():
        sock_path.unlink()
    sock_path.parent.mkdir(parents=True, exist_ok=True)

    storage = StrokeStorage(cfg.gestures_file)
    overlay = StrokeOverlayController(
        enabled=cfg.overlay_enabled,
        monitor_name=cfg.overlay_monitor,
        tablet_output=cfg.overlay_tablet_output,
        active_monitor_only=cfg.overlay_active_monitor_only,
        show_feedback=cfg.overlay_show_feedback,
        abs_max_x=cfg.abs_max_x,
        abs_max_y=cfg.abs_max_y,
        color=cfg.overlay_color,
        opacity=cfg.overlay_opacity,
        width=cfg.overlay_width,
        fade_delay_ms=cfg.overlay_fade_delay_ms,
    )
    overlay.start_background_thread()

    protocol = StrokeDatagramProtocol(cfg, storage, overlay=overlay)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    sock.bind(str(sock_path))
    sock.setblocking(False)
    os.chmod(sock_path, 0o660)

    loop = asyncio.get_running_loop()

    def _on_readable() -> None:
        while True:
            try:
                data, addr = sock.recvfrom(65536)
            except BlockingIOError:
                break
            except OSError:
                break
            if not data:
                break
            protocol.datagram_received(data, addr or str(sock_path))

    loop.add_reader(sock.fileno(), _on_readable)
    print(f"[READY] kamvas_stroke listening on {sock_path} | templates={len(storage.load_all())}")
    try:
        await asyncio.Future()
    finally:
        loop.remove_reader(sock.fileno())
        sock.close()
