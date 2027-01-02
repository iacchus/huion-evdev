#!/usr/bin/env python3
from __future__ import annotations

import json
import math
import os
import socket
import struct
import subprocess
import threading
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


def _output_matches_query(out: dict[str, Any], query: str) -> bool:
    q = query.strip().lower()
    if not q:
        return False
    name = str(out.get("name") or "").strip().lower()
    make = str(out.get("make") or "").strip().lower()
    model = str(out.get("model") or "").strip().lower()
    serial = str(out.get("serial") or "").strip().lower()
    full_desc = " ".join(part for part in (make, model, serial) if part).strip()
    if q in (name, model, full_desc):
        return True
    return q in name or (bool(full_desc) and q in full_desc)


class StrokeOverlayController:
    """Thread-safe GTK3 Layer Shell transparent stroke trail with live pointer tracking."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        monitor_name: str = "",
        tablet_output: str = "",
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
        self.tablet_output = tablet_output
        self.active_monitor_only = (
            _read_config_active_monitor_only()
            if active_monitor_only is None
            else bool(active_monitor_only)
        )
        self.show_feedback_enabled = bool(show_feedback)
        self.abs_min_x = 0.0
        self.abs_max_x = max(abs_max_x, 1.0)
        self.abs_min_y = 0.0
        self.abs_max_y = max(abs_max_y, 1.0)
        self.rgb = _parse_hex_rgb(color)
        self.opacity = max(0.0, min(1.0, opacity))
        self.width = max(1.0, width)
        self.fade_delay_ms = max(0, fade_delay_ms)

        # Optional per-stroke stylus metadata sent by kamvas_daemon (META:...)
        self._meta_abs_bounds: tuple[float, float, float, float] | None = None
        self._meta_pointer_scope: str = ""
        self._meta_tablet_output: str = ""

        self._points: list[Point] = []
        self._active_origin: tuple[int, int] | None = None
        self._effective_active_monitor_only: bool = self.active_monitor_only
        self._stylus_bounds: tuple[float, float, float, float] = (
            self.abs_min_x,
            self.abs_max_x,
            self.abs_min_y,
            self.abs_max_y,
        )

        self._relative_mode: bool = False
        self._relative_anchor: Point | None = None
        self._relative_anchor_origin: tuple[int, int] | None = None
        self._relative_screen_pts: list[Point] = []
        self._relative_cursor_moved: bool = False
        self._probe_pending: bool = False

        # Live input capture state (GTK main thread only except _capture_seq under _lock)
        self._capture_active: bool = False
        self._capture_seq: int = 0
        self._rebase_sent_seq: int = -1
        self._rebase_pending_wins: set[Gtk.Window] = set()

        self._feedback_text: str = ""
        self._feedback_matched: bool = True
        self._lock = threading.Lock()
        self._display: Gdk.Display | None = None
        self._monitors: list[Gdk.Monitor] = []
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

    def set_stylus_meta(
        self,
        *,
        abs_bounds: tuple[float, float, float, float] | None = None,
        pointer_scope: str | None = None,
        tablet_output: str | None = None,
    ) -> None:
        with self._lock:
            if abs_bounds is not None:
                min_x, max_x, min_y, max_y = abs_bounds
                if max_x > min_x and max_y > min_y:
                    self._meta_abs_bounds = (float(min_x), float(max_x), float(min_y), float(max_y))
            if pointer_scope is not None:
                self._meta_pointer_scope = pointer_scope.strip().lower()
            if tablet_output is not None:
                self._meta_tablet_output = tablet_output.strip()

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

    def _sway_ipc_command(self, command: str) -> bool:
        sock = self._discover_swaysock()
        payload = command.encode("utf-8")
        if sock:
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                    s.settimeout(0.25)
                    s.connect(sock)
                    s.sendall(b"i3-ipc" + struct.pack("<II", len(payload), 0) + payload)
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
                            return True
            except Exception:
                pass
        cmd = ["swaymsg"]
        if sock:
            cmd.extend(["--socket", sock])
        cmd.append(command)
        try:
            subprocess.run(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=0.35,
                check=False,
            )
            return True
        except Exception:
            return False

    def _get_sway_outputs(self) -> list[dict[str, Any]]:
        try:
            outputs = self._sway_ipc_json("get_outputs", 3)
            if isinstance(outputs, list):
                return [out for out in outputs if isinstance(out, dict) and out.get("active", True)]
        except Exception:
            pass
        return []

    def _detect_output_origin_by_query(self, query: str) -> tuple[int, int] | None:
        if not query.strip():
            return None
        for out in self._get_sway_outputs():
            if _output_matches_query(out, query):
                rect = out.get("rect") or {}
                return (int(rect.get("x", 0)), int(rect.get("y", 0)))
        return None

    def _detect_focused_origin(self) -> tuple[int, int] | None:
        for out in self._get_sway_outputs():
            if out.get("focused"):
                rect = out.get("rect") or {}
                return (int(rect.get("x", 0)), int(rect.get("y", 0)))
        return None

    def _matches_monitor(self, mon: Gdk.Monitor) -> bool:
        query = self.monitor_name.strip().lower()
        if not query:
            return True
        model = (mon.get_model() or "").lower()
        manuf = (mon.get_manufacturer() or "").lower()
        if model and model != "unknown":
            if query == model or query in model or query in f"{manuf} {model}":
                return True
        # SwayFX 0.6.1 / GTK3 Wayland often reports 'Unknown' for model/manufacturer.
        geom = mon.get_geometry()
        mon_rect = (int(geom.x), int(geom.y), int(geom.width), int(geom.height))
        for out in self._get_sway_outputs():
            rect = out.get("rect") or {}
            out_rect = (
                int(rect.get("x", 0)),
                int(rect.get("y", 0)),
                int(rect.get("width", 0)),
                int(rect.get("height", 0)),
            )
            if out_rect == mon_rect and _output_matches_query(out, query):
                return True
        return False

    def _apply_input_region(self, win: Gtk.Window, mon: Gdk.Monitor, *, capture: bool) -> None:
        gdk_win = win.get_window()
        if gdk_win is None:
            return
        if capture:
            w = int(gdk_win.get_width())
            h = int(gdk_win.get_height())
            if w <= 1 or h <= 1:
                geom = mon.get_geometry()
                w = int(geom.width)
                h = int(geom.height)
            region = cairo.Region(cairo.RectangleInt(0, 0, max(1, w), max(1, h)))
        else:
            region = cairo.Region()
        gdk_win.input_shape_combine_region(region, 0, 0)

    def _sync_input_shape(self, win: Gtk.Window, *_args: object) -> None:
        mon: Gdk.Monitor | None = None
        for s_win, _area, s_mon in self._surfaces:
            if s_win is win:
                mon = s_mon
                break
        if mon is None:
            gdk_win = win.get_window()
            if gdk_win is not None and not self._capture_active:
                gdk_win.input_shape_combine_region(cairo.Region(), 0, 0)
            return
        self._apply_input_region(win, mon, capture=self._capture_active)

    def _on_win_size_allocate(self, win: Gtk.Window, _alloc: object, mon: Gdk.Monitor) -> None:
        if self._capture_active:
            self._apply_input_region(win, mon, capture=True)

    def _begin_pointer_capture(self, seq: int) -> bool:
        with self._lock:
            if seq != self._capture_seq or not self._relative_mode:
                return False
        self._capture_active = True
        self._rebase_sent_seq = -1
        self._rebase_pending_wins = {win for win, _area, _mon in self._surfaces}
        for win, area, mon in self._surfaces:
            self._apply_input_region(win, mon, capture=True)
            area.queue_draw()
        if self._display is not None:
            self._display.flush()
        # Fallback timers in case a frame commit takes longer or the first IPC rebase races.
        GLib.timeout_add(16, self._send_cursor_rebase, seq)
        GLib.timeout_add(45, self._retry_cursor_rebase, seq)
        GLib.timeout_add(95, self._finish_probe_wait, seq)
        return False

    def _send_cursor_rebase(self, seq: int) -> bool:
        with self._lock:
            if seq != self._capture_seq or self._relative_anchor is not None:
                return False
        if not self._capture_active:
            return False
        if self._rebase_sent_seq == seq:
            return False
        self._rebase_sent_seq = seq
        self._rebase_pending_wins.clear()
        self._sway_ipc_command("seat - cursor move 0 0")
        return False

    def _retry_cursor_rebase(self, seq: int) -> bool:
        with self._lock:
            if seq != self._capture_seq or self._relative_anchor is not None:
                return False
        if not self._capture_active:
            return False
        self._sway_ipc_command("seat - cursor move 0 0")
        return False

    def _finish_probe_wait(self, seq: int) -> bool:
        with self._lock:
            if seq != self._capture_seq:
                return False
            was_pending = self._probe_pending
            self._probe_pending = False
        if was_pending:
            self._queue_redraw()
        return False

    def _end_pointer_capture(self) -> bool:
        if not self._capture_active and not self._rebase_pending_wins:
            return False
        self._capture_active = False
        self._rebase_pending_wins.clear()
        for win, area, mon in self._surfaces:
            self._apply_input_region(win, mon, capture=False)
            area.queue_draw()
        if self._display is not None:
            self._display.flush()
        return False

    def _on_pointer_event(
        self, _widget: Gtk.Widget, event: Gdk.Event, mon: Gdk.Monitor
    ) -> bool:
        if not self._capture_active:
            return False
        geom = mon.get_geometry()
        origin = (int(geom.x), int(geom.y))
        local_pt = (float(event.x), float(event.y))
        global_pt = (float(origin[0]) + local_pt[0], float(origin[1]) + local_pt[1])
        with self._lock:
            if not self._relative_mode:
                return False
            if self._relative_anchor is None:
                self._relative_anchor = local_pt
                self._relative_anchor_origin = origin
                self._active_origin = origin
                self._relative_screen_pts = [global_pt]
                self._probe_pending = False
            else:
                if not self._relative_screen_pts or self._relative_screen_pts[-1] != global_pt:
                    self._relative_screen_pts.append(global_pt)
                g0x, g0y = self._relative_screen_pts[0]
                if math.hypot(global_pt[0] - g0x, global_pt[1] - g0y) >= 1.0:
                    self._relative_cursor_moved = True
                self._active_origin = origin
        self._queue_redraw()
        return False

    def _create_monitor_window(
        self, mon: Gdk.Monitor
    ) -> tuple[Gtk.Window, Gtk.DrawingArea, Gdk.Monitor]:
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

        win.add_events(Gdk.EventMask.ENTER_NOTIFY_MASK | Gdk.EventMask.POINTER_MOTION_MASK)
        win.connect("enter-notify-event", self._on_pointer_event, mon)
        win.connect("motion-notify-event", self._on_pointer_event, mon)
        win.connect("size-allocate", self._on_win_size_allocate, mon)

        area = Gtk.DrawingArea()
        area.connect("draw", self._on_draw, mon)
        win.add(area)
        win.connect("realize", self._sync_input_shape)
        win.connect("map", self._sync_input_shape)
        win.show_all()
        self._apply_input_region(win, mon, capture=self._capture_active)
        return (win, area, mon)

    def _add_monitor(self, mon: Gdk.Monitor) -> None:
        if any(existing is mon for existing in self._monitors):
            return
        if not self._matches_monitor(mon):
            return
        self._monitors.append(mon)
        entry = self._create_monitor_window(mon)
        self._surfaces.append(entry)
        if self._capture_active:
            win, area, _m = entry
            self._apply_input_region(win, mon, capture=True)
            self._rebase_pending_wins.add(win)
            area.queue_draw()
            if self._display is not None:
                self._display.flush()

    def _remove_monitor(self, mon: Gdk.Monitor) -> None:
        removed_origin: tuple[int, int] | None = None
        try:
            g = mon.get_geometry()
            removed_origin = (int(g.x), int(g.y))
        except Exception:
            pass

        kept_surfaces: list[tuple[Gtk.Window, Gtk.DrawingArea, Gdk.Monitor]] = []
        for win, area, s_mon in self._surfaces:
            if s_mon is mon:
                self._rebase_pending_wins.discard(win)
                try:
                    win.destroy()
                except Exception:
                    pass
            else:
                kept_surfaces.append((win, area, s_mon))
        self._surfaces = kept_surfaces
        self._monitors = [m for m in self._monitors if m is not mon]

        if removed_origin is not None:
            with self._lock:
                if self._active_origin == removed_origin:
                    self._active_origin = None
                if self._relative_anchor_origin == removed_origin:
                    self._relative_anchor_origin = None
        self._queue_redraw()

    def _on_monitor_added(self, _display: Gdk.Display, mon: Gdk.Monitor) -> None:
        self._add_monitor(mon)

    def _on_monitor_removed(self, _display: Gdk.Display, mon: Gdk.Monitor) -> None:
        self._remove_monitor(mon)

    def _run_gtk(self) -> None:
        Gdk.threads_init()
        Gtk.init([])
        display = Gdk.Display.get_default()
        if display is None:
            return
        self._display = display
        for idx in range(display.get_n_monitors()):
            mon = display.get_monitor(idx)
            if mon is not None:
                self._add_monitor(mon)
        display.connect("monitor-added", self._on_monitor_added)
        display.connect("monitor-removed", self._on_monitor_removed)
        Gtk.main()

    def _on_draw(self, widget: Gtk.DrawingArea, cr: cairo.Context, mon: Gdk.Monitor) -> bool:
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0.0, 0.0, 0.0, 0.0)
        cr.paint()

        if self._capture_active and self._rebase_pending_wins:
            top = widget.get_toplevel()
            if isinstance(top, Gtk.Window) and top in self._rebase_pending_wins:
                self._rebase_pending_wins.discard(top)
                if not self._rebase_pending_wins and self._rebase_sent_seq != self._capture_seq:
                    seq = self._capture_seq
                    GLib.timeout_add(4, self._send_cursor_rebase, seq)

        with self._lock:
            pts: Sequence[Point] = list(self._points)
            active_origin = self._active_origin
            eff_active_only = self._effective_active_monitor_only
            abs_min_x, abs_max_x, abs_min_y, abs_max_y = self._stylus_bounds
            relative_mode = self._relative_mode
            relative_anchor = self._relative_anchor
            relative_anchor_origin = self._relative_anchor_origin
            relative_cursor_moved = self._relative_cursor_moved
            relative_screen_pts: Sequence[Point] = list(self._relative_screen_pts)
            probe_pending = self._probe_pending
            fb_text = self._feedback_text
            fb_matched = self._feedback_matched

        alloc_w = float(widget.get_allocated_width())
        alloc_h = float(widget.get_allocated_height())
        if alloc_w <= 1.0 or alloc_h <= 1.0:
            return False

        geom = mon.get_geometry()
        mon_origin = (int(geom.x), int(geom.y))
        is_primary_target = (
            (active_origin is not None and mon_origin == active_origin)
            or (active_origin is None and bool(self._surfaces) and self._surfaces[0][2] is mon)
        )

        live_rel_track = relative_mode and relative_cursor_moved and len(relative_screen_pts) >= 2
        if not live_rel_track and (eff_active_only or relative_mode) and active_origin is not None:
            if mon_origin != active_origin:
                return False

        cr.set_operator(cairo.OPERATOR_OVER)

        draw_stroke = (
            live_rel_track
            or (len(pts) >= 2 and not (relative_mode and relative_anchor is None and probe_pending))
        )
        if draw_stroke:
            if relative_mode:
                if live_rel_track:
                    # Global coordinates let the stroke flow seamlessly across monitors.
                    mapped = [
                        (gx - float(geom.x), gy - float(geom.y))
                        for gx, gy in relative_screen_pts
                    ]
                else:
                    if relative_anchor is not None and (
                        relative_anchor_origin is None or mon_origin == relative_anchor_origin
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
            else:
                span_x = max(abs_max_x - abs_min_x, 1.0)
                span_y = max(abs_max_y - abs_min_y, 1.0)
                if eff_active_only and active_origin is not None:
                    mapped = [
                        (
                            max(0.0, min(alloc_w, ((x - abs_min_x) / span_x) * alloc_w)),
                            max(0.0, min(alloc_h, ((y - abs_min_y) / span_y) * alloc_h)),
                        )
                        for x, y in pts
                    ]
                else:
                    display = mon.get_display()
                    min_x: float | None = None
                    min_y: float | None = None
                    max_x: float | None = None
                    max_y: float | None = None
                    for idx in range(display.get_n_monitors()):
                        m = display.get_monitor(idx)
                        if m is not None:
                            g = m.get_geometry()
                            gx0 = float(g.x)
                            gy0 = float(g.y)
                            gx1 = gx0 + float(g.width)
                            gy1 = gy0 + float(g.height)
                            min_x = gx0 if min_x is None else min(min_x, gx0)
                            min_y = gy0 if min_y is None else min(min_y, gy0)
                            max_x = gx1 if max_x is None else max(max_x, gx1)
                            max_y = gy1 if max_y is None else max(max_y, gy1)
                    if min_x is None or min_y is None or max_x is None or max_y is None:
                        min_x, min_y = float(geom.x), float(geom.y)
                        total_w, total_h = alloc_w, alloc_h
                    else:
                        total_w = max(max_x - min_x, alloc_w)
                        total_h = max(max_y - min_y, alloc_h)
                    mapped = [
                        (
                            min_x + ((x - abs_min_x) / span_x) * total_w - float(geom.x),
                            min_y + ((y - abs_min_y) / span_y) * total_h - float(geom.y),
                        )
                        for x, y in pts
                    ]

            if len(mapped) >= 2:
                r, g, b = self.rgb
                cr.set_source_rgba(r, g, b, self.opacity)
                cr.set_line_width(self.width)
                cr.set_line_cap(cairo.LINE_CAP_ROUND)
                cr.set_line_join(cairo.LINE_CAP_ROUND)
                cr.move_to(mapped[0][0], mapped[0][1])
                for px, py in mapped[1:]:
                    cr.line_to(px, py)
                cr.stroke()

        if self.show_feedback_enabled and fb_text and is_primary_target:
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
            self._clear_source_id = None
            if self._capture_active:
                return False
            self._points.clear()
            self._feedback_text = ""
            self._relative_anchor = None
            self._relative_anchor_origin = None
            self._relative_screen_pts.clear()
            self._relative_cursor_moved = False
            self._probe_pending = False
        self._queue_redraw()
        return False

    def _schedule_clear(self) -> bool:
        with self._lock:
            if self._clear_source_id is not None:
                GLib.source_remove(self._clear_source_id)
                self._clear_source_id = None
            delay = self.fade_delay_ms
            if delay <= 0:
                if not self._capture_active:
                    self._points.clear()
                    self._feedback_text = ""
                    self._relative_anchor = None
                    self._relative_anchor_origin = None
                    self._relative_screen_pts.clear()
                    self._relative_cursor_moved = False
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

    def _resolve_stylus_mapping(self) -> tuple[bool, tuple[int, int] | None, tuple[float, float, float, float]]:
        with self._lock:
            meta_bounds = self._meta_abs_bounds
            meta_scope = self._meta_pointer_scope
            meta_output = self._meta_tablet_output

        bounds = meta_bounds or (self.abs_min_x, self.abs_max_x, self.abs_min_y, self.abs_max_y)
        target_output_query = meta_output or self.tablet_output or self.monitor_name

        if meta_scope == "both":
            return False, None, bounds
        if meta_scope == "tablet":
            origin = self._detect_output_origin_by_query(target_output_query)
            if origin is None and self.monitor_name:
                origin = self._detect_output_origin_by_query(self.monitor_name)
            if origin is None:
                origin = self._detect_focused_origin()
            return True, origin, bounds

        if self.active_monitor_only:
            origin = None
            if self.monitor_name:
                origin = self._detect_output_origin_by_query(self.monitor_name)
            if origin is None and self.tablet_output:
                origin = self._detect_output_origin_by_query(self.tablet_output)
            if origin is None:
                origin = self._detect_focused_origin()
            return True, origin, bounds

        return False, None, bounds

    def begin_stroke(self, pt: Point, *, relative: bool = False) -> None:
        if not self.enabled:
            return
        if relative:
            eff_active_only = True
            origin = self._detect_focused_origin()
            bounds = (self.abs_min_x, self.abs_max_x, self.abs_min_y, self.abs_max_y)
        else:
            eff_active_only, origin, bounds = self._resolve_stylus_mapping()

        with self._lock:
            self._points = [pt]
            self._active_origin = origin
            self._effective_active_monitor_only = eff_active_only
            self._stylus_bounds = bounds
            self._relative_mode = relative
            self._relative_anchor = None
            self._relative_anchor_origin = None
            self._relative_screen_pts = []
            self._relative_cursor_moved = False
            self._probe_pending = relative
            self._capture_seq += 1
            seq = self._capture_seq
            self._feedback_text = ""

        GLib.idle_add(self._cancel_clear)
        if relative:
            GLib.idle_add(self._begin_pointer_capture, seq)
        else:
            GLib.idle_add(self._end_pointer_capture)
        GLib.idle_add(self._queue_redraw)

    def append_point(self, pt: Point) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._points.append(pt)
            skip_redraw = (
                self._relative_mode
                and self._relative_cursor_moved
                and len(self._relative_screen_pts) >= 2
            )
        if not skip_redraw:
            GLib.idle_add(self._queue_redraw)

    def end_stroke(self) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._probe_pending = False
            self._capture_seq += 1
        GLib.idle_add(self._end_pointer_capture)
        GLib.idle_add(self._schedule_clear)

    def show_feedback(self, text: str, *, matched: bool = True) -> None:
        if not self.enabled or not self.show_feedback_enabled:
            return
        with self._lock:
            self._feedback_text = text
            self._feedback_matched = matched
        GLib.idle_add(self._queue_redraw)
        GLib.idle_add(self._schedule_clear)
