#!/usr/bin/env python3
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_CONFIG_PATH = Path.home() / ".config/kamvas-stroke/config.toml"


@dataclass
class StrokeConfig:
    socket_path: str = "/tmp/kamvas_stroke.sock"
    gestures_file: Path = Path.home() / ".config/kamvas-stroke/gestures.json"
    history_file: Path = Path.home() / ".config/kamvas-stroke/history.json"
    history_limit: int = 50
    notify_enabled: bool = True
    key_backend: str = "wtype"  # "wtype" | "ydotool"
    verbose: bool = False

    num_points: int = 64
    square_size: float = 250.0
    match_threshold: float = 0.78
    min_raw_points: int = 2
    min_stroke_length: float = 0.0
    rotation_invariant: bool = False
    angle_range: float = 45.0
    angle_precision: float = 2.0

    overlay_enabled: bool = True
    overlay_monitor: str = ""
    overlay_tablet_output: str = ""
    overlay_active_monitor_only: bool = True
    overlay_show_feedback: bool = True
    abs_max_x: float = 3840000.0
    abs_max_y: float = 1080000.0
    overlay_color: str = "#38bdf8"
    overlay_opacity: float = 1.0
    overlay_width: float = 1.5
    overlay_fade_delay_ms: int = 800


def load_stroke_config(explicit_path: str | Path | None = None) -> StrokeConfig:
    cfg_path = Path(
        explicit_path or os.environ.get("KAMVAS_STROKE_CONFIG") or DEFAULT_CONFIG_PATH
    ).expanduser()

    if not cfg_path.exists():
        return StrokeConfig()

    with cfg_path.open("rb") as fh:
        raw = tomllib.load(fh)

    gen = raw.get("general", {})
    rec = raw.get("recognizer", {})
    ov = raw.get("overlay", {})

    key_backend = str(gen.get("key_backend", "wtype")).strip().lower()
    if key_backend not in ("wtype", "ydotool"):
        key_backend = "wtype"

    return StrokeConfig(
        socket_path=str(gen.get("socket_path", "/tmp/kamvas_stroke.sock")),
        gestures_file=Path(str(gen.get("gestures_file", "~/.config/kamvas-stroke/gestures.json"))).expanduser(),
        history_file=Path(str(gen.get("history_file", "~/.config/kamvas-stroke/history.json"))).expanduser(),
        history_limit=int(gen.get("history_limit", 50)),
        notify_enabled=bool(gen.get("notify_enabled", True)),
        key_backend=key_backend,
        verbose=bool(gen.get("verbose", False)),
        num_points=int(rec.get("num_points", 64)),
        square_size=float(rec.get("square_size", 250.0)),
        match_threshold=float(rec.get("match_threshold", 0.78)),
        min_raw_points=int(rec.get("min_raw_points", 2)),
        min_stroke_length=float(rec.get("min_stroke_length", 0.0)),
        rotation_invariant=bool(rec.get("rotation_invariant", False)),
        angle_range=float(rec.get("angle_range", 45.0)),
        angle_precision=float(rec.get("angle_precision", 2.0)),
        overlay_enabled=bool(ov.get("enabled", True)),
        overlay_monitor=str(ov.get("monitor", "")),
        overlay_tablet_output=str(ov.get("tablet_output", "")),
        overlay_active_monitor_only=bool(ov.get("active_monitor_only", True)),
        overlay_show_feedback=bool(ov.get("show_feedback", True)),
        abs_max_x=float(ov.get("abs_max_x", 3840000.0)),
        abs_max_y=float(ov.get("abs_max_y", 1080000.0)),
        overlay_color=str(ov.get("color", "#38bdf8")),
        overlay_opacity=float(ov.get("opacity", 1.0)),
        overlay_width=float(ov.get("width", 1.5)),
        overlay_fade_delay_ms=int(ov.get("fade_delay_ms", 800)),
    )
