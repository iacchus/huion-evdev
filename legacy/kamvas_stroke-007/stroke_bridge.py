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

from dollar_one import DollarOneRecognizer, Point, StrokeTemplate
from stroke_config import StrokeConfig
from stroke_overlay import StrokeOverlayController
from stroke_storage import StrokeStorage, append_history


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
    if not focused:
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


def execute_stroke_action(match: StrokeTemplate) -> None:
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
        args = ["wtype"]
        for mod in keys[:-1]:
            args.extend(["-M", mod])
        args.extend(["-k", keys[-1]])
        for mod in reversed(keys[:-1]):
            args.extend(["-m", mod])
        subprocess.Popen(args)


@dataclass
class PendingRecording:
    name: str
    action_type: str
    command: str
    profile: str | None
    replace: bool = False
    target_id: int | None = None


@dataclass
class StrokeServerState:
    points: list[Point] = field(default_factory=list)
    active_profile: str = ""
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

        # RECORD_ARM:<name>|<action_type>|<profile>|<command>
        # RECORD_REPLACE:<name>|<action_type>|<profile>|<command>[|<id>]
        if msg.startswith("RECORD_ARM:") or msg.startswith("RECORD_REPLACE:"):
            replace = msg.startswith("RECORD_REPLACE:")
            prefix = "RECORD_REPLACE:" if replace else "RECORD_ARM:"
            payload = msg[len(prefix) :]
            parts = payload.split("|", 4)
            if len(parts) >= 4:
                name, a_type, prof, cmd = parts[0], parts[1], parts[2], parts[3]
                target_id = int(parts[4]) if len(parts) == 5 and parts[4].isdigit() else None
                self.state.pending_record = PendingRecording(
                    name=name,
                    action_type=a_type,
                    command=cmd,
                    profile=prof or None,
                    replace=replace,
                    target_id=target_id,
                )
                mode_lbl = "replace" if replace else "add example"
                print(f"[RECORD ARMED ({mode_lbl})] Draw '{name}' with stylus button now...")
                self._notify("Kamvas Stroke", f"Armed ({mode_lbl}): {name}")
            return

        if msg.startswith("START:"):
            _, prof, xy = msg.split(":", 2)
            self.state.active_profile = prof
            self.state.points.clear()
            pt = self._parse_xy(xy)
            if pt:
                self.state.points.append(pt)
                if self.overlay is not None:
                    self.overlay.begin_stroke(pt)
            return

        if msg.startswith("PT:"):
            pt = self._parse_xy(msg[3:])
            if pt:
                self.state.points.append(pt)
                if self.overlay is not None:
                    self.overlay.append_point(pt)
            return

        if msg.startswith("END:"):
            prof = msg[4:].strip() or self.state.active_profile
            pts = list(self.state.points)
            self.state.points.clear()
            if self.overlay is not None:
                self.overlay.end_stroke()
            self._finalize_stroke(pts, prof)

    def _finalize_stroke(self, pts: list[Point], profile: str) -> None:
        if len(pts) < self.cfg.min_raw_points:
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
                ),
                replace=rec.replace,
            )
            print(
                f"[SAVED] Template #{saved.id} '{saved.name}' "
                f"({len(pts)} pts, profile={saved.profile or 'global'})"
            )
            self._notify("Gesture Saved", f"'{saved.name}' #{saved.id} ({len(pts)} pts)")
            return

        all_templates = self.storage.load_all()
        has_app_rules = any(
            t.profile and t.profile.startswith(("app_id=", "class="))
            for t in all_templates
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

        match: StrokeTemplate | None = None
        best_score = 0.0
        for candidate_pool in (app_templates, profile_templates, global_templates):
            if not candidate_pool:
                continue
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
                "window": focused_app_id or focused_class or "",
                "raw_points": len(pts),
                "matched": match.name if match else "Unrecognized",
                "score": round(best_score, 4),
                "command": match.command if match else "",
            },
            limit=self.cfg.history_limit,
        )

        if match is not None:
            print(
                f"[MATCH] '{match.name}' (#{match.id}, score={best_score:.3f}, "
                f"profile={profile}, target={match.profile or 'global'}) -> {match.command}"
            )
            self._notify("Gesture Recognized", f"{match.name} ({best_score:.2f})")
            execute_stroke_action(match)
        else:
            print(
                f"[MISS] No match (best_score={best_score:.3f}, "
                f"pts={len(pts)}, profile={profile})"
            )


async def run_stroke_server(cfg: StrokeConfig) -> None:
    sock_path = Path(cfg.socket_path)
    if sock_path.exists():
        sock_path.unlink()
    sock_path.parent.mkdir(parents=True, exist_ok=True)

    storage = StrokeStorage(cfg.gestures_file)
    overlay = StrokeOverlayController(
        enabled=cfg.overlay_enabled,
        monitor_name=cfg.overlay_monitor,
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
        if sock_path.exists():
            sock_path.unlink()
