#!/usr/bin/env python3

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence

Point = tuple[float, float]
PHI = 0.5 * (-1.0 + math.sqrt(5.0))


@dataclass
class StrokeTemplate:
    name: str
    points: list[Point]
    action_type: str = "command"
    command: str = ""
    profile: str | None = None
    id: int | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "points": [[float(x), float(y)] for x, y in self.points],
            "action_type": self.action_type,
            "command": self.command,
            "profile": self.profile,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "StrokeTemplate":
        raw_pts = data.get("points", [])
        pts = [(float(p[0]), float(p[1])) for p in raw_pts]  # type: ignore[index]
        return cls(
            id=int(data["id"]) if data.get("id") is not None else None,
            name=str(data["name"]),
            points=pts,
            action_type=str(data.get("action_type", "command")),
            command=str(data.get("command", "")),
            profile=str(data["profile"]) if data.get("profile") else None,
        )


def _distance(p1: Point, p2: Point) -> float:
    return math.hypot(p2[0] - p1[0], p2[1] - p1[1])


def _path_length(points: Sequence[Point]) -> float:
    return sum(_distance(points[i - 1], points[i]) for i in range(1, len(points)))


def _centroid(points: Sequence[Point]) -> Point:
    n = len(points)
    if n == 0:
        return (0.0, 0.0)
    return (sum(p[0] for p in points) / n, sum(p[1] for p in points) / n)


def resample(points: Sequence[Point], n: int = 64) -> list[Point]:
    """Resample a path into n evenly spaced points along arc length."""
    if len(points) < 2:
        return list(points)
    pts = list(points)
    interval = _path_length(pts) / float(n - 1)
    if interval <= 1e-9:
        return [pts[0]] * n

    accumulated = 0.0
    resampled: list[Point] = [pts[0]]
    i = 1
    while i < len(pts):
        d = _distance(pts[i - 1], pts[i])
        if (accumulated + d) >= interval:
            t = (interval - accumulated) / d
            qx = pts[i - 1][0] + t * (pts[i][0] - pts[i - 1][0])
            qy = pts[i - 1][1] + t * (pts[i][1] - pts[i - 1][1])
            q = (qx, qy)
            resampled.append(q)
            pts.insert(i, q)
            accumulated = 0.0
        else:
            accumulated += d
        i += 1

    while len(resampled) < n:
        resampled.append(pts[-1])
    return resampled[:n]


def indicative_angle(points: Sequence[Point]) -> float:
    cx, cy = _centroid(points)
    return math.atan2(cy - points[0][1], cx - points[0][0])


def rotate_by(points: Sequence[Point], radians: float) -> list[Point]:
    cx, cy = _centroid(points)
    cos_a = math.cos(radians)
    sin_a = math.sin(radians)
    return [
        (
            (p[0] - cx) * cos_a - (p[1] - cy) * sin_a + cx,
            (p[0] - cx) * sin_a + (p[1] - cy) * cos_a + cy,
        )
        for p in points
    ]


def scale_to(points: Sequence[Point], size: float = 250.0) -> list[Point]:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    width = max(max(xs) - min(xs), 1e-6)
    height = max(max(ys) - min(ys), 1e-6)
    return [(p[0] * (size / width), p[1] * (size / height)) for p in points]


def translate_to_origin(points: Sequence[Point]) -> list[Point]:
    cx, cy = _centroid(points)
    return [(p[0] - cx, p[1] - cy) for p in points]


def normalize_stroke(
    points: Sequence[Point],
    *,
    num_points: int = 64,
    square_size: float = 250.0,
    rotation_invariant: bool = False,
) -> list[Point]:
    """Normalize points via resampling, optional rotation, scaling, and centroid translation."""
    if len(points) < 2:
        return []
    pts = resample(points, num_points)
    if rotation_invariant:
        angle = indicative_angle(pts)
        pts = rotate_by(pts, -angle)
    pts = scale_to(pts, square_size)
    pts = translate_to_origin(pts)
    return pts


def path_distance(pts1: Sequence[Point], pts2: Sequence[Point]) -> float:
    n = min(len(pts1), len(pts2))
    if n == 0:
        return float("inf")
    return sum(_distance(pts1[i], pts2[i]) for i in range(n)) / float(n)


def distance_at_angle(pts: Sequence[Point], template: Sequence[Point], radians: float) -> float:
    rotated = rotate_by(pts, radians)
    return path_distance(rotated, template)


def distance_at_best_angle(
    pts: Sequence[Point],
    template: Sequence[Point],
    angle_range_deg: float = 45.0,
    angle_precision_deg: float = 2.0,
) -> float:
    """Golden Section Search over angle_range_deg to find minimum point-to-point distance."""
    a = math.radians(-angle_range_deg)
    b = math.radians(angle_range_deg)
    threshold = math.radians(angle_precision_deg)

    x1 = PHI * a + (1.0 - PHI) * b
    f1 = distance_at_angle(pts, template, x1)
    x2 = (1.0 - PHI) * a + PHI * b
    f2 = distance_at_angle(pts, template, x2)

    while abs(b - a) > threshold:
        if f1 < f2:
            b = x2
            x2 = x1
            f2 = f1
            x1 = PHI * a + (1.0 - PHI) * b
            f1 = distance_at_angle(pts, template, x1)
        else:
            a = x1
            x1 = x2
            f1 = f2
            x2 = (1.0 - PHI) * a + PHI * b
            f2 = distance_at_angle(pts, template, x2)

    return min(f1, f2)


class DollarOneRecognizer:
    """$1 Unistroke Recognizer engine."""

    def __init__(
        self,
        templates: Sequence[StrokeTemplate],
        *,
        num_points: int = 64,
        square_size: float = 250.0,
        match_threshold: float = 0.78,
        rotation_invariant: bool = False,
        angle_range: float = 45.0,
        angle_precision: float = 2.0,
    ) -> None:
        self.num_points = num_points
        self.square_size = square_size
        self.match_threshold = match_threshold
        self.rotation_invariant = rotation_invariant
        self.angle_range = angle_range
        self.angle_precision = angle_precision
        self._half_diag = 0.5 * math.hypot(square_size, square_size)

        self._normalized_templates: list[tuple[StrokeTemplate, list[Point]]] = []
        for tpl in templates:
            norm = normalize_stroke(
                tpl.points,
                num_points=self.num_points,
                square_size=self.square_size,
                rotation_invariant=self.rotation_invariant,
            )
            if norm:
                self._normalized_templates.append((tpl, norm))

    def recognize(self, raw_points: Sequence[Point]) -> tuple[StrokeTemplate | None, float]:
        if not self._normalized_templates or len(raw_points) < 2:
            return None, 0.0

        candidate = normalize_stroke(
            raw_points,
            num_points=self.num_points,
            square_size=self.square_size,
            rotation_invariant=self.rotation_invariant,
        )
        if not candidate:
            return None, 0.0

        best_dist = float("inf")
        best_template: StrokeTemplate | None = None

        for tpl, norm_tpl in self._normalized_templates:
            if self.rotation_invariant:
                dist = distance_at_best_angle(
                    candidate,
                    norm_tpl,
                    angle_range_deg=self.angle_range,
                    angle_precision_deg=self.angle_precision,
                )
            else:
                dist = path_distance(candidate, norm_tpl)

            if dist < best_dist:
                best_dist = dist
                best_template = tpl

        score = max(0.0, 1.0 - (best_dist / self._half_diag))
        if best_template is not None and score >= self.match_threshold:
            return best_template, score
        return None, score
