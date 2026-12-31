#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import tomllib
from pathlib import Path
from typing import Any

import click
import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk  # noqa: E402

from .gesture_preview import render_stroke_pixbuf
from .profile_editor import DEFAULT_DAEMON_CONFIG_PATH, ProfileEditorTab
from .tray_icon import KamvasTrayIcon
from .ui_theme import apply_kamvas_theme, disable_scroll_value_change

DEFAULT_CONFIG_PATH = Path.home() / ".config/kamvas-stroke/config.toml"
DEFAULT_GESTURES_PATH = Path.home() / ".config/kamvas-stroke/gestures.json"
DEFAULT_HISTORY_PATH = Path.home() / ".config/kamvas-stroke/history.json"
DEFAULT_SOCKET_PATH = "/tmp/kamvas_stroke.sock"
DEFAULT_PROFILES = ("Krita", "Desktop")
APP_ID = "org.iacchus.kamvas_stroke_gui"
DND_TARGETS = [Gtk.TargetEntry.new("text/plain", Gtk.TargetFlags.SAME_APP, 0)]

_MODIFIER_KEYVALS = {
    Gdk.KEY_Shift_L,
    Gdk.KEY_Shift_R,
    Gdk.KEY_Control_L,
    Gdk.KEY_Control_R,
    Gdk.KEY_Alt_L,
    Gdk.KEY_Alt_R,
    Gdk.KEY_Super_L,
    Gdk.KEY_Super_R,
    Gdk.KEY_Meta_L,
    Gdk.KEY_Meta_R,
    Gdk.KEY_Hyper_L,
    Gdk.KEY_Hyper_R,
    Gdk.KEY_ISO_Level3_Shift,
    Gdk.KEY_Caps_Lock,
    Gdk.KEY_Num_Lock,
}


def _extract_window_matcher(node: dict[str, Any]) -> str | None:
    app_id = node.get("app_id")
    if app_id and str(app_id).strip():
        return f"app_id={str(app_id).strip()}"
    win_props = node.get("window_properties") or {}
    x11_class = win_props.get("class")
    if x11_class and str(x11_class).strip():
        return f"class={str(x11_class).strip()}"
    return None


def _list_sway_windows() -> list[tuple[str, str]]:
    """Return deduplicated [(matcher, display_label), ...] for open Sway windows."""
    try:
        out = subprocess.check_output(
            ["swaymsg", "-t", "get_tree"],
            stderr=subprocess.DEVNULL,
            timeout=1.5,
        )
        tree = json.loads(out.decode("utf-8", errors="ignore"))
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return []

    seen: set[str] = set()
    results: list[tuple[str, str]] = []
    my_pid = os.getpid()

    def _walk(node: dict[str, Any]) -> None:
        if node.get("type") in ("con", "floating_con"):
            if node.get("pid") != my_pid and node.get("app_id") != APP_ID:
                matcher = _extract_window_matcher(node)
                if matcher and matcher.casefold() not in seen:
                    seen.add(matcher.casefold())
                    title = str(node.get("name") or "").strip()
                    if len(title) > 42:
                        title = title[:39] + "..."
                    label = f"{matcher}  ({title})" if title else matcher
                    results.append((matcher, label))
        for key in ("nodes", "floating_nodes"):
            for child in node.get(key, []) or []:
                _walk(child)

    _walk(tree)
    return results


class AddApplicationDialog(Gtk.Dialog):
    """Easystroke-style dialog to select an app via Sway window click, list, or manual entry."""

    def __init__(self, parent: Gtk.Window) -> None:
        super().__init__(title="Add Application", transient_for=parent, flags=0)
        self.set_default_size(460, 210)
        self.add_button("Cancel", Gtk.ResponseType.CANCEL)
        self.ok_button = self.add_button("Add", Gtk.ResponseType.OK)
        self._sub_proc: subprocess.Popen[str] | None = None
        self._cancelled = False

        box = self.get_content_area()
        box.set_spacing(10)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)

        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.pick_btn = Gtk.Button(label="Pick Window (Click on App)")
        self.pick_btn.connect("clicked", self._on_pick_clicked)
        top_row.pack_start(self.pick_btn, False, False, 0)

        self.pick_status = Gtk.Label(label="", xalign=0.0)
        self.pick_status.get_style_context().add_class("dim-label")
        top_row.pack_start(self.pick_status, True, True, 0)
        box.pack_start(top_row, False, False, 0)

        grid = Gtk.Grid(column_spacing=10, row_spacing=8)
        box.pack_start(grid, True, True, 0)

        self.open_combo = Gtk.ComboBoxText()
        self._open_matchers: list[str] = []
        for matcher, label in _list_sway_windows():
            self._open_matchers.append(matcher)
            self.open_combo.append_text(label)
        self.open_combo.connect("changed", self._on_open_combo_changed)
        self.open_combo.set_hexpand(True)

        self.matcher_entry = Gtk.Entry()
        self.matcher_entry.set_placeholder_text("ex: app_id=firefox or class=Gimp")
        self.matcher_entry.set_hexpand(True)

        grid.attach(Gtk.Label(label="Open windows:", xalign=0.0), 0, 0, 1, 1)
        grid.attach(self.open_combo, 1, 0, 1, 1)
        grid.attach(Gtk.Label(label="Matcher:", xalign=0.0), 0, 1, 1, 1)
        grid.attach(self.matcher_entry, 1, 1, 1, 1)

        hint = Gtk.Label(
            label="Use app_id=<id> for Wayland windows or class=<Class> for X11/XWayland.",
            xalign=0.0,
        )
        hint.get_style_context().add_class("dim-label")
        box.pack_start(hint, False, False, 0)

        self.connect("destroy", self._cleanup_proc)
        disable_scroll_value_change(self)
        header.show_all()
        notebook.show_all()

    def _cleanup_proc(self, *_args: Any) -> None:
        self._cancelled = True
        if self._sub_proc is not None and self._sub_proc.poll() is None:
            try:
                self._sub_proc.terminate()
            except OSError:
                pass

    def _on_open_combo_changed(self, combo: Gtk.ComboBoxText) -> None:
        idx = combo.get_active()
        if 0 <= idx < len(self._open_matchers):
            self.matcher_entry.set_text(self._open_matchers[idx])

    def _on_pick_clicked(self, *_args: Any) -> None:
        self._cleanup_proc()
        self._cancelled = False
        self.pick_btn.set_sensitive(False)
        self.pick_status.set_text("Click the target window now...")
        thread = threading.Thread(target=self._wait_for_sway_focus, daemon=True)
        thread.start()

    def _wait_for_sway_focus(self) -> None:
        my_pid = os.getpid()
        matcher: str | None = None
        try:
            proc = subprocess.Popen(
                ["swaymsg", "-t", "subscribe", "-m", '["window"]'],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            )
            self._sub_proc = proc
            if proc.stdout is not None:
                for line in proc.stdout:
                    if self._cancelled:
                        break
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if event.get("change") != "focus":
                        continue
                    container = event.get("container") or {}
                    if container.get("pid") == my_pid or container.get("app_id") == APP_ID:
                        continue
                    found = _extract_window_matcher(container)
                    if found:
                        matcher = found
                        break
        except OSError:
            pass
        finally:
            if self._sub_proc is not None and self._sub_proc.poll() is None:
                try:
                    self._sub_proc.terminate()
                except OSError:
                    pass
            self._sub_proc = None

        if not self._cancelled:
            GLib.idle_add(self._on_pick_finished, matcher)

    def _on_pick_finished(self, matcher: str | None) -> bool:
        self.pick_btn.set_sensitive(True)
        if matcher:
            self.matcher_entry.set_text(matcher)
            self.pick_status.set_text(f"Selected: {matcher}")
            self.present()
        else:
            self.pick_status.set_text("Could not capture window.")
        return False

    def get_matcher(self) -> str:
        self._cleanup_proc()
        return self.matcher_entry.get_text().strip()


class KeyCaptureDialog(Gtk.Dialog):
    """Modal dialog that captures a key or modifier+key chord in wtype format."""

    def __init__(self, parent: Gtk.Window) -> None:
        super().__init__(title="Capture Key", transient_for=parent, flags=0)
        self.set_default_size(340, 140)
        self.add_button("Cancel", Gtk.ResponseType.CANCEL)
        self.ok_button = self.add_button("Use Key", Gtk.ResponseType.OK)
        self.ok_button.set_sensitive(False)

        self.captured_combo: str = ""

        box = self.get_content_area()
        box.set_spacing(10)
        box.set_margin_top(16)
        box.set_margin_bottom(12)
        box.set_margin_start(16)
        box.set_margin_end(16)

        prompt = Gtk.Label(label="Press any key or shortcut (e.g. Ctrl+Z, Page Down):")
        prompt.set_line_wrap(True)
        box.pack_start(prompt, False, False, 0)

        self.preview_label = Gtk.Label()
        self.preview_label.set_markup("<span size='large' weight='bold'>Waiting for key...</span>")
        box.pack_start(self.preview_label, True, True, 0)

        self.add_events(Gdk.EventMask.KEY_PRESS_MASK)
        self.connect("key-press-event", self._on_key_press)
        disable_scroll_value_change(self)
        self.show_all()

    def _on_key_press(self, _widget: Gtk.Widget, event: Gdk.EventKey) -> bool:
        if event.keyval in _MODIFIER_KEYVALS:
            return True

        key_name = Gdk.keyval_name(event.keyval) or ""
        if not key_name:
            return True

        if len(key_name) == 1 and key_name.isalpha():
            key_name = key_name.lower()

        mods: list[str] = []
        state = event.state
        if state & Gdk.ModifierType.CONTROL_MASK:
            mods.append("ctrl")
        if state & Gdk.ModifierType.SHIFT_MASK:
            mods.append("shift")
        if state & Gdk.ModifierType.MOD1_MASK:
            mods.append("alt")
        if state & Gdk.ModifierType.SUPER_MASK:
            mods.append("logo")

        self.captured_combo = "+".join([*mods, key_name])
        escaped = GLib.markup_escape_text(self.captured_combo)
        self.preview_label.set_markup(f"<span size='x-large' weight='bold'>{escaped}</span>")
        self.ok_button.set_sensitive(True)
        return True


class GestureEditDialog(Gtk.Dialog):
    """Dialog to create or edit a gesture action (Easystroke-style)."""

    def __init__(
        self,
        parent: Gtk.Window,
        title: str,
        *,
        name: str = "",
        profile: str = "global",
        action_type: str = "key",
        command: str = "",
        button: str = "",
        profiles: list[str] | None = None,
        show_record_hint: bool = True,
    ) -> None:
        super().__init__(title=title, transient_for=parent, flags=0)
        self.set_default_size(450, 220)
        self.add_button("Cancel", Gtk.ResponseType.CANCEL)
        ok_label = "Arm & Save" if show_record_hint else "Save"
        self.add_button(ok_label, Gtk.ResponseType.OK)

        box = self.get_content_area()
        box.set_spacing(10)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)

        grid = Gtk.Grid(column_spacing=10, row_spacing=8)
        box.pack_start(grid, True, True, 0)

        self.name_entry = Gtk.Entry()
        self.name_entry.set_text(name)
        self.name_entry.set_placeholder_text("ex: undo_loop, close_tab")

        self.profile_combo = Gtk.ComboBoxText.new_with_entry()
        profile_opts = ["global"] + [p for p in (profiles or list(DEFAULT_PROFILES)) if p != "global"]
        for p in profile_opts:
            self.profile_combo.append_text(p)
        self.profile_combo.get_child().set_text(profile or "global")

        self.type_combo = Gtk.ComboBoxText()
        for t in ("key", "command", "text"):
            self.type_combo.append_text(t)
        self.type_combo.set_active(
            ("key", "command", "text").index(action_type if action_type in ("key", "command", "text") else "key")
        )

        self.button_combo = Gtk.ComboBoxText.new_with_entry()
        for b_opt in (
            "Any",
            "BTN_LEFT",
            "BTN_RIGHT",
            "BTN_MIDDLE",
            "BTN_SIDE",
            "BTN_EXTRA",
            "BTN_STYLUS",
            "BTN_STYLUS2",
            "BTN_STYLUS3",
        ):
            self.button_combo.append_text(b_opt)
        self.button_combo.get_child().set_text(button.strip().upper() if button and button.strip() else "Any")

        self.cmd_entry = Gtk.Entry()
        self.cmd_entry.set_text(command)
        self.cmd_entry.set_placeholder_text("ex: ctrl+z | swaymsg ... | texto")
        self.cmd_entry.set_hexpand(True)

        self.capture_btn = Gtk.Button(label="Capture...")
        self.capture_btn.connect("clicked", self._on_capture_clicked)
        self.type_combo.connect("changed", self._on_type_changed)

        cmd_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        cmd_box.pack_start(self.cmd_entry, True, True, 0)
        cmd_box.pack_start(self.capture_btn, False, False, 0)

        rows = [
            ("Name:", self.name_entry),
            ("Profile / App:", self.profile_combo),
            ("Button:", self.button_combo),
            ("Type:", self.type_combo),
            ("Command / Key:", cmd_box),
        ]
        for idx, (label_text, widget) in enumerate(rows):
            lbl = Gtk.Label(label=label_text, xalign=0.0)
            grid.attach(lbl, 0, idx, 1, 1)
            grid.attach(widget, 1, idx, 1, 1)

        self._on_type_changed(self.type_combo)

        if show_record_hint:
            hint = Gtk.Label(
                label="After clicking 'Arm & Save', hold the stylus button and draw the gesture.",
                xalign=0.0,
            )
            hint.get_style_context().add_class("dim-label")
            box.pack_start(hint, False, False, 0)

        disable_scroll_value_change(self)
        self.show_all()

    def _on_type_changed(self, combo: Gtk.ComboBoxText) -> None:
        is_key = (combo.get_active_text() or "key") == "key"
        self.capture_btn.set_sensitive(is_key)

    def _on_capture_clicked(self, *_args: Any) -> None:
        dlg = KeyCaptureDialog(self)
        resp = dlg.run()
        combo = dlg.captured_combo
        dlg.destroy()
        if resp == Gtk.ResponseType.OK and combo:
            self.cmd_entry.set_text(combo)

    def get_values(self) -> tuple[str, str | None, str, str, str | None]:
        name = self.name_entry.get_text().strip()
        prof_raw = self.profile_combo.get_active_text().strip()
        profile = None if not prof_raw or prof_raw == "global" else prof_raw
        btn_raw = self.button_combo.get_child().get_text().strip()
        button = None if not btn_raw or btn_raw.casefold() == "any" else btn_raw.upper()
        action_type = self.type_combo.get_active_text() or "key"
        command = self.cmd_entry.get_text().strip()
        return name, profile, action_type, command, button


class KamvasGuiWindow(Gtk.ApplicationWindow):
    def __init__(
        self,
        app: Gtk.Application,
        config_path: Path,
        daemon_config_path: Path,
        *,
        gestures_file: Path | None = None,
        history_file: Path | None = None,
        state_file: Path | None = None,
    ) -> None:
        super().__init__(application=app, title="Kamvas Stroke Manager")
        apply_kamvas_theme()
        self.get_style_context().add_class("kamvas-window")
        self.set_default_size(1040, 640)
        self._apply_screen_size_clamp()
        self.config_path = config_path
        self.daemon_config_path = daemon_config_path
        self._gestures_file_override = gestures_file
        self._history_file_override = history_file
        self._state_file_override = state_file

        self.socket_path = DEFAULT_SOCKET_PATH
        self.gestures_file = DEFAULT_GESTURES_PATH
        self.history_file = DEFAULT_HISTORY_PATH
        self.apps_file = DEFAULT_GESTURES_PATH.with_name("apps.json")
        self.raw_config: dict[str, Any] = {}
        self.gestures: list[dict[str, Any]] = []
        self.custom_apps: list[str] = []
        self.selected_profile_filter = "All"
        self.search_query = ""
        self._last_gestures_mtime: float = 0.0
        self._armed_recording = False

        self._load_config()
        self._load_custom_apps()
        self._build_ui()
        self._reload_gestures()
        self._reload_history()

        GLib.timeout_add(700, self._poll_files)

    # ------------------------------------------------------------------
    # Config & Storage helpers
    # ------------------------------------------------------------------
    def _load_config(self) -> None:
        if self.config_path.exists():
            with self.config_path.open("rb") as fh:
                self.raw_config = tomllib.load(fh)
        else:
            self.raw_config = {}
        gen = self.raw_config.get("general", {})
        self.socket_path = str(gen.get("socket_path", DEFAULT_SOCKET_PATH))
        if self._gestures_file_override is not None:
            self.gestures_file = self._gestures_file_override.expanduser()
        else:
            self.gestures_file = Path(str(gen.get("gestures_file", DEFAULT_GESTURES_PATH))).expanduser()
        if self._history_file_override is not None:
            self.history_file = self._history_file_override.expanduser()
        else:
            self.history_file = Path(str(gen.get("history_file", DEFAULT_HISTORY_PATH))).expanduser()
        self.apps_file = self.gestures_file.with_name("apps.json")

    def _load_custom_apps(self) -> None:
        if not self.apps_file.exists():
            self.custom_apps = []
            return
        try:
            data = json.loads(self.apps_file.read_text(encoding="utf-8"))
            self.custom_apps = [str(x).strip() for x in data if str(x).strip()] if isinstance(data, list) else []
        except (json.JSONDecodeError, OSError):
            self.custom_apps = []

    def _save_custom_apps(self) -> None:
        self.apps_file.parent.mkdir(parents=True, exist_ok=True)
        self.apps_file.write_text(json.dumps(self.custom_apps, indent=2), encoding="utf-8")

    def _get_daemon_profiles(self) -> list[str]:
        if not self.daemon_config_path.exists():
            return list(DEFAULT_PROFILES)
        try:
            with self.daemon_config_path.open("rb") as fh:
                data = tomllib.load(fh)
            profiles = data.get("profiles", {})
            if isinstance(profiles, dict) and profiles:
                return list(profiles.keys())
        except Exception:
            pass
        return list(DEFAULT_PROFILES)

    def _get_daemon_profile_icons(self) -> dict[str, str]:
        if not self.daemon_config_path.exists():
            return {}
        try:
            with self.daemon_config_path.open("rb") as fh:
                data = tomllib.load(fh)
            profiles = data.get("profiles", {})
            if isinstance(profiles, dict):
                return {
                    str(k): str(v.get("icon", "")).strip()
                    for k, v in profiles.items()
                    if isinstance(v, dict)
                }
        except Exception:
            pass
        return {}

    def _get_all_target_profiles(self) -> list[str]:
        daemon_profs = self._get_daemon_profiles()
        discovered = {g.get("profile") for g in self.gestures if g.get("profile")}
        combined: list[str] = []
        seen: set[str] = set()
        for item in [*daemon_profs, *self.custom_apps, *sorted(discovered)]:
            if item and item != "global" and item not in seen:
                seen.add(item)
                combined.append(item)
        return combined

    def _load_gestures_disk(self) -> list[dict[str, Any]]:
        if not self.gestures_file.exists():
            return []
        try:
            data = json.loads(self.gestures_file.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (json.JSONDecodeError, OSError):
            return []

    def _save_gestures_disk(self) -> None:
        self.gestures_file.parent.mkdir(parents=True, exist_ok=True)
        self.gestures_file.write_text(json.dumps(self.gestures, indent=2), encoding="utf-8")
        self._last_gestures_mtime = self.gestures_file.stat().st_mtime

    def _send_record_arm(
        self,
        name: str,
        action_type: str,
        profile: str | None,
        command: str,
        *,
        button: str | None = None,
        replace: bool = False,
        target_id: int | None = None,
    ) -> bool:
        prof_str = profile or ""
        btn_str = (button or "").strip().upper()
        prefix = "RECORD_REPLACE" if replace else "RECORD_ARM"
        if replace:
            id_str = str(target_id) if target_id is not None else ""
            if btn_str:
                payload = f"{prefix}:{name}|{action_type}|{prof_str}|{command}|{id_str}|{btn_str}"
            elif id_str:
                payload = f"{prefix}:{name}|{action_type}|{prof_str}|{command}|{id_str}"
            else:
                payload = f"{prefix}:{name}|{action_type}|{prof_str}|{command}"
        else:
            if btn_str:
                payload = f"{prefix}:{name}|{action_type}|{prof_str}|{command}|{btn_str}"
            else:
                payload = f"{prefix}:{name}|{action_type}|{prof_str}|{command}"
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
                sock.sendto(payload.encode("utf-8"), self.socket_path)
            self._armed_recording = True
            mode_txt = "replace" if replace else "add example"
            self.armed_banner.set_text(
                f"● RECORDING ARMED ({mode_txt}): '{name}' — Hold stylus button and draw your gesture now"
            )
            self.armed_banner.show()
            self._set_status(f"Recording armed ({mode_txt}) for '{name}'")
            return True
        except OSError as exc:
            self._set_status(f"Socket error ({self.socket_path}): {exc}")
            return False

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _apply_screen_size_clamp(self) -> None:
        try:
            display = Gdk.Display.get_default()
            if display is None:
                return
            monitor = display.get_primary_monitor() or display.get_monitor(0)
            if monitor is None:
                return
            workarea = monitor.get_workarea()
            max_w = max(640, int(workarea.width * 0.96))
            max_h = max(480, int(workarea.height * 0.94))
            geom = Gdk.Geometry()
            geom.max_width = max_w
            geom.max_height = max_h
            self.set_geometry_hints(self, geom, Gdk.WindowHints.MAX_SIZE)
            self.set_default_size(min(1040, max_w), min(640, max_h))
        except Exception:
            pass

    def _build_ui(self) -> None:
        header = Gtk.HeaderBar()
        header.set_show_close_button(True)
        header.set_title("Kamvas Stroke")
        header.set_subtitle("Easystroke-style gesture manager")
        self.set_titlebar(header)

        notebook = Gtk.Notebook()
        self.add(notebook)

        notebook.append_page(self._build_actions_tab(), Gtk.Label(label="Actions"))
        profile_tab = ProfileEditorTab(
            self.daemon_config_path,
            self._set_status,
            state_file_override=self._state_file_override,
        )
        notebook.append_page(profile_tab, Gtk.Label(label="Profiles"))
        notebook.append_page(profile_tab.build_keyboard_tab(), Gtk.Label(label="Keyboard"))
        notebook.append_page(self._build_preferences_tab(), Gtk.Label(label="Preferences"))
        notebook.append_page(profile_tab.build_advanced_tab(), Gtk.Label(label="Advanced"))
        notebook.append_page(self._build_history_tab(), Gtk.Label(label="History"))

        disable_scroll_value_change(self)
        self.show_all()

    def _build_actions_tab(self) -> Gtk.Widget:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.set_margin_top(12)
        root.set_margin_bottom(12)
        root.set_margin_start(12)
        root.set_margin_end(12)

        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        paned.set_position(240)
        root.pack_start(paned, True, True, 0)

        # Left sidebar: Profiles & Applications (drop targets)
        left_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        left_box.set_margin_end(8)
        left_lbl = Gtk.Label(label="PROFILES & APPS", xalign=0.0)
        left_lbl.get_style_context().add_class("kamvas-section-title")
        left_box.pack_start(left_lbl, False, False, 0)

        self.profile_listbox = Gtk.ListBox()
        self.profile_listbox.get_style_context().add_class("kamvas-sidebar-list")
        self.profile_listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.profile_listbox.connect("row-selected", self._on_profile_selected)
        sc_left = Gtk.ScrolledWindow()
        sc_left.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sc_left.add(self.profile_listbox)
        left_box.pack_start(sc_left, True, True, 0)

        app_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_add_app = Gtk.Button(label="+ App")
        btn_add_app.get_style_context().add_class("suggested-action")
        btn_add_app.connect("clicked", self._on_add_app_clicked)
        btn_del_app = Gtk.Button(label="- App")
        btn_del_app.get_style_context().add_class("destructive-action")
        btn_del_app.connect("clicked", self._on_remove_app_clicked)
        app_btns.pack_start(btn_add_app, True, True, 0)
        app_btns.pack_start(btn_del_app, True, True, 0)
        left_box.pack_start(app_btns, False, False, 0)

        paned.pack1(left_box, False, False)

        # Right pane: Search + Armed banner + Gesture TreeView (drag source)
        right_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        right_box.set_margin_start(8)
        paned.pack2(right_box, True, False)

        top_right = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_placeholder_text("Filter gestures by name, profile, or command...")
        self.search_entry.connect("search-changed", self._on_search_changed)
        top_right.pack_start(self.search_entry, True, True, 0)

        dnd_hint = Gtk.Label(label="Drag any action onto a profile or app on the left")
        dnd_hint.get_style_context().add_class("dim-label")
        top_right.pack_end(dnd_hint, False, False, 0)
        right_box.pack_start(top_right, False, False, 0)

        self.armed_banner = Gtk.Label(xalign=0.0)
        self.armed_banner.get_style_context().add_class("kamvas-armed-banner")
        self.armed_banner.set_no_show_all(True)
        right_box.pack_start(self.armed_banner, False, False, 0)

        # Columns: id(int), pixbuf, name(str), profile(str), type(str), command(str), pts(int), button(str)
        self.actions_store = Gtk.ListStore(int, GdkPixbuf.Pixbuf, str, str, str, str, int, str)
        self.actions_tree = Gtk.TreeView(model=self.actions_store)
        self.actions_tree.set_rules_hint(True)
        self.actions_tree.connect("row-activated", lambda *_: self._on_edit_clicked())
        self.actions_tree.enable_model_drag_source(
            Gdk.ModifierType.BUTTON1_MASK,
            DND_TARGETS,
            Gdk.DragAction.MOVE,
        )
        self.actions_tree.connect("drag-data-get", self._on_actions_drag_data_get)

        col_stroke = Gtk.TreeViewColumn("Stroke", Gtk.CellRendererPixbuf(), pixbuf=1)
        self.actions_tree.append_column(col_stroke)

        for title, idx, expand in (
            ("Name", 2, False),
            ("Profile / App", 3, False),
            ("Button", 7, False),
            ("Type", 4, False),
            ("Command / Key", 5, True),
            ("Pts", 6, False),
        ):
            renderer = Gtk.CellRendererText()
            col = Gtk.TreeViewColumn(title, renderer, text=idx)
            col.set_resizable(True)
            col.set_sort_column_id(idx)
            if expand:
                col.set_expand(True)
            self.actions_tree.append_column(col)

        sc_right = Gtk.ScrolledWindow()
        sc_right.add(self.actions_tree)
        right_box.pack_start(sc_right, True, True, 0)

        # Bottom action buttons + status bar
        toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        toolbar.get_style_context().add_class("kamvas-status-bar")
        root.pack_start(toolbar, False, False, 0)

        for label, cb, style_cls in (
            ("+ Add Action", self._on_add_clicked, "suggested-action"),
            ("+ Example", self._on_add_example_clicked, None),
            ("Replace Stroke", self._on_record_existing_clicked, None),
            ("Edit", self._on_edit_clicked, None),
            ("Delete", self._on_delete_clicked, "destructive-action"),
            ("Refresh", lambda *_: self._reload_gestures(), None),
        ):
            btn = Gtk.Button(label=label)
            if style_cls:
                btn.get_style_context().add_class(style_cls)
            btn.connect("clicked", cb)
            toolbar.pack_start(btn, False, False, 0)

        status_right = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.status_label = Gtk.Label(xalign=1.0)
        self.socket_pill = Gtk.Label(xalign=1.0)
        status_right.pack_start(self.status_label, False, False, 0)
        status_right.pack_start(self.socket_pill, False, False, 0)
        toolbar.pack_end(status_right, False, False, 0)

        return root

    def _build_history_tab(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)

        self.history_store = Gtk.ListStore(str, str, str, str, str, int)
        tree = Gtk.TreeView(model=self.history_store)
        for idx, title in enumerate(("Time", "Profile", "Matched", "Score", "Command", "Pts")):
            col = Gtk.TreeViewColumn(title, Gtk.CellRendererText(), text=idx)
            col.set_resizable(True)
            if idx == 4:
                col.set_expand(True)
            tree.append_column(col)

        sc = Gtk.ScrolledWindow()
        sc.add(tree)
        box.pack_start(sc, True, True, 0)

        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_refresh = Gtk.Button(label="Refresh")
        btn_refresh.connect("clicked", lambda *_: self._reload_history())
        btn_clear = Gtk.Button(label="Clear History")
        btn_clear.get_style_context().add_class("destructive-action")
        btn_clear.connect("clicked", self._on_clear_history)
        btn_box.pack_start(btn_refresh, False, False, 0)
        btn_box.pack_start(btn_clear, False, False, 0)
        box.pack_start(btn_box, False, False, 0)
        return box

    def _build_preferences_tab(self) -> Gtk.Widget:
        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sc.set_propagate_natural_height(False)
        sc.set_propagate_natural_width(False)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)
        sc.add(box)

        gen = self.raw_config.get("general", {})
        rec = self.raw_config.get("recognizer", {})
        ov = self.raw_config.get("overlay", {})

        # Card 1: Recognizer (Basic)
        rec_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        rec_card.get_style_context().add_class("kamvas-card")
        rec_hdr = Gtk.Label(label="$1 UNISTROKE RECOGNIZER", xalign=0.0)
        rec_hdr.get_style_context().add_class("kamvas-section-title")
        rec_card.pack_start(rec_hdr, False, False, 0)

        rec_grid = Gtk.Grid(column_spacing=14, row_spacing=8)
        rec_card.pack_start(rec_grid, False, False, 0)

        self.pref_threshold = Gtk.SpinButton.new_with_range(0.30, 0.99, 0.02)
        self.pref_threshold.set_digits(2)
        self.pref_threshold.set_value(float(rec.get("match_threshold", 0.78)))

        self.pref_min_pts = Gtk.SpinButton.new_with_range(2, 64, 1)
        self.pref_min_pts.set_value(int(rec.get("min_raw_points", 2)))

        self.pref_rot_inv = Gtk.CheckButton(label="Rotation invariant ($1 GSS)")
        self.pref_rot_inv.set_active(bool(rec.get("rotation_invariant", False)))

        rec_grid.attach(Gtk.Label(label="Match threshold:", xalign=0.0), 0, 0, 1, 1)
        rec_grid.attach(self.pref_threshold, 1, 0, 1, 1)
        rec_grid.attach(Gtk.Label(label="Min raw points:", xalign=0.0), 0, 1, 1, 1)
        rec_grid.attach(self.pref_min_pts, 1, 1, 1, 1)
        rec_grid.attach(self.pref_rot_inv, 0, 2, 2, 1)
        box.pack_start(rec_card, False, False, 0)

        # Card 2: Overlay (Basic)
        ov_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        ov_card.get_style_context().add_class("kamvas-card")
        ov_hdr = Gtk.Label(label="CAIRO STROKE OVERLAY", xalign=0.0)
        ov_hdr.get_style_context().add_class("kamvas-section-title")
        ov_card.pack_start(ov_hdr, False, False, 0)

        ov_grid = Gtk.Grid(column_spacing=14, row_spacing=8)
        ov_card.pack_start(ov_grid, False, False, 0)

        self.pref_ov_enabled = Gtk.CheckButton(label="Enable Cairo stroke overlay")
        self.pref_ov_enabled.set_active(bool(ov.get("enabled", True)))

        self.pref_ov_active_only = Gtk.CheckButton(label="Draw only on active Sway monitor")
        self.pref_ov_active_only.set_active(bool(ov.get("active_monitor_only", True)))

        self.pref_ov_feedback = Gtk.CheckButton(label="Show match feedback badge")
        self.pref_ov_feedback.set_active(bool(ov.get("show_feedback", True)))

        color_str = str(ov.get("color", "#38bdf8"))
        self.pref_ov_color = Gtk.Entry()
        self.pref_ov_color.set_text(color_str)
        self.pref_ov_color.set_width_chars(10)

        self.pref_ov_color_btn = Gtk.ColorButton()
        rgba = Gdk.RGBA()
        if rgba.parse(color_str):
            self.pref_ov_color_btn.set_rgba(rgba)
        self.pref_ov_color_btn.connect("color-set", self._on_color_btn_set)

        color_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        color_box.pack_start(self.pref_ov_color, False, False, 0)
        color_box.pack_start(self.pref_ov_color_btn, False, False, 0)

        self.pref_ov_width = Gtk.SpinButton.new_with_range(0.5, 20.0, 0.5)
        self.pref_ov_width.set_digits(1)
        self.pref_ov_width.set_value(float(ov.get("width", 1.5)))

        self.pref_ov_fade = Gtk.SpinButton.new_with_range(0, 3000, 20)
        self.pref_ov_fade.set_value(int(ov.get("fade_delay_ms", 800)))

        ov_grid.attach(self.pref_ov_enabled, 0, 0, 2, 1)
        ov_grid.attach(self.pref_ov_active_only, 0, 1, 2, 1)
        ov_grid.attach(self.pref_ov_feedback, 0, 2, 2, 1)
        ov_grid.attach(Gtk.Label(label="Overlay color:", xalign=0.0), 0, 3, 1, 1)
        ov_grid.attach(color_box, 1, 3, 1, 1)
        ov_grid.attach(Gtk.Label(label="Overlay width:", xalign=0.0), 0, 4, 1, 1)
        ov_grid.attach(self.pref_ov_width, 1, 4, 1, 1)
        ov_grid.attach(Gtk.Label(label="Fade delay (ms):", xalign=0.0), 0, 5, 1, 1)
        ov_grid.attach(self.pref_ov_fade, 1, 5, 1, 1)
        box.pack_start(ov_card, False, False, 0)

        # Card 3: Advanced (General, Recognizer & Overlay)
        adv_expander = Gtk.Expander(label="Advanced (Paths, Key Backend, Recognizer & Overlay Tuning)")
        adv_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        adv_box.get_style_context().add_class("kamvas-card")
        adv_expander.add(adv_box)

        adv_gen_lbl = Gtk.Label(label="GENERAL & KEY INJECTION", xalign=0.0)
        adv_gen_lbl.get_style_context().add_class("kamvas-section-title")
        adv_box.pack_start(adv_gen_lbl, False, False, 0)

        gen_grid = Gtk.Grid(column_spacing=12, row_spacing=6)
        adv_box.pack_start(gen_grid, False, False, 0)

        self.pref_key_backend = Gtk.ComboBoxText()
        self.pref_key_backend.append("wtype", "wtype (Wayland)")
        self.pref_key_backend.append("ydotool", "ydotool (evdev / layout-independent)")
        kb_val = str(gen.get("key_backend", "wtype")).strip().lower()
        self.pref_key_backend.set_active_id(kb_val if kb_val in ("wtype", "ydotool") else "wtype")

        self.pref_notify_enabled = Gtk.CheckButton(label="Desktop notifications (notify-send)")
        self.pref_notify_enabled.set_active(bool(gen.get("notify_enabled", True)))

        self.pref_history_limit = Gtk.SpinButton.new_with_range(0, 500, 10)
        self.pref_history_limit.set_value(int(gen.get("history_limit", 50)))

        self.pref_socket_path = Gtk.Entry(text=str(gen.get("socket_path", self.socket_path)))
        self.pref_socket_path.set_hexpand(True)
        eff_gestures = str(self._gestures_file_override) if self._gestures_file_override is not None else str(gen.get("gestures_file", str(self.gestures_file)))
        eff_history = str(self._history_file_override) if self._history_file_override is not None else str(gen.get("history_file", str(self.history_file)))
        self.pref_gestures_file = Gtk.Entry(text=eff_gestures)
        self.pref_gestures_file.set_hexpand(True)
        self.pref_history_file = Gtk.Entry(text=eff_history)
        self.pref_history_file.set_hexpand(True)

        gen_grid.attach(Gtk.Label(label="Key backend:", xalign=0.0), 0, 0, 1, 1)
        gen_grid.attach(self.pref_key_backend, 1, 0, 1, 1)
        gen_grid.attach(self.pref_notify_enabled, 2, 0, 2, 1)
        gen_grid.attach(Gtk.Label(label="History limit:", xalign=0.0), 0, 1, 1, 1)
        gen_grid.attach(self.pref_history_limit, 1, 1, 1, 1)
        gen_grid.attach(Gtk.Label(label="Socket path:", xalign=0.0), 2, 1, 1, 1)
        gen_grid.attach(self.pref_socket_path, 3, 1, 1, 1)
        gen_grid.attach(Gtk.Label(label="Gestures JSON:", xalign=0.0), 0, 2, 1, 1)
        gen_grid.attach(self.pref_gestures_file, 1, 2, 3, 1)
        gen_grid.attach(Gtk.Label(label="History JSON:", xalign=0.0), 0, 3, 1, 1)
        gen_grid.attach(self.pref_history_file, 1, 3, 3, 1)

        adv_rec_lbl = Gtk.Label(label="ADVANCED RECOGNIZER", xalign=0.0)
        adv_rec_lbl.get_style_context().add_class("kamvas-section-title")
        adv_box.pack_start(adv_rec_lbl, False, False, 0)

        adv_rec_grid = Gtk.Grid(column_spacing=12, row_spacing=6)
        adv_box.pack_start(adv_rec_grid, False, False, 0)

        self.pref_num_points = Gtk.SpinButton.new_with_range(16, 256, 8)
        self.pref_num_points.set_value(int(rec.get("num_points", 64)))
        self.pref_square_size = Gtk.SpinButton.new_with_range(50.0, 1000.0, 10.0)
        self.pref_square_size.set_digits(1)
        self.pref_square_size.set_value(float(rec.get("square_size", 250.0)))
        self.pref_min_length = Gtk.SpinButton.new_with_range(0.0, 50000.0, 50.0)
        self.pref_min_length.set_digits(1)
        self.pref_min_length.set_value(float(rec.get("min_stroke_length", 0.0)))
        self.pref_angle_range = Gtk.SpinButton.new_with_range(5.0, 180.0, 5.0)
        self.pref_angle_range.set_digits(1)
        self.pref_angle_range.set_value(float(rec.get("angle_range", 45.0)))
        self.pref_angle_prec = Gtk.SpinButton.new_with_range(0.5, 15.0, 0.5)
        self.pref_angle_prec.set_digits(1)
        self.pref_angle_prec.set_value(float(rec.get("angle_precision", 2.0)))

        adv_rec_grid.attach(Gtk.Label(label="Resample points:", xalign=0.0), 0, 0, 1, 1)
        adv_rec_grid.attach(self.pref_num_points, 1, 0, 1, 1)
        adv_rec_grid.attach(Gtk.Label(label="Square size:", xalign=0.0), 2, 0, 1, 1)
        adv_rec_grid.attach(self.pref_square_size, 3, 0, 1, 1)
        adv_rec_grid.attach(Gtk.Label(label="Min stroke length:", xalign=0.0), 0, 1, 1, 1)
        adv_rec_grid.attach(self.pref_min_length, 1, 1, 1, 1)
        adv_rec_grid.attach(Gtk.Label(label="Angle range (°):", xalign=0.0), 2, 1, 1, 1)
        adv_rec_grid.attach(self.pref_angle_range, 3, 1, 1, 1)
        adv_rec_grid.attach(Gtk.Label(label="Angle precision (°):", xalign=0.0), 0, 2, 1, 1)
        adv_rec_grid.attach(self.pref_angle_prec, 1, 2, 1, 1)

        adv_ov_lbl = Gtk.Label(label="ADVANCED OVERLAY", xalign=0.0)
        adv_ov_lbl.get_style_context().add_class("kamvas-section-title")
        adv_box.pack_start(adv_ov_lbl, False, False, 0)

        adv_ov_grid = Gtk.Grid(column_spacing=12, row_spacing=6)
        adv_box.pack_start(adv_ov_grid, False, False, 0)

        self.pref_ov_monitor = Gtk.Entry(text=str(ov.get("monitor", "")))
        self.pref_ov_monitor.set_placeholder_text("(blank = all / active)")
        self.pref_ov_opacity = Gtk.SpinButton.new_with_range(0.1, 1.0, 0.05)
        self.pref_ov_opacity.set_digits(2)
        self.pref_ov_opacity.set_value(float(ov.get("opacity", 1.0)))
        self.pref_ov_abs_x = Gtk.SpinButton.new_with_range(1000.0, 10000000.0, 1000.0)
        self.pref_ov_abs_x.set_digits(1)
        self.pref_ov_abs_x.set_value(float(ov.get("abs_max_x", 3840000.0)))
        self.pref_ov_abs_y = Gtk.SpinButton.new_with_range(1000.0, 10000000.0, 1000.0)
        self.pref_ov_abs_y.set_digits(1)
        self.pref_ov_abs_y.set_value(float(ov.get("abs_max_y", 1080000.0)))

        adv_ov_grid.attach(Gtk.Label(label="Monitor filter:", xalign=0.0), 0, 0, 1, 1)
        adv_ov_grid.attach(self.pref_ov_monitor, 1, 0, 1, 1)
        adv_ov_grid.attach(Gtk.Label(label="Opacity:", xalign=0.0), 2, 0, 1, 1)
        adv_ov_grid.attach(self.pref_ov_opacity, 3, 0, 1, 1)
        adv_ov_grid.attach(Gtk.Label(label="abs_max_x:", xalign=0.0), 0, 1, 1, 1)
        adv_ov_grid.attach(self.pref_ov_abs_x, 1, 1, 1, 1)
        adv_ov_grid.attach(Gtk.Label(label="abs_max_y:", xalign=0.0), 2, 1, 1, 1)
        adv_ov_grid.attach(self.pref_ov_abs_y, 3, 1, 1, 1)

        box.pack_start(adv_expander, False, False, 0)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_save = Gtk.Button(label="Save & Restart kamvas-stroke.service")
        btn_save.get_style_context().add_class("suggested-action")
        btn_save.connect("clicked", self._on_save_prefs)
        btn_row.pack_start(btn_save, False, False, 0)
        box.pack_start(btn_row, False, False, 0)
        return sc

    # ------------------------------------------------------------------
    # Data refresh, Drag & Drop, and Callbacks
    # ------------------------------------------------------------------
    def _set_status(self, text: str) -> None:
        self.status_label.set_text(text)
        sock_up = os.path.exists(self.socket_path)
        ctx = self.socket_pill.get_style_context()
        ctx.remove_class("kamvas-status-ok")
        ctx.remove_class("kamvas-status-off")
        if sock_up:
            self.socket_pill.set_text("● Socket OK")
            ctx.add_class("kamvas-status-ok")
        else:
            self.socket_pill.set_text("● Socket Offline")
            ctx.add_class("kamvas-status-off")

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        self.search_query = entry.get_text().strip().casefold()
        self._populate_actions_table()

    def _on_color_btn_set(self, btn: Gtk.ColorButton) -> None:
        rgba = btn.get_rgba()
        hex_col = f"#{int(rgba.red * 255):02x}{int(rgba.green * 255):02x}{int(rgba.blue * 255):02x}"
        self.pref_ov_color.set_text(hex_col)

    def _reload_profiles_sidebar(self) -> None:
        for child in self.profile_listbox.get_children():
            self.profile_listbox.remove(child)

        daemon_profs = self._get_daemon_profiles()
        prof_icons = self._get_daemon_profile_icons()
        discovered = {g.get("profile") or "global" for g in self.gestures}
        all_non_global = (set(daemon_profs) | set(self.custom_apps) | discovered) - {"global", ""}
        normal_profs = sorted(p for p in all_non_global if not p.startswith(("app_id=", "class=")))
        app_matchers = sorted(p for p in all_non_global if p.startswith(("app_id=", "class=")))
        ordered = ["All", "global", *normal_profs, *app_matchers]

        counts: dict[str, int] = {"All": len(self.gestures)}
        for g in self.gestures:
            p = g.get("profile") or "global"
            counts[p] = counts.get(p, 0) + 1

        row_to_select = None
        for pname in ordered:
            row = Gtk.ListBoxRow()
            row._profile_name = pname  # type: ignore[attr-defined]
            row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            row_box.set_margin_top(5)
            row_box.set_margin_bottom(5)
            row_box.set_margin_start(6)
            row_box.set_margin_end(6)

            if pname == "All":
                icon = "🌐"
            elif pname == "global":
                icon = "🌍"
            elif pname.startswith(("app_id=", "class=")):
                icon = "🪟"
            else:
                icon = prof_icons.get(pname) or "🎨"

            lbl = Gtk.Label(label=f"{icon}  {pname}", xalign=0.0)
            lbl.set_ellipsize(3)
            row_box.pack_start(lbl, True, True, 0)

            cnt = counts.get(pname, 0)
            badge = Gtk.Label(label=str(cnt))
            badge.get_style_context().add_class("kamvas-badge")
            row_box.pack_end(badge, False, False, 0)
            row.add(row_box)

            if pname != "All":
                row.drag_dest_set(Gtk.DestDefaults.ALL, DND_TARGETS, Gdk.DragAction.MOVE)
                row.connect("drag-data-received", self._on_profile_row_drag_data_received, pname)

            self.profile_listbox.add(row)
            if pname == self.selected_profile_filter:
                row_to_select = row

        self.profile_listbox.show_all()
        if row_to_select is not None:
            self.profile_listbox.select_row(row_to_select)

    def _on_actions_drag_data_get(
        self,
        _treeview: Gtk.TreeView,
        _context: Gdk.DragContext,
        selection_data: Gtk.SelectionData,
        _info: int,
        _time: int,
    ) -> None:
        selected = self._get_selected_gesture()
        if not selected:
            return
        idx, g = selected
        payload = json.dumps({"idx": idx, "id": g.get("id"), "name": g.get("name", "")})
        selection_data.set_text(payload, -1)

    def _on_profile_row_drag_data_received(
        self,
        _widget: Gtk.Widget,
        drag_context: Gdk.DragContext,
        _x: int,
        _y: int,
        data: Gtk.SelectionData,
        _info: int,
        time: int,
        target_name: str,
    ) -> None:
        raw = data.get_text()
        if not raw:
            Gtk.drag_finish(drag_context, False, False, time)
            return
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            Gtk.drag_finish(drag_context, False, False, time)
            return

        gid = payload.get("id")
        idx = payload.get("idx")
        target_idx: int | None = None
        if gid is not None:
            for i, g in enumerate(self.gestures):
                if g.get("id") == gid:
                    target_idx = i
                    break
        if target_idx is None and isinstance(idx, int) and 0 <= idx < len(self.gestures):
            target_idx = idx

        if target_idx is None:
            Gtk.drag_finish(drag_context, False, False, time)
            return

        g = self.gestures[target_idx]
        old_label = g.get("profile") or "global"
        new_profile = None if target_name == "global" else target_name
        if old_label != target_name:
            g["profile"] = new_profile
            self._save_gestures_disk()
            self._reload_gestures()
            self._set_status(f"Moved '{g.get('name', '')}' ({old_label} -> {target_name})")

        Gtk.drag_finish(drag_context, True, False, time)

    def _on_add_app_clicked(self, *_args: Any) -> None:
        dlg = AddApplicationDialog(self)
        resp = dlg.run()
        matcher = dlg.get_matcher()
        dlg.destroy()
        if resp != Gtk.ResponseType.OK or not matcher:
            return
        if not matcher.startswith(("app_id=", "class=")):
            matcher = f"app_id={matcher}"
        if matcher not in self.custom_apps:
            self.custom_apps.append(matcher)
            self._save_custom_apps()
        self.selected_profile_filter = matcher
        self._reload_profiles_sidebar()
        self._populate_actions_table()
        self._set_status(f"Added application '{matcher}' — drag actions onto it")

    def _on_remove_app_clicked(self, *_args: Any) -> None:
        sel = self.selected_profile_filter
        if not sel.startswith(("app_id=", "class=")):
            self._set_status("Select an app_id=... or class=... entry to remove")
            return
        if sel in self.custom_apps:
            self.custom_apps.remove(sel)
            self._save_custom_apps()
        self.selected_profile_filter = "All"
        self._reload_profiles_sidebar()
        self._populate_actions_table()
        self._set_status(f"Removed '{sel}' from sidebar")

    def _reload_gestures(self) -> None:
        self.gestures = self._load_gestures_disk()
        if self.gestures_file.exists():
            self._last_gestures_mtime = self.gestures_file.stat().st_mtime
        self._reload_profiles_sidebar()
        self._populate_actions_table()

    def _populate_actions_table(self) -> None:
        self.actions_store.clear()
        filt = self.selected_profile_filter
        count = 0
        q = self.search_query
        for g in self.gestures:
            prof = g.get("profile") or "global"
            if filt != "All" and prof.casefold() != filt.casefold():
                continue
            name_str = str(g.get("name", ""))
            cmd_str = str(g.get("command", ""))
            if q and q not in name_str.casefold() and q not in prof.casefold() and q not in cmd_str.casefold():
                continue
            pts = [tuple(p) for p in g.get("points", [])]
            pix = render_stroke_pixbuf(pts, size=58)
            btn_disp = str(g.get("button") or "Any")
            self.actions_store.append([
                int(g.get("id") or 0),
                pix,
                str(g.get("name", "")),
                prof,
                str(g.get("action_type", "key")),
                str(g.get("command", "")),
                len(pts),
                btn_disp,
            ])
            count += 1
        if not self._armed_recording:
            self._set_status(f"{count} gesture(s) shown")

    def _reload_history(self) -> None:
        self.history_store.clear()
        if not self.history_file.exists():
            return
        try:
            items = json.loads(self.history_file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return
        for item in items:
            self.history_store.append([
                str(item.get("timestamp", "")),
                str(item.get("profile", "")),
                str(item.get("matched", "")),
                f"{float(item.get('score', 0.0)):.3f}",
                str(item.get("command", "")),
                int(item.get("raw_points", 0)),
            ])

    def _poll_files(self) -> bool:
        if self.gestures_file.exists():
            mtime = self.gestures_file.stat().st_mtime
            if mtime != self._last_gestures_mtime:
                self._armed_recording = False
                self.armed_banner.hide()
                self._reload_gestures()
                self._reload_history()
        return True

    def _on_profile_selected(self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if row is None:
            return
        self.selected_profile_filter = getattr(row, "_profile_name", "All")
        self._populate_actions_table()

    def _get_selected_gesture(self) -> tuple[int, dict[str, Any]] | None:
        sel = self.actions_tree.get_selection()
        model, it = sel.get_selected()
        if it is None:
            return None
        gid = model[it][0]
        gname = model[it][2]
        gprof = None if model[it][3] == "global" else model[it][3]
        for idx, g in enumerate(self.gestures):
            if (g.get("id") or 0) == gid and g.get("name") == gname and g.get("profile") == gprof:
                return idx, g
        return None

    def _on_add_clicked(self, *_args: Any) -> None:
        default_prof = "global" if self.selected_profile_filter == "All" else self.selected_profile_filter
        dlg = GestureEditDialog(
            self,
            "Add Gesture Action",
            profile=default_prof,
            profiles=self._get_all_target_profiles(),
            show_record_hint=True,
        )
        resp = dlg.run()
        name, prof, atype, cmd, btn = dlg.get_values()
        dlg.destroy()
        if resp == Gtk.ResponseType.OK and name:
            self._send_record_arm(name, atype, prof, cmd, button=btn, replace=False)

    def _on_add_example_clicked(self, *_args: Any) -> None:
        selected = self._get_selected_gesture()
        if not selected:
            self._set_status("Select a gesture first")
            return
        _, g = selected
        self._send_record_arm(
            str(g.get("name", "")),
            str(g.get("action_type", "key")),
            g.get("profile"),
            str(g.get("command", "")),
            button=g.get("button"),
            replace=False,
        )

    def _on_record_existing_clicked(self, *_args: Any) -> None:
        selected = self._get_selected_gesture()
        if not selected:
            self._set_status("Select a gesture first")
            return
        _, g = selected
        self._send_record_arm(
            str(g.get("name", "")),
            str(g.get("action_type", "key")),
            g.get("profile"),
            str(g.get("command", "")),
            button=g.get("button"),
            replace=True,
            target_id=int(g["id"]) if g.get("id") is not None else None,
        )

    def _on_edit_clicked(self, *_args: Any) -> None:
        selected = self._get_selected_gesture()
        if not selected:
            return
        idx, g = selected
        dlg = GestureEditDialog(
            self,
            f"Edit '{g.get('name', '')}'",
            name=str(g.get("name", "")),
            profile=str(g.get("profile") or "global"),
            action_type=str(g.get("action_type", "key")),
            command=str(g.get("command", "")),
            button=str(g.get("button") or ""),
            profiles=self._get_all_target_profiles(),
            show_record_hint=False,
        )
        resp = dlg.run()
        name, prof, atype, cmd, btn = dlg.get_values()
        dlg.destroy()
        if resp == Gtk.ResponseType.OK and name:
            self.gestures[idx]["name"] = name
            self.gestures[idx]["profile"] = prof
            self.gestures[idx]["action_type"] = atype
            self.gestures[idx]["command"] = cmd
            if btn:
                self.gestures[idx]["button"] = btn
            else:
                self.gestures[idx].pop("button", None)
            self._save_gestures_disk()
            self._reload_gestures()

    def _on_delete_clicked(self, *_args: Any) -> None:
        selected = self._get_selected_gesture()
        if not selected:
            return
        idx, g = selected
        self.gestures.pop(idx)
        self._save_gestures_disk()
        self._reload_gestures()
        self._set_status(f"Deleted '{g.get('name', '')}'")

    def _on_clear_history(self, *_args: Any) -> None:
        if self.history_file.exists():
            self.history_file.write_text("[]", encoding="utf-8")
        self._reload_history()

    def _on_save_prefs(self, *_args: Any) -> None:
        gen = self.raw_config.setdefault("general", {})
        gen["socket_path"] = self.pref_socket_path.get_text().strip() or DEFAULT_SOCKET_PATH
        gen["gestures_file"] = self.pref_gestures_file.get_text().strip() or str(DEFAULT_GESTURES_PATH)
        gen["history_file"] = self.pref_history_file.get_text().strip() or str(DEFAULT_HISTORY_PATH)
        gen["history_limit"] = int(self.pref_history_limit.get_value())
        gen["notify_enabled"] = self.pref_notify_enabled.get_active()
        gen["key_backend"] = self.pref_key_backend.get_active_id() or "wtype"

        rec = self.raw_config.setdefault("recognizer", {})
        rec["num_points"] = int(self.pref_num_points.get_value())
        rec["square_size"] = round(self.pref_square_size.get_value(), 1)
        rec["match_threshold"] = round(self.pref_threshold.get_value(), 2)
        rec["min_raw_points"] = int(self.pref_min_pts.get_value())
        rec["min_stroke_length"] = round(self.pref_min_length.get_value(), 1)
        rec["rotation_invariant"] = self.pref_rot_inv.get_active()
        rec["angle_range"] = round(self.pref_angle_range.get_value(), 1)
        rec["angle_precision"] = round(self.pref_angle_prec.get_value(), 1)

        ov = self.raw_config.setdefault("overlay", {})
        ov["enabled"] = self.pref_ov_enabled.get_active()
        ov["monitor"] = self.pref_ov_monitor.get_text().strip()
        ov["active_monitor_only"] = self.pref_ov_active_only.get_active()
        ov["show_feedback"] = self.pref_ov_feedback.get_active()
        ov["abs_max_x"] = round(self.pref_ov_abs_x.get_value(), 1)
        ov["abs_max_y"] = round(self.pref_ov_abs_y.get_value(), 1)
        ov["color"] = self.pref_ov_color.get_text().strip() or "#38bdf8"
        ov["opacity"] = round(self.pref_ov_opacity.get_value(), 2)
        ov["width"] = round(self.pref_ov_width.get_value(), 1)
        ov["fade_delay_ms"] = int(self.pref_ov_fade.get_value())

        lines: list[str] = []
        for section, values in self.raw_config.items():
            if not isinstance(values, dict):
                continue
            lines.append(f"[{section}]")
            for k, v in values.items():
                if isinstance(v, bool):
                    lines.append(f"{k} = {'true' if v else 'false'}")
                elif isinstance(v, (int, float)):
                    lines.append(f"{k} = {v}")
                else:
                    escaped = str(v).replace("\\", "\\\\").replace('"', '\\"')
                    lines.append(f'{k} = "{escaped}"')
            lines.append("")

        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        self.config_path.write_text("\n".join(lines), encoding="utf-8")
        self.socket_path = gen["socket_path"]
        self.gestures_file = Path(gen["gestures_file"]).expanduser()
        self.history_file = Path(gen["history_file"]).expanduser()
        self.apps_file = self.gestures_file.with_name("apps.json")
        subprocess.Popen(["systemctl", "--user", "restart", "kamvas-stroke.service"])
        self._set_status("Preferences saved & kamvas-stroke.service restarted")

class KamvasGuiApp(Gtk.Application):
    def __init__(
        self,
        config_path: Path,
        daemon_config_path: Path,
        *,
        gestures_file: Path | None = None,
        history_file: Path | None = None,
        state_file: Path | None = None,
        minimized: bool = False,
    ) -> None:
        super().__init__(application_id=APP_ID)
        self.config_path = config_path
        self.daemon_config_path = daemon_config_path
        self.gestures_file = gestures_file
        self.history_file = history_file
        self.state_file = state_file
        self._start_minimized = bool(minimized)
        self._win: KamvasGuiWindow | None = None
        self._tray: KamvasTrayIcon | None = None
        self._holding = False
        self._force_quit = False

    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        self._tray = KamvasTrayIcon(
            on_toggle=self._toggle_window,
            on_quit=self._quit_from_tray,
        )
        if self._tray.active and not self._holding:
            self.hold()
            self._holding = True

    def _on_window_delete_event(self, win: Gtk.Widget, _event: Any) -> bool:
        if not self._force_quit and self._tray is not None and self._tray.active:
            win.hide()
            return True
        return False

    def _toggle_window(self) -> None:
        if self._win is None:
            self._start_minimized = False
            self.activate()
            return
        if self._win.is_visible():
            self._win.hide()
        else:
            self._win.show()
            self._win.present()

    def _quit_from_tray(self) -> None:
        self._force_quit = True
        if self._tray is not None:
            self._tray.cleanup()
        if self._holding:
            self.release()
            self._holding = False
        self.quit()

    def do_activate(self) -> None:
        if self._win is None:
            self._win = KamvasGuiWindow(
                self,
                self.config_path,
                self.daemon_config_path,
                gestures_file=self.gestures_file,
                history_file=self.history_file,
                state_file=self.state_file,
            )
            self._win.connect("delete-event", self._on_window_delete_event)
        if self._start_minimized:
            self._start_minimized = False
            self._win.hide()
            return
        self._win.show()
        self._win.present()


@click.command(
    context_settings={
        "help_option_names": ["-h", "--help"],
        "ignore_unknown_options": True,
        "allow_extra_args": True,
    }
)
@click.option(
    "-c",
    "--config",
    type=click.Path(dir_okay=False, path_type=Path),
    default=DEFAULT_CONFIG_PATH,
    show_default=True,
    help="Path to kamvas-stroke config.toml.",
)
@click.option(
    "-d",
    "--daemon-config",
    type=click.Path(dir_okay=False, path_type=Path),
    default=lambda: Path(os.environ.get("KAMVAS_CONFIG") or str(DEFAULT_DAEMON_CONFIG_PATH)),
    show_default="KAMVAS_CONFIG or ~/.config/kamvas-daemon/config.toml",
    help="Path to kamvas-daemon config.toml.",
)
@click.option(
    "-g",
    "--gestures-file",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Override gestures JSON file path (e.g. gestures_file.json).",
)
@click.option(
    "-H",
    "--history-file",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Override history JSON file path (e.g. history_file.json).",
)
@click.option(
    "-s",
    "--state-file",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Override kamvas_daemon_state.json path.",
)
@click.option(
    "-m",
    "--minimized",
    is_flag=True,
    default=False,
    help="Start minimized in the system tray without showing the window.",
)
@click.pass_context
def main(
    ctx: click.Context,
    config: Path,
    daemon_config: Path,
    gestures_file: Path | None,
    history_file: Path | None,
    state_file: Path | None,
    minimized: bool,
) -> None:
    """Kamvas Stroke & Profile GUI."""
    app = KamvasGuiApp(
        config.expanduser(),
        daemon_config.expanduser(),
        gestures_file=gestures_file.expanduser() if gestures_file is not None else None,
        history_file=history_file.expanduser() if history_file is not None else None,
        state_file=state_file.expanduser() if state_file is not None else None,
        minimized=minimized,
    )
    app.run([sys.argv[0], *ctx.args])


if __name__ == "__main__":
    main()
