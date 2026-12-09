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

    num_points: int = 64
    square_size: float = 250.0
    match_threshold: float = 0.78
    min_raw_points: int = 8
    rotation_invariant: bool = False
    angle_range: float = 45.0
    angle_precision: float = 2.0


def load_stroke_config(explicit_path: str | Path | None = None) -> StrokeConfig:
    cfg_path = Path(explicit_path or os.environ.get("KAMVAS_STROKE_CONFIG") or DEFAULT_CONFIG_PATH).expanduser()
    if not cfg_path.exists():
        return StrokeConfig()

    with cfg_path.open("rb") as fh:
        raw = tomllib.load(fh)

    gen = raw.get("general", {})
    rec = raw.get("recognizer", {})

    return StrokeConfig(
        socket_path=str(gen.get("socket_path", "/tmp/kamvas_stroke.sock")),
        gestures_file=Path(str(gen.get("gestures_file", "~/.config/kamvas-stroke/gestures.json"))).expanduser(),
        history_file=Path(str(gen.get("history_file", "~/.config/kamvas-stroke/history.json"))).expanduser(),
        history_limit=int(gen.get("history_limit", 50)),
        notify_enabled=bool(gen.get("notify_enabled", True)),
        num_points=int(rec.get("num_points", 64)),
        square_size=float(rec.get("square_size", 250.0)),
        match_threshold=float(rec.get("match_threshold", 0.78)),
        min_raw_points=int(rec.get("min_raw_points", 8)),
        rotation_invariant=bool(rec.get("rotation_invariant", False)),
        angle_range=float(rec.get("angle_range", 45.0)),
        angle_precision=float(rec.get("angle_precision", 2.0)),
    )
