#true!/usr/bin/env python3
from __future__ import annotations

import threading
from typing import Sequence

try:
    import cairo
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import Gdk, GLib, Gtk, GtkLayerShell

    HAS_OVERLAY_DEPS = True
except (ImportError, ValueError):
    HAS_OVERLAY_DEPS = False

Point = tuple[float, float]


def _parse_hex_rgb(hex_color: str) -> tuple[float, float, float]:
    h = hex_color.strip().lstrip("#")
    if len(h) != 6:
        return (0.22, 0.74, 0.97)
    return (int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0)


class StrokeOverlayController:
    """Thread-safe GTK3 Layer Shell transparent click-through stroke trail."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        monitor_name: str = "",
        abs_max_x: float = 32767.0,
        abs_max_y: float = 32767.0,
        color: str = "#38bdf8",
        opacity: float = 0.9,
        width: float = 4.0,
        fade_delay_ms: int = 220,
    ) -> None:
        self.enabled = enabled and HAS_OVERLAY_DEPS
        self.monitor_name = monitor_name
        self.abs_max_x = max(abs_max_x, 1.0)
        self.abs_max_y = max(abs_max_y, 1.0)
        self.rgb = _parse_hex_rgb(color)
        self.opacity = max(0.0, min(1.0, opacity))
        self.width = max(1.0, width)
        self.fade_delay_ms = max(0, fade_delay_ms)

        self._points: list[Point] = []
        self._lock = threading.Lock()
        self._window: Gtk.Window | None = None
        self._drawing_area: Gtk.DrawingArea | None = None
        self._clear_source_id: int | None = None

        if enabled and not HAS_OVERLAY_DEPS:
            print("[WARN] Overlay disabled: install gtk3, gtk-layer-shell, python-gobject, python-cairo.")

    def start_background_thread(self) -> None:
        if not self.enabled:
            return
        thread = threading.Thread(target=self._run_gtk, name="kamvas-stroke-overlay", daemon=True)
        thread.start()

    def _find_target_monitor(self, display: Gdk.Display) -> Gdk.Monitor | None:
        if not self.monitor_name:
            return None
        for idx in range(display.get_n_monitors()):
            mon = display.get_monitor(idx)
            if mon and mon.get_model() == self.monitor_name:
                return mon
        return None

    def _run_gtk(self) -> None:
        Gtk.init([])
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

        display = Gdk.Display.get_default()
        if display is not None:
            target_mon = self._find_target_monitor(display)
            if target_mon is not None:
                GtkLayerShell.set_monitor(win, target_mon)

        area = Gtk.DrawingArea()
        area.connect("draw", self._on_draw)
        win.add(area)

        def _make_click_through(widget: Gtk.Widget) -> None:
            gdk_win = widget.get_window()
            if gdk_win is not None:
                gdk_win.input_shape_combine_region(cairo.Region(), 0, 0)

        win.connect("realize", _make_click_through)
        self._window = win
        self._drawing_area = area
        win.show_all()
        Gtk.main()

    def _on_draw(self, widget: Gtk.DrawingArea, cr: cairo.Context) -> bool:
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0.0, 0.0, 0.0, 0.0)
        cr.paint()

        with self._lock:
            pts: Sequence[Point] = list(self._points)

        if len(pts) < 2:
            return False

        w = float(widget.get_allocated_width())
        h = float(widget.get_allocated_height())
        scaled = [((px / self.abs_max_x) * w, (py / self.abs_max_y) * h) for px, py in pts]

        cr.set_operator(cairo.OPERATOR_OVER)
        cr.set_source_rgba(self.rgb[0], self.rgb[1], self.rgb[2], self.opacity)
        cr.set_line_width(self.width)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)

        cr.move_to(scaled[0][0], scaled[0][1])
        for sx, sy in scaled[1:]:
            cr.line_to(sx, sy)
        cr.stroke()

        # Highlight start point
        cr.arc(scaled[0][0], scaled[0][1], self.width * 1.3, 0, 6.2831853)
        cr.fill()
        return False

    def _queue_redraw(self) -> bool:
        if self._drawing_area is not None:
            self._drawing_area.queue_draw()
        return False

    def begin_stroke(self, pt: Point) -> None:
        if not self.enabled:
            return
        with self._lock:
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
