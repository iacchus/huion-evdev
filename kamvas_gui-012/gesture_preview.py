#!/usr/bin/env python3
from __future__ import annotations

import math
from typing import Sequence

import cairo
import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf  # noqa: E402

Point = tuple[float, float]


def _rounded_rect(ctx: cairo.Context, x: float, y: float, w: float, h: float, r: float) -> None:
    ctx.new_sub_path()
    ctx.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    ctx.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    ctx.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    ctx.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    ctx.close_path()


def render_stroke_pixbuf(
    points: Sequence[Point],
    size: int = 58,
    stroke_rgba: tuple[float, float, float, float] = (0.22, 0.74, 0.97, 1.0),
) -> GdkPixbuf.Pixbuf:
    """Render a gesture path into a rounded dark-slate GdkPixbuf thumbnail."""
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
    ctx = cairo.Context(surface)

    # Rounded card background matching eww/Sway dark palette (#181825)
    _rounded_rect(ctx, 1.0, 1.0, size - 2.0, size - 2.0, 8.0)
    ctx.set_source_rgba(0.094, 0.094, 0.145, 0.96)
    ctx.fill_preserve()

    ctx.set_source_rgba(0.24, 0.27, 0.36, 0.75)
    ctx.set_line_width(1.0)
    ctx.stroke()

    # Subtle center crosshair guides
    mid = size * 0.5
    ctx.set_source_rgba(0.35, 0.40, 0.52, 0.18)
    ctx.set_line_width(1.0)
    ctx.move_to(6.0, mid)
    ctx.line_to(size - 6.0, mid)
    ctx.move_to(mid, 6.0)
    ctx.line_to(mid, size - 6.0)
    ctx.stroke()

    if len(points) < 2:
        return Gdk.pixbuf_get_from_surface(surface, 0, 0, size, size)

    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)

    width = max(max_x - min_x, 1e-6)
    height = max(max_y - min_y, 1e-6)
    pad = 9.0
    usable = max(1.0, size - 2.0 * pad)
    scale = min(usable / width, usable / height)

    off_x = (size - width * scale) * 0.5
    off_y = (size - height * scale) * 0.5

    def to_px(pt: Point) -> Point:
        return (off_x + (pt[0] - min_x) * scale, off_y + (pt[1] - min_y) * scale)

    mapped = [to_px(p) for p in points]

    # Soft outer glow
    ctx.set_source_rgba(stroke_rgba[0], stroke_rgba[1], stroke_rgba[2], 0.22)
    ctx.set_line_width(5.2)
    ctx.set_line_cap(cairo.LINE_CAP_ROUND)
    ctx.set_line_join(cairo.LINE_CAP_ROUND)
    ctx.move_to(*mapped[0])
    for x, y in mapped[1:]:
        ctx.line_to(x, y)
    ctx.stroke()

    # Main stroke path
    ctx.set_source_rgba(*stroke_rgba)
    ctx.set_line_width(2.3)
    ctx.move_to(*mapped[0])
    for x, y in mapped[1:]:
        ctx.line_to(x, y)
    ctx.stroke()

    # Start dot (green with dark outline)
    sx, sy = mapped[0]
    ctx.set_source_rgba(0.09, 0.10, 0.15, 0.95)
    ctx.arc(sx, sy, 4.0, 0, 2.0 * math.pi)
    ctx.fill()
    ctx.set_source_rgba(0.29, 0.87, 0.50, 1.0)
    ctx.arc(sx, sy, 2.7, 0, 2.0 * math.pi)
    ctx.fill()

    # End arrowhead
    ex, ey = mapped[-1]
    prev_x, prev_y = mapped[-2]
    for p in reversed(mapped[:-1]):
        if math.hypot(ex - p[0], ey - p[1]) >= 2.0:
            prev_x, prev_y = p
            break
    angle = math.atan2(ey - prev_y, ex - prev_x)
    arrow_len = 6.5
    ctx.set_source_rgba(*stroke_rgba)
    ctx.set_line_width(2.1)
    ctx.move_to(ex, ey)
    ctx.line_to(
        ex - arrow_len * math.cos(angle - math.pi / 6),
        ey - arrow_len * math.sin(angle - math.pi / 6),
    )
    ctx.move_to(ex, ey)
    ctx.line_to(
        ex - arrow_len * math.cos(angle + math.pi / 6),
        ey - arrow_len * math.sin(angle + math.pi / 6),
    )
    ctx.stroke()

    return Gdk.pixbuf_get_from_surface(surface, 0, 0, size, size)
