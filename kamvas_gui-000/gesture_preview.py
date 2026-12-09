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


def render_stroke_pixbuf(
    points: Sequence[Point],
    size: int = 56,
    stroke_rgba: tuple[float, float, float, float] = (0.22, 0.74, 0.97, 1.0),
) -> GdkPixbuf.Pixbuf:
    """Render a gesture path into a GdkPixbuf thumbnail with start dot and end arrow."""
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
    ctx = cairo.Context(surface)

    # Subtle background and border
    ctx.set_source_rgba(0.12, 0.14, 0.18, 0.9)
    ctx.rectangle(0, 0, size, size)
    ctx.fill()

    ctx.set_source_rgba(0.3, 0.34, 0.42, 0.6)
    ctx.set_line_width(1.0)
    ctx.rectangle(0.5, 0.5, size - 1, size - 1)
    ctx.stroke()

    if len(points) < 2:
        return Gdk.pixbuf_get_from_surface(surface, 0, 0, size, size)

    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)

    width = max(max_x - min_x, 1e-6)
    height = max(max_y - min_y, 1e-6)
    pad = 8.0
    usable = max(1.0, size - 2.0 * pad)
    scale = min(usable / width, usable / height)

    off_x = (size - width * scale) * 0.5
    off_y = (size - height * scale) * 0.5

    def to_px(pt: Point) -> Point:
        return (off_x + (pt[0] - min_x) * scale, off_y + (pt[1] - min_y) * scale)

    mapped = [to_px(p) for p in points]

    # Path
    ctx.set_source_rgba(*stroke_rgba)
    ctx.set_line_width(2.4)
    ctx.set_line_cap(cairo.LINE_CAP_ROUND)
    ctx.set_line_join(cairo.LINE_JOIN_ROUND)
    ctx.move_to(*mapped[0])
    for x, y in mapped[1:]:
        ctx.line_to(x, y)
    ctx.stroke()

    # Start dot (green)
    sx, sy = mapped[0]
    ctx.set_source_rgba(0.29, 0.87, 0.50, 1.0)
    ctx.arc(sx, sy, 3.0, 0, 2.0 * math.pi)
    ctx.fill()

    # End arrowhead
    ex, ey = mapped[-1]
    prev_x, prev_y = mapped[-2]
    for p in reversed(mapped[:-1]):
        if math.hypot(ex - p[0], ey - p[1]) >= 2.0:
            prev_x, prev_y = p
            break
    angle = math.atan2(ey - prev_y, ex - prev_x)
    arrow_len = 6.0
    ctx.set_source_rgba(*stroke_rgba)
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
