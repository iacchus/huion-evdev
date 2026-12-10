#!/usr/bin/env python3

from __future__ import annotations

import asyncio
import datetime
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from dollar_one import DollarOneRecognizer, Point, StrokeTemplate
from stroke_config import StrokeConfig
from stroke_storage import StrokeStorage, append_history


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


@dataclass
class StrokeServerState:
    points: list[Point] = field(default_factory=list)
    active_profile: str = ""
    pending_record: PendingRecording | None = None


class StrokeDatagramProtocol(asyncio.DatagramProtocol):
    def __init__(self, cfg: StrokeConfig, storage: StrokeStorage) -> None:
        self.cfg = cfg
        self.storage = storage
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

        if msg.startswith("RECORD_ARM:"):
            payload = msg[len("RECORD_ARM:") :]
            parts = payload.split("|", 3)
            if len(parts) == 4:
                name, a_type, prof, cmd = parts
                self.state.pending_record = PendingRecording(
                    name=name,
                    action_type=a_type,
                    command=cmd,
                    profile=prof or None,
                )
                print(f"[RECORD ARMED] Draw '{name}' with stylus button now...")
                self._notify("Kamvas Stroke", f"Armed recording: {name}")
            return

        if msg.startswith("START:"):
            _, prof, xy = msg.split(":", 2)
            self.state.active_profile = prof
            self.state.points.clear()
            pt = self._parse_xy(xy)
            if pt:
                self.state.points.append(pt)
            return

        if msg.startswith("PT:"):
            pt = self._parse_xy(msg[3:])
            if pt:
                self.state.points.append(pt)
            return

        if msg.startswith("END:"):
            prof = msg[4:].strip() or self.state.active_profile
            pts = list(self.state.points)
            self.state.points.clear()
            self._finalize_stroke(pts, prof)

    def _finalize_stroke(self, pts: list[Point], profile: str) -> None:
        if len(pts) < self.cfg.min_raw_points:
            return

        if self.state.pending_record is not None:
            rec = self.state.pending_record
            self.state.pending_record = None
            saved = self.storage.save_gesture(
                StrokeTemplate(
                    name=rec.name,
                    points=pts,
                    action_type=rec.action_type,
                    command=rec.command,
                    profile=rec.profile,
                )
            )
            print(f"[SAVED] Template #{saved.id} '{saved.name}' ({len(pts)} pts, profile={saved.profile or 'global'})")
            self._notify("Gesture Saved", f"'{saved.name}' ({len(pts)} pts)")
            return

        all_templates = self.storage.load_all()
        profile_templates = [t for t in all_templates if t.profile and t.profile == profile]
        global_templates = [t for t in all_templates if not t.profile]

        match: StrokeTemplate | None = None
        best_score = 0.0

        for candidate_pool in (profile_templates, global_templates):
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
                "raw_points": len(pts),
                "matched": match.name if match else "Unrecognized",
                "score": round(best_score, 4),
                "command": match.command if match else "",
            },
            limit=self.cfg.history_limit,
        )

        if match is not None:
            print(f"[MATCH] '{match.name}' (score={best_score:.3f}, profile={profile}) -> {match.command}")
            self._notify("Gesture Recognized", f"{match.name} ({best_score:.2f})")
            execute_stroke_action(match)
        else:
            print(f"[MISS] No match (best_score={best_score:.3f}, pts={len(pts)}, profile={profile})")


#  async def run_stroke_server(cfg: StrokeConfig) -> None:
#      sock_path = Path(cfg.socket_path)
#      if sock_path.exists():
#          sock_path.unlink()
#      sock_path.parent.mkdir(parents=True, exist_ok=True)
#
#      storage = StrokeStorage(cfg.gestures_file)
#      loop = asyncio.get_running_loop()
#      transport, _ = await loop.create_unix_datagram_endpoint(
#          lambda: StrokeDatagramProtocol(cfg, storage),
#          local_addr=str(sock_path),
#      )
#      os.chmod(sock_path, 0o660)
#      print(f"[READY] kamvas_stroke listening on {sock_path} | templates={len(storage.load_all())}")
#      try:
#          await asyncio.Future()
#      finally:
#          transport.close()
#          if sock_path.exists():
#              sock_path.unlink()


#  async def run_stroke_server(cfg: StrokeConfig) -> None:
#      sock_path = Path(cfg.socket_path)
#      if sock_path.exists():
#          sock_path.unlink()
#      sock_path.parent.mkdir(parents=True, exist_ok=True)
#
#      storage = StrokeStorage(cfg.gestures_file)
#      loop = asyncio.get_running_loop()
#      transport, _ = await loop.create_unix_datagram_endpoint(
#          lambda: StrokeDatagramProtocol(cfg, storage),
#          remote_addr=None,
#          local_addr=str(sock_path),
#      )
#      os.chmod(sock_path, 0o660)
#      print(f"[READY] kamvas_stroke listening on {sock_path} | templates={len(storage.load_all())}")
#      try:
#          await asyncio.Future()
#      finally:
#          transport.close()
#          if sock_path.exists():
#              sock_path.unlink()

import socket
#  ...

async def run_stroke_server(cfg: StrokeConfig) -> None:
    sock_path = Path(cfg.socket_path)
    if sock_path.exists():
        sock_path.unlink()
    sock_path.parent.mkdir(parents=True, exist_ok=True)

    storage = StrokeStorage(cfg.gestures_file)
    protocol = StrokeDatagramProtocol(cfg, storage)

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
