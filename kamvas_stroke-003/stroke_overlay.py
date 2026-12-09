#!/usr/bin/env python3

from __future__ import annotations

import json
import subprocess
import threading
import tomllib
from pathlib import Path
from typing import Sequence

_IMPORT_ERROR: Exception | None = None

try:
    import cairo
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import Gdk, GLib, Gtk, GtkLayerShell

    HAS_OVERLAY_DEPS = True
except Exception as exc:
    _IMPORT_ERROR = exc
    HAS_OVERLAY_DEPS = False

Point = tuple[float, float]


def _parse_hex_rgb(hex_color: str) -> tuple[float, float, float]:
    h = hex_color.strip().lstrip("#")
    if len(h) != 6:
        return (0.22, 0.74, 0.97)
    return (int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0)


def _read_config_active_monitor_only() -> bool:
    for candidate in (Path("config.toml"), Path(__file__).with_name("config.toml")):
        if candidate.is_file():
            try:
                data = tomllib.loads(candidate.read_text(encoding="utf-8"))
                return bool(data.get("overlay", {}).get("active_monitor_only", False))
            except Exception:
                return False
    return False


class StrokeOverlayController:
    """Thread-safe GTK3 Layer Shell transparent click-through stroke trail."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        monitor_name: str = "",
        active_monitor_only: bool | None = None,
        abs_max_x: float = 3840000.0,
        abs_max_y: float = 1080000.0,
        color: str = "#38bdf8",
        opacity: float = 0.9,
        width: float = 4.0,
        fade_delay_ms: int = 220,
    ) -> None:
        self.enabled = enabled and HAS_OVERLAY_DEPS
        self.monitor_name = monitor_name
        self.active_monitor_only = (
            _read_config_active_monitor_only()
            if active_monitor_only is None
            else bool(active_monitor_only)
        )
        self.abs_max_x = max(abs_max_x, 1.0)
        self.abs_max_y = max(abs_max_y, 1.0)
        self.rgb = _parse_hex_rgb(color)
        self.opacity = max(0.0, min(1.0, opacity))
        self.width = max(1.0, width)
        self.fade_delay_ms = max(0, fade_delay_ms)

        self._points: list[Point] = []
        self._active_origin: tuple[int, int] | None = None
        self._lock = threading.Lock()
        self._surfaces: list[tuple[Gtk.Window, Gtk.DrawingArea, Gdk.Monitor]] = []
        self._clear_source_id: int | None = None

        if enabled and not HAS_OVERLAY_DEPS:
            print(
                f"[WARN] Overlay disabled ({_IMPORT_ERROR}): "
                "install gtk3, gtk-layer-shell, python-gobject, python-cairo."
            )

    def start_background_thread(self) -> None:
        if not self.enabled:
            return
        thread = threading.Thread(target=self._run_gtk, name="kamvas-stroke-overlay", daemon=True)
        thread.start()

    def _matches_monitor(self, mon: Gdk.Monitor) -> bool:
        query = self.monitor_name.strip().lower()
        if not query:
            return True
        model = (mon.get_model() or "").lower()
        manuf = (mon.get_manufacturer() or "").lower()
        return query == model or query in model or query in f"{manuf} {model}"

    def _detect_focused_origin(self) -> tuple[int, int] | None:
        try:
            raw = subprocess.check_output(["swaymsg", "-t", "get_outputs", "-r"], timeout=0.15)
            outputs = json.loads(raw)
            for out in outputs:
                if out.get("focused"):
                    rect = out.get("rect") or {}
                    return (int(rect.get("x", 0)), int(rect.get("y", 0)))
        except Exception:
            pass
        return None

    def _apply_click_through(self, widget: Gtk.Widget, *_args: object) -> None:
        gdk_win = widget.get_window()
        if gdk_win is not None:
            gdk_win.input_shape_combine_region(cairo.Region(), 0, 0)

    def _create_monitor_window(self, mon: Gdk.Monitor) -> tuple[Gtk.Window, Gtk.DrawingArea, Gdk.Monitor]:
        win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        win.set_decorated(False)
        win.set_app_paintable(True)

        screen = win.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None:
            win.set_visual(visual)

        GtkLayerShell.init_for_window(win)
        GtkLayerShell.set_layer(win, GtkLayerShell.Layer.OVERLAY)
        GtkLayerShell.set_namespace(win, "kamvas-stroke-overlay")
        GtkLayerShell.set_keyboard_mode(win, GtkLayerShell.KeyboardMode.NONE)
        GtkLayerShell.set_exclusive_zone(win, -1)
        for edge in (
            GtkLayerShell.Edge.TOP,
            GtkLayerShell.Edge.BOTTOM,
            GtkLayerShell.Edge.LEFT,
            GtkLayerShell.Edge.RIGHT,
        ):
            GtkLayerShell.set_anchor(win, edge, True)
        GtkLayerShell.set_monitor(win, mon)

        area = Gtk.DrawingArea()
        area.connect("draw", self._on_draw, mon)
        win.add(area)

        win.connect("realize", self._apply_click_through)
        win.connect("map", self._apply_click_through)
        win.show_all()
        self._apply_click_through(win)
        return (win, area, mon)

    def _run_gtk(self) -> None:
        Gdk.threads_init()
        Gtk.init([])
        display = Gdk.Display.get_default()
        if display is None:
            return

        for idx in range(display.get_n_monitors()):
            mon = display.get_monitor(idx)
            if mon is not None and self._matches_monitor(mon):
                self._surfaces.append(self._create_monitor_window(mon))

        Gtk.main()

    def _on_draw(self, widget: Gtk.DrawingArea, cr: cairo.Context, mon: Gdk.Monitor) -> bool:
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0.0, 0.0, 0.0, 0.0)
        cr.paint()

        with self._lock:
            pts: Sequence[Point] = list(self._points)
            active_origin = self._active_origin

        if len(pts) < 2:
            return False

        if self.active_monitor_only and active_origin is not None:
            geom = mon.get_geometry()
            if (int(geom.x), int(geom.y)) != active_origin:
                return False

        alloc_w = float(widget.get_allocated_width())
        alloc_h = float(widget.get_allocated_height())
        scaled = [((px / self.abs_max_x) * alloc_w, (py / self.abs_max_y) * alloc_h) for px, py in pts]

        cr.set_operator(cairo.OPERATOR_OVER)
        cr.set_source_rgba(self.rgb[0], self.rgb[1], self.rgb[2], self.opacity)
        cr.set_line_width(self.width)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)

        cr.move_to(scaled[0][0], scaled[0][1])
        for sx, sy in scaled[1:]:
            cr.line_to(sx, sy)
        cr.stroke()

        cr.arc(scaled[0][0], scaled[0][1], self.width * 1.3, 0, 6.2831853)
        cr.fill()
        return False

    def _queue_redraw(self) -> bool:
        for _win, area, _mon in self._surfaces:
            area.queue_draw()
        return False

    def begin_stroke(self, pt: Point) -> None:
        if not self.enabled:
            return
        origin = self._detect_focused_origin() if self.active_monitor_only else None
        with self._lock:
            self._active_origin = origin
            self._points = [pt]
        GLib.idle_add(self._cancel_pending_clear)
        GLib.idle_add(self._queue_redraw)

    def append_point(self, pt: Point) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._points.append(pt)
        GLib.idle_add(self._queue_redraw)

    def end_stroke(self) -> None:
        if not self.enabled:
            return
        GLib.idle_add(self._schedule_clear)

    def _cancel_pending_clear(self) -> bool:
        if self._clear_source_id is not None:
            GLib.source_remove(self._clear_source_id)
            self._clear_source_id = None
        return False

    def _schedule_clear(self) -> bool:
        self._cancel_pending_clear()
        if self.fade_delay_ms == 0:
            self._clear_now()
        else:
            self._clear_source_id = GLib.timeout_add(self.fade_delay_ms, self._clear_now)
        return False

    def _clear_now(self) -> bool:
        self._clear_source_id = None
        with self._lock:
            self._points.clear()
        self._queue_redraw()
        return False
