#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import socket
import struct
import subprocess
import threading
import time
import tomllib
from pathlib import Path
from typing import Any, Sequence

_IMPORT_ERROR: Exception | None = None
try:
    import cairo
    import gi

    gi.require_version("Gdk", "3.0")
    gi.require_version("Gtk", "3.0")
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import Gdk, GLib, Gtk, GtkLayerShell  # noqa: E402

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
        show_feedback: bool = True,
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
        self.show_feedback_enabled = bool(show_feedback)
        self.abs_max_x = max(abs_max_x, 1.0)
        self.abs_max_y = max(abs_max_y, 1.0)
        self.rgb = _parse_hex_rgb(color)
        self.opacity = max(0.0, min(1.0, opacity))
        self.width = max(1.0, width)
        self.fade_delay_ms = max(0, fade_delay_ms)

        self._points: list[Point] = []
        self._active_origin: tuple[int, int] | None = None
        self._relative_mode: bool = False
        self._relative_anchor: Point | None = None
        self._relative_anchor_origin: tuple[int, int] | None = None
        self._relative_global_start: Point | None = None
        self._relative_screen_pts: list[Point] = []
        self._relative_cursor_moved: bool = False
        self._relative_cursor_frozen: bool = False
        self._last_cursor_poll: float = 0.0
        self._probe_pending: bool = False
        self._probe_active: bool = False
        self._probe_seq: int = 0
        self._feedback_text: str = ""
        self._feedback_matched: bool = True
        self._lock = threading.Lock()
        self._monitors: list[Gdk.Monitor] = []
        self._surfaces: list[tuple[Gtk.Window, Gtk.DrawingArea, Gdk.Monitor]] = []
        self._probe_windows: list[Gtk.Window] = []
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

    @staticmethod
    def _discover_swaysock() -> str | None:
        env_sock = os.environ.get("SWAYSOCK")
        if env_sock and Path(env_sock).exists():
            return env_sock
        runtime_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        try:
            socks = sorted(
                Path(runtime_dir).glob("sway-ipc.*.sock"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for sock in socks:
                if sock.exists():
                    return str(sock)
        except OSError:
            pass
        return None

    def _sway_ipc_json(self, msg_type: str, ipc_code: int) -> Any:
        sock = self._discover_swaysock()
        if sock:
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                    s.settimeout(0.35)
                    s.connect(sock)
                    s.sendall(b"i3-ipc" + struct.pack("<II", 0, ipc_code))
                    hdr = b""
                    while len(hdr) < 14:
                        chunk = s.recv(14 - len(hdr))
                        if not chunk:
                            break
                        hdr += chunk
                    if len(hdr) == 14 and hdr[:6] == b"i3-ipc":
                        length, _rtype = struct.unpack("<II", hdr[6:14])
                        body = bytearray()
                        while len(body) < length:
                            chunk = s.recv(min(65536, length - len(body)))
                            if not chunk:
                                break
                            body.extend(chunk)
                        if len(body) == length:
                            return json.loads(body.decode("utf-8"))
            except Exception:
                pass
        cmd = ["swaymsg"]
        if sock:
            cmd.extend(["--socket", sock])
        cmd.extend(["-t", msg_type, "-r"])
        raw = subprocess.check_output(cmd, timeout=0.35)
        return json.loads(raw)

    def _detect_focused_origin(self) -> tuple[int, int] | None:
        try:
            outputs = self._sway_ipc_json("get_outputs", 3)
            if isinstance(outputs, list):
                for out in outputs:
                    if isinstance(out, dict) and out.get("focused"):
                        rect = out.get("rect") or {}
                        return (int(rect.get("x", 0)), int(rect.get("y", 0)))
        except Exception:
            pass
        return None

    def _poll_sway_cursor_global(self) -> Point | None:
        try:
            seats = self._sway_ipc_json("get_seats", 101)
        except Exception:
            return None
        if isinstance(seats, list):
            for seat in seats:
                if not isinstance(seat, dict):
                    continue
                cursor = seat.get("cursor")
                if isinstance(cursor, dict) and "x" in cursor and "y" in cursor:
                    try:
                        return (float(cursor["x"]), float(cursor["y"]))
                    except (TypeError, ValueError):
                        continue
        return None

    def _detect_pointer_via_sway(self) -> tuple[tuple[int, int] | None, Point | None]:
        try:
            seats = self._sway_ipc_json("get_seats", 101)
        except Exception:
            return None, None
        gx: float | None = None
        gy: float | None = None
        if isinstance(seats, list):
            for seat in seats:
                if not isinstance(seat, dict):
                    continue
                cursor = seat.get("cursor")
                if isinstance(cursor, dict) and "x" in cursor and "y" in cursor:
                    try:
                        gx = float(cursor["x"])
                        gy = float(cursor["y"])
                        break
                    except (TypeError, ValueError):
                        continue
        if gx is None or gy is None:
            return None, None
        try:
            outputs = self._sway_ipc_json("get_outputs", 3)
            if isinstance(outputs, list):
                for out in outputs:
                    if not isinstance(out, dict) or not out.get("active", True):
                        continue
                    rect = out.get("rect") or {}
                    rx = int(rect.get("x", 0))
                    ry = int(rect.get("y", 0))
                    rw = int(rect.get("width", 0))
                    rh = int(rect.get("height", 0))
                    if rw > 0 and rh > 0 and rx <= gx < (rx + rw) and ry <= gy < (ry + rh):
                        return (rx, ry), (gx - float(rx), gy - float(ry))
        except Exception:
            pass
        return None, None

    def _apply_click_through(self, widget: Gtk.Widget, *_args: object) -> None:
        gdk_win = widget.get_window()
        if gdk_win is not None:
            gdk_win.input_shape_combine_region(cairo.Region(), 0, 0)

    def _destroy_probe_windows(self) -> None:
        self._probe_active = False
        for pwin in self._probe_windows:
            try:
                pwin.destroy()
            except Exception:
                pass
        self._probe_windows.clear()

    def _start_pointer_probe(self, seq: int) -> bool:
        with self._lock:
            if seq != self._probe_seq or not self._relative_mode:
                return False
        self._destroy_probe_windows()
        self._probe_active = True
        for mon in self._monitors:
            pwin = self._create_probe_window(mon)
            self._probe_windows.append(pwin)
            pwin.show_all()
        GLib.timeout_add(90, self._finish_pointer_probe, seq)
        return False

    def _finish_pointer_probe(self, seq: int) -> bool:
        with self._lock:
            if seq != self._probe_seq:
                return False
            self._probe_pending = False
        if self._probe_active:
            self._destroy_probe_windows()
            self._queue_redraw()
        return False

    def _on_pointer_probe(
        self, _widget: Gtk.Widget, event: Gdk.Event, mon: Gdk.Monitor
    ) -> bool:
        if not self._probe_active:
            return False
        geom = mon.get_geometry()
        origin = (int(geom.x), int(geom.y))
        anchor = (float(event.x), float(event.y))
        with self._lock:
            if self._relative_anchor is None:
                self._relative_anchor = anchor
                self._relative_anchor_origin = origin
                self._active_origin = origin
            self._probe_pending = False
        self._destroy_probe_windows()
        self._queue_redraw()
        return False

    def _on_probe_draw(self, _widget: Gtk.DrawingArea, cr: cairo.Context) -> bool:
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0.0, 0.0, 0.0, 0.0)
        cr.paint()
        return False

    def _create_probe_window(self, mon: Gdk.Monitor) -> Gtk.Window:
        win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        win.set_decorated(False)
        win.set_app_paintable(True)
        screen = win.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None:
            win.set_visual(visual)

        GtkLayerShell.init_for_window(win)
        GtkLayerShell.set_layer(win, GtkLayerShell.Layer.OVERLAY)
        GtkLayerShell.set_namespace(win, "kamvas-stroke-probe")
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

        win.add_events(Gdk.EventMask.ENTER_NOTIFY_MASK | Gdk.EventMask.POINTER_MOTION_MASK)
        win.connect("enter-notify-event", self._on_pointer_probe, mon)
        win.connect("motion-notify-event", self._on_pointer_probe, mon)

        area = Gtk.DrawingArea()
        area.connect("draw", self._on_probe_draw)
        win.add(area)
        return win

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
                self._monitors.append(mon)
                self._surfaces.append(self._create_monitor_window(mon))
        Gtk.main()

    def _on_draw(self, widget: Gtk.DrawingArea, cr: cairo.Context, mon: Gdk.Monitor) -> bool:
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0.0, 0.0, 0.0, 0.0)
        cr.paint()

        with self._lock:
            pts: Sequence[Point] = list(self._points)
            active_origin = self._active_origin
            relative_mode = self._relative_mode
            relative_anchor = self._relative_anchor
            relative_anchor_origin = self._relative_anchor_origin
            relative_cursor_moved = self._relative_cursor_moved
            relative_screen_pts: Sequence[Point] = list(self._relative_screen_pts)
            probe_pending = self._probe_pending
            fb_text = self._feedback_text
            fb_matched = self._feedback_matched

        if (self.active_monitor_only or relative_mode) and active_origin is not None:
            geom = mon.get_geometry()
            if (int(geom.x), int(geom.y)) != active_origin:
                return False

        alloc_w = float(widget.get_allocated_width())
        alloc_h = float(widget.get_allocated_height())
        if alloc_w <= 1.0 or alloc_h <= 1.0:
            return False

        cr.set_operator(cairo.OPERATOR_OVER)

        draw_stroke = len(pts) >= 2 and not (relative_mode and relative_anchor is None and probe_pending)
        if draw_stroke:
            if relative_mode:
                if relative_cursor_moved and len(relative_screen_pts) >= 2:
                    mapped = [
                        (
                            max(0.0, min(alloc_w, sx)),
                            max(0.0, min(alloc_h, sy)),
                        )
                        for sx, sy in relative_screen_pts
                    ]
                else:
                    geom = mon.get_geometry()
                    if relative_anchor is not None and (
                        relative_anchor_origin is None
                        or (int(geom.x), int(geom.y)) == relative_anchor_origin
                    ):
                        cx, cy = relative_anchor
                    else:
                        cx, cy = alloc_w * 0.5, alloc_h * 0.5
                    mapped = [
                        (
                            max(0.0, min(alloc_w, cx + x)),
                            max(0.0, min(alloc_h, cy + y)),
                        )
                        for x, y in pts
                    ]
            elif self.active_monitor_only and active_origin is not None:
                mapped = [
                    (
                        max(0.0, min(alloc_w, (x / self.abs_max_x) * alloc_w)),
                        max(0.0, min(alloc_h, (y / self.abs_max_y) * alloc_h)),
                    )
                    for x, y in pts
                ]
            else:
                display = mon.get_display()
                total_w = 0.0
                total_h = 0.0
                for idx in range(display.get_n_monitors()):
                    m = display.get_monitor(idx)
                    if m is not None:
                        g = m.get_geometry()
                        total_w = max(total_w, float(g.x + g.width))
                        total_h = max(total_h, float(g.y + g.height))
                total_w = max(total_w, alloc_w)
                total_h = max(total_h, alloc_h)
                geom = mon.get_geometry()
                mapped = [
                    (
                        (x / self.abs_max_x) * total_w - float(geom.x),
                        (y / self.abs_max_y) * total_h - float(geom.y),
                    )
                    for x, y in pts
                ]

            r, g, b = self.rgb
            cr.set_source_rgba(r, g, b, self.opacity)
            cr.set_line_width(self.width)
            cr.set_line_cap(cairo.LINE_CAP_ROUND)
            cr.set_line_join(cairo.LINE_CAP_ROUND)
            cr.move_to(mapped[0][0], mapped[0][1])
            for px, py in mapped[1:]:
                cr.line_to(px, py)
            cr.stroke()

        if self.show_feedback_enabled and fb_text:
            self._draw_feedback_badge(cr, fb_text, fb_matched)

        return False

    def _draw_feedback_badge(self, cr: cairo.Context, text: str, matched: bool) -> None:
        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(14.0)
        ext = cr.text_extents(text)
        pad_x = 12.0
        pad_y = 8.0
        bx, by = 18.0, 18.0
        bw = ext.width + pad_x * 2.0
        bh = ext.height + pad_y * 2.0
        radius = 8.0

        # Rounded pill background
        cr.new_sub_path()
        cr.arc(bx + bw - radius, by + radius, radius, -1.5708, 0.0)
        cr.arc(bx + bw - radius, by + bh - radius, radius, 0.0, 1.5708)
        cr.arc(bx + radius, by + bh - radius, radius, 1.5708, 3.1416)
        cr.arc(bx + radius, by + radius, radius, 3.1416, 4.7124)
        cr.close_path()
        cr.set_source_rgba(0.06, 0.09, 0.14, 0.84)
        cr.fill_preserve()

        if matched:
            cr.set_source_rgba(0.22, 0.74, 0.97, 0.95)
        else:
            cr.set_source_rgba(0.97, 0.44, 0.44, 0.95)
        cr.set_line_width(1.5)
        cr.stroke()

        cr.set_source_rgba(0.95, 0.97, 1.0, 0.98)
        cr.move_to(bx + pad_x - ext.x_bearing, by + pad_y - ext.y_bearing)
        cr.show_text(text)

    def _queue_redraw(self) -> bool:
        for _win, area, _mon in self._surfaces:
            area.queue_draw()
        return False

    def _clear_now(self) -> bool:
        with self._lock:
            self._points.clear()
            self._feedback_text = ""
            self._relative_anchor = None
            self._relative_anchor_origin = None
            self._relative_global_start = None
            self._relative_screen_pts.clear()
            self._relative_cursor_moved = False
            self._relative_cursor_frozen = False
            self._probe_pending = False
            self._clear_source_id = None
        if self._probe_active:
            self._destroy_probe_windows()
        self._queue_redraw()
        return False

    def _schedule_clear(self) -> bool:
        with self._lock:
            if self._clear_source_id is not None:
                GLib.source_remove(self._clear_source_id)
                self._clear_source_id = None
            delay = self.fade_delay_ms
            if delay <= 0:
                self._points.clear()
                self._feedback_text = ""
                self._relative_anchor = None
                self._relative_anchor_origin = None
                self._relative_global_start = None
                self._relative_screen_pts.clear()
                self._relative_cursor_moved = False
                self._relative_cursor_frozen = False
                self._probe_pending = False
                self._queue_redraw()
                return False
            self._clear_source_id = GLib.timeout_add(delay, self._clear_now)
        return False

    def _cancel_clear(self) -> bool:
        with self._lock:
            if self._clear_source_id is not None:
                GLib.source_remove(self._clear_source_id)
                self._clear_source_id = None
        return False

    def begin_stroke(self, pt: Point, *, relative: bool = False) -> None:
        if not self.enabled:
            return
        sway_origin: tuple[int, int] | None = None
        sway_anchor: Point | None = None
        if relative:
            sway_origin, sway_anchor = self._detect_pointer_via_sway()
        origin = sway_origin or (self._detect_focused_origin() if (self.active_monitor_only or relative) else None)
        need_probe = relative and sway_anchor is None
        global_start: Point | None = None
        if sway_origin is not None and sway_anchor is not None:
            global_start = (float(sway_origin[0]) + sway_anchor[0], float(sway_origin[1]) + sway_anchor[1])
        with self._lock:
            self._points = [pt]
            self._active_origin = origin
            self._relative_mode = relative
            self._relative_anchor = sway_anchor
            self._relative_anchor_origin = sway_origin if sway_anchor is not None else None
            self._relative_global_start = global_start
            self._relative_screen_pts = [sway_anchor] if sway_anchor is not None else []
            self._relative_cursor_moved = False
            self._relative_cursor_frozen = False
            self._last_cursor_poll = time.monotonic()
            self._probe_pending = need_probe
            self._probe_seq += 1
            seq = self._probe_seq
            self._feedback_text = ""
        GLib.idle_add(self._cancel_clear)
        if need_probe:
            GLib.idle_add(self._start_pointer_probe, seq)
        GLib.idle_add(self._queue_redraw)

    def append_point(self, pt: Point) -> None:
        if not self.enabled:
            return
        now = time.monotonic()
        with self._lock:
            self._points.append(pt)
            should_poll = (
                self._relative_mode
                and not self._relative_cursor_frozen
                and self._relative_anchor_origin is not None
                and self._relative_global_start is not None
                and (now - self._last_cursor_poll) >= 0.008
            )
            if should_poll:
                self._last_cursor_poll = now
            origin = self._relative_anchor_origin
            gstart = self._relative_global_start
        if should_poll and origin is not None and gstart is not None:
            cur = self._poll_sway_cursor_global()
            if cur is not None:
                gx, gy = cur
                moved = ((gx - gstart[0]) ** 2 + (gy - gstart[1]) ** 2) ** 0.5
                with self._lock:
                    if moved >= 1.0:
                        self._relative_cursor_moved = True
                        local_pt = (gx - float(origin[0]), gy - float(origin[1]))
                        if not self._relative_screen_pts or self._relative_screen_pts[-1] != local_pt:
                            self._relative_screen_pts.append(local_pt)
                    elif not self._relative_cursor_moved and (pt[0] ** 2 + pt[1] ** 2) ** 0.5 >= 8.0:
                        self._relative_cursor_frozen = True
        GLib.idle_add(self._queue_redraw)

    def end_stroke(self) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._probe_pending = False
        GLib.idle_add(self._destroy_probe_windows)
        GLib.idle_add(self._schedule_clear)

    def show_feedback(self, text: str, *, matched: bool = True) -> None:
        if not self.enabled or not self.show_feedback_enabled:
            return
        with self._lock:
            self._feedback_text = text
            self._feedback_matched = matched
        GLib.idle_add(self._queue_redraw)
        GLib.idle_add(self._schedule_clear)
