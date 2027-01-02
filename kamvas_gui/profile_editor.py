#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import selectors
import socket
import subprocess
import threading
import tomllib
from pathlib import Path
from typing import Any

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from .ui_theme import disable_scroll_value_change

try:
    from evdev import InputDevice as _EvdevInputDevice
    from evdev import ecodes as _evdev_ecodes
    from evdev import list_devices as _evdev_list_devices

    _HAS_EVDEV = True
except Exception:
    _EvdevInputDevice = None  # type: ignore[assignment]
    _evdev_ecodes = None  # type: ignore[assignment]
    _evdev_list_devices = None  # type: ignore[assignment]
    _HAS_EVDEV = False

DEFAULT_DAEMON_CONFIG_PATH = Path.home() / ".config/kamvas-daemon/config.toml"
DAEMON_CAPTURE_SOCK_PATH = "/tmp/kamvas_daemon_capture.sock"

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

_GDK_TO_EVDEV: dict[str, str] = {
    "Escape": "KEY_ESC",
    "Return": "KEY_ENTER",
    "KP_Enter": "KEY_KPENTER",
    "Tab": "KEY_TAB",
    "ISO_Left_Tab": "KEY_TAB",
    "BackSpace": "KEY_BACKSPACE",
    "Delete": "KEY_DELETE",
    "Insert": "KEY_INSERT",
    "Home": "KEY_HOME",
    "End": "KEY_END",
    "Page_Up": "KEY_PAGEUP",
    "Prior": "KEY_PAGEUP",
    "Page_Down": "KEY_PAGEDOWN",
    "Next": "KEY_PAGEDOWN",
    "Up": "KEY_UP",
    "Down": "KEY_DOWN",
    "Left": "KEY_LEFT",
    "Right": "KEY_RIGHT",
    "space": "KEY_SPACE",
    "minus": "KEY_MINUS",
    "underscore": "KEY_MINUS",
    "equal": "KEY_EQUAL",
    "plus": "KEY_EQUAL",
    "bracketleft": "KEY_LEFTBRACE",
    "braceleft": "KEY_LEFTBRACE",
    "bracketright": "KEY_RIGHTBRACE",
    "braceright": "KEY_RIGHTBRACE",
    "semicolon": "KEY_SEMICOLON",
    "colon": "KEY_SEMICOLON",
    "apostrophe": "KEY_APOSTROPHE",
    "quotedbl": "KEY_APOSTROPHE",
    "grave": "KEY_GRAVE",
    "asciitilde": "KEY_GRAVE",
    "backslash": "KEY_BACKSLASH",
    "bar": "KEY_BACKSLASH",
    "comma": "KEY_COMMA",
    "less": "KEY_COMMA",
    "period": "KEY_DOT",
    "greater": "KEY_DOT",
    "slash": "KEY_SLASH",
    "question": "KEY_SLASH",
    "Print": "KEY_SYSRQ",
    "Pause": "KEY_PAUSE",
    "Menu": "KEY_MENU",
}


def gdk_keyval_to_evdev(keyval: int) -> str | None:
    """Convert a GDK keyval into a Linux evdev KEY_* name."""
    name = Gdk.keyval_name(keyval) or ""
    if not name:
        return None
    if name in _GDK_TO_EVDEV:
        return _GDK_TO_EVDEV[name]
    if len(name) == 1 and name.isalnum():
        return f"KEY_{name.upper()}"
    if name.startswith("F") and name[1:].isdigit():
        return f"KEY_{name}"
    if name.startswith("KP_") and len(name) == 4 and name[3].isdigit():
        return f"KEY_KP{name[3]}"
    return f"KEY_{name.upper()}"


def _format_binding(value: Any) -> str:
    if isinstance(value, list):
        return ", ".join(str(x) for x in value)
    if value is None:
        return ""
    return str(value)


def _parse_binding(text: str) -> Any:
    raw = text.strip()
    if not raw:
        return ""
    if raw.startswith(("action:", "sh:")):
        return raw
    if raw.startswith("[") and raw.endswith("]"):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except json.JSONDecodeError:
            pass
    parts = [p.strip().strip('"').strip("'") for p in raw.split(",") if p.strip()]
    return parts if parts else raw


def _toml_value(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, list):
        items = ", ".join(_toml_value(x) for x in val)
        return f"[{items}]"
    escaped = str(val).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def dump_daemon_toml(data: dict[str, Any]) -> str:
    lines: list[str] = []

    for section in ("daemon", "pen_buttons", "thresholds", "debug"):
        sec = data.get(section)
        if isinstance(sec, dict):
            lines.append(f"[{section}]")
            for k, v in sec.items():
                lines.append(f"{k} = {_toml_value(v)}")
            lines.append("")

    dg = data.get("directional_gestures")
    if isinstance(dg, dict):
        lines.append("[directional_gestures]")
        for k, v in dg.items():
            if k != "bindings":
                lines.append(f"{k} = {_toml_value(v)}")
        lines.append("")
        bindings = dg.get("bindings")
        if isinstance(bindings, dict):
            lines.append("[directional_gestures.bindings]")
            for k, v in bindings.items():
                lines.append(f"{k} = {_toml_value(v)}")
            lines.append("")

    tg = data.get("tablet_grab")
    if not isinstance(tg, dict):
        tg = data.get("experimental_tablet_grab")
    if isinstance(tg, dict):
        lines.append("[tablet_grab]")
        for k, v in tg.items():
            lines.append(f"{k} = {_toml_value(v)}")
        lines.append("")

    mg = data.get("mouse_grab")
    if isinstance(mg, dict):
        lines.append("[mouse_grab]")
        for k, v in mg.items():
            lines.append(f"{k} = {_toml_value(v)}")
        lines.append("")

    tpg = data.get("touchpad_grab")
    if isinstance(tpg, dict):
        lines.append("[touchpad_grab]")
        for k, v in tpg.items():
            lines.append(f"{k} = {_toml_value(v)}")
        lines.append("")

    ks = data.get("keyboard_sequences")
    if isinstance(ks, dict):
        lines.append("[keyboard_sequences]")
        for k, v in ks.items():
            if k != "rules":
                lines.append(f"{k} = {_toml_value(v)}")
        lines.append("")
        for rule in ks.get("rules", []):
            if not isinstance(rule, dict):
                continue
            lines.append("[[keyboard_sequences.rules]]")
            for rk in ("sequence", "action", "profile", "enabled"):
                if rk in rule:
                    lines.append(f"{rk} = {_toml_value(rule[rk])}")
            lines.append("")

    for section, val in data.items():
        if section in {
            "daemon",
            "pen_buttons",
            "thresholds",
            "debug",
            "directional_gestures",
            "tablet_grab",
            "mouse_grab",
            "touchpad_grab",
            "keyboard_sequences",
            "experimental_tablet_grab",
            "app_profiles",
            "auto_switch_rules",
            "profiles",
        }:
            continue
        if isinstance(val, dict):
            lines.append(f"[{section}]")
            for k, v in val.items():
                lines.append(f"{k} = {_toml_value(v)}")
            lines.append("")

    as_rules = data.get("auto_switch_rules")
    if isinstance(as_rules, list) and as_rules:
        for rule in as_rules:
            if not isinstance(rule, dict):
                continue
            lines.append("[[auto_switch_rules]]")
            for rk in (
                "profile",
                "enabled",
                "match_mode",
                "match_type",
                "app_id",
                "win_class",
                "title",
                "workspace",
                "output",
                "keyword",
                "tablet_connected",
            ):
                if rk in rule and rule[rk] != "":
                    lines.append(f"{rk} = {_toml_value(rule[rk])}")
            lines.append("")

    app_profs = data.get("app_profiles")
    if isinstance(app_profs, dict) and app_profs:
        lines.append("[app_profiles]")
        for matcher, target_prof in app_profs.items():
            lines.append(f"{_toml_value(str(matcher))} = {_toml_value(str(target_prof))}")
        lines.append("")

    profiles = data.get("profiles", {})
    if isinstance(profiles, dict):
        for pname, pdata in profiles.items():
            if not isinstance(pdata, dict):
                continue
            lines.append(f"[profiles.{pname}]")
            for meta_key in ("icon", "class"):
                if meta_key in pdata:
                    lines.append(f"{meta_key} = {_toml_value(pdata[meta_key])}")
            lines.append("")

            keys = pdata.get("keys", {})
            if isinstance(keys, dict) and keys:
                lines.append(f"[profiles.{pname}.keys]")
                for kname, kval in keys.items():
                    lines.append(f'"{kname}" = {_toml_value(kval)}')
                lines.append("")

            for map_name in ("wheel_rel_map", "wheel_key_map"):
                mp = pdata.get(map_name, {})
                if isinstance(mp, dict) and mp:
                    lines.append(f"[profiles.{pname}.{map_name}]")
                    for mk, mv in mp.items():
                        lines.append(f"{mk} = {_toml_value(mv)}")
                    lines.append("")

            wheels = pdata.get("wheels", {})
            if isinstance(wheels, dict):
                for wid, modes in wheels.items():
                    if not isinstance(modes, list):
                        continue
                    for mode in modes:
                        if not isinstance(mode, dict):
                            continue
                        lines.append(f"[[profiles.{pname}.wheels.{wid}]]")
                        for mk in ("name", "icon", "class", "cw", "ccw"):
                            if mk in mode:
                                lines.append(f"{mk} = {_toml_value(mode[mk])}")
                        mods = mode.get("modifiers")
                        if isinstance(mods, dict) and mods:
                            lines.append("")
                            for mod_key, mod_val in mods.items():
                                if not isinstance(mod_val, dict):
                                    continue
                                mk_str = str(mod_key).strip()
                                if not mk_str:
                                    continue
                                if mk_str.replace("_", "").isalnum():
                                    hdr_key = mk_str
                                else:
                                    hdr_key = _toml_value(mk_str)
                                lines.append(f"[profiles.{pname}.wheels.{wid}.modifiers.{hdr_key}]")
                                for subk in ("cw", "ccw"):
                                    if subk in mod_val and mod_val[subk] not in (None, ""):
                                        lines.append(f"{subk} = {_toml_value(mod_val[subk])}")
                                lines.append("")
                        else:
                            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _collect_wheel_ids(raw_data: dict[str, Any]) -> list[str]:
    wids: set[str] = {"wheel1", "wheel2"}
    for pdata in raw_data.get("profiles", {}).values():
        if not isinstance(pdata, dict):
            continue
        for wid in pdata.get("wheels", {}):
            wids.add(str(wid))
        for wid in pdata.get("wheel_rel_map", {}).values():
            wids.add(str(wid))
        for target in pdata.get("wheel_key_map", {}).values():
            if isinstance(target, list) and target:
                wids.add(str(target[0]))
    return sorted(wids)


def _collect_trigger_keys(raw_data: dict[str, Any]) -> list[str]:
    suggestions: list[str] = []
    seen: set[str] = set()

    def _add(item: str) -> None:
        if item and item not in seen:
            seen.add(item)
            suggestions.append(item)

    pen_btns = raw_data.get("pen_buttons", {})
    base_pen = [
        str(v).strip()
        for v in pen_btns.values()
        if isinstance(v, str) and v.strip()
    ] or ["BTN_STYLUS2", "BTN_STYLUS", "BTN_STYLUS3"]

    for btn in base_pen:
        _add(f"{btn}:HOVER")
        _add(f"{btn}:TOUCH")
        _add(btn)

    for pdata in raw_data.get("profiles", {}).values():
        if not isinstance(pdata, dict):
            continue
        for k in pdata.get("keys", {}):
            _add(str(k))

    for n in range(13, 25):
        _add(f"KEY_F{n}")

    return suggestions


def _collect_action_suggestions(raw_data: dict[str, Any]) -> list[str]:
    suggestions: list[str] = []
    seen: set[str] = set()

    def _add(item: str) -> None:
        s = item.strip()
        if s and s not in seen:
            seen.add(s)
            suggestions.append(s)

    _add("action:cycle_profile")
    for pname in raw_data.get("profiles", {}):
        _add(f"action:set_profile:{pname}")
    for wid in _collect_wheel_ids(raw_data):
        _add(f"action:cycle_wheel_mode:{wid}")
    _add("action:radial_menu:default")
    _add("action:radial_menu:default:auto")
    _add("action:radial_menu_hold:default")
    for ptr_act in (
        "action:pointer_move:24:0",
        "action:pointer_move:-24:0",
        "action:pointer_move:0:24",
        "action:pointer_move:0:-24",
        "action:pointer_scroll:v:-1",
        "action:pointer_scroll:v:1",
        "action:pointer_scroll:h:1",
        "action:pointer_scroll:h:-1",
        "action:pointer_click:left",
        "action:pointer_click:right",
        "action:pointer_click:middle",
        "action:pointer_double_click:left",
        "action:pointer_toggle_drag:left",
    ):
        _add(ptr_act)
    swaypie_cfg = Path("~/git-stuff/swaypie/menu.toml").expanduser()
    if swaypie_cfg.is_file():
        try:
            sp_data = tomllib.loads(swaypie_cfg.read_text(encoding="utf-8"))
            for sp_prof in sp_data.get("profiles", {}):
                _add(f"action:radial_menu:{sp_prof}")
                _add(f"action:radial_menu_hold:{sp_prof}")
        except Exception:
            pass
    _add("sh:")

    # Also include every binding already defined anywhere in config.toml
    dg_bindings = raw_data.get("directional_gestures", {}).get("bindings", {})
    if isinstance(dg_bindings, dict):
        for val in dg_bindings.values():
            _add(_format_binding(val))

    for pdata in raw_data.get("profiles", {}).values():
        if not isinstance(pdata, dict):
            continue
        for val in pdata.get("keys", {}).values():
            _add(_format_binding(val))
        for modes in pdata.get("wheels", {}).values():
            if not isinstance(modes, list):
                continue
            for mode in modes:
                if isinstance(mode, dict):
                    _add(_format_binding(mode.get("cw")))
                    _add(_format_binding(mode.get("ccw")))
                    mods = mode.get("modifiers")
                    if isinstance(mods, dict):
                        for mval in mods.values():
                            if isinstance(mval, dict):
                                _add(_format_binding(mval.get("cw")))
                                _add(_format_binding(mval.get("ccw")))

    return suggestions


def _attach_completion(entry: Gtk.Entry, items: list[str]) -> None:
    store = Gtk.ListStore(str)
    for item in items:
        store.append([item])
    comp = Gtk.EntryCompletion()
    comp.set_model(store)
    comp.set_text_column(0)
    comp.set_minimum_key_length(1)
    comp.set_inline_completion(False)
    comp.set_popup_completion(True)
    entry.set_completion(comp)


_EVDEV_CODE_FALLBACK: dict[int, str] = {
    0x14A: "BTN_TOUCH",
    0x14B: "BTN_STYLUS",
    0x14C: "BTN_STYLUS2",
    0x149: "BTN_STYLUS3",
}


def _evdev_code_to_name(code: int) -> str | None:
    if not _HAS_EVDEV or _evdev_ecodes is None:
        return None
    raw = _evdev_ecodes.KEY.get(code) or _evdev_ecodes.BTN.get(code)
    if isinstance(raw, (list, tuple)) and raw:
        return str(raw[0])
    if isinstance(raw, str):
        return raw
    if code in _EVDEV_CODE_FALLBACK:
        return _EVDEV_CODE_FALLBACK[code]
    return None


def _is_ignored_evdev_trigger(name: str) -> bool:
    if not name:
        return True
    if name in {"BTN_LEFT", "BTN_RIGHT", "BTN_TOUCH"}:
        return True
    if name.startswith("BTN_TOOL_"):
        return True
    return False


class _EvdevKeyCaptureDialog(Gtk.Dialog):
    """Modal dialog that captures a key, chord, or physical evdev button (including stylus)."""

    def __init__(self, parent: Gtk.Window, *, allow_modifiers: bool = True) -> None:
        title = "Capture Evdev Key" if allow_modifiers else "Capture Trigger (Key / Pen Button)"
        super().__init__(title=title, transient_for=parent, flags=0)
        self.set_default_size(400, 180 if not allow_modifiers else 150)
        self.allow_modifiers = allow_modifiers
        self.add_button("Cancel", Gtk.ResponseType.CANCEL)
        self.ok_button = self.add_button("Use Key" if allow_modifiers else "Use Input", Gtk.ResponseType.OK)
        self.ok_button.set_sensitive(False)

        self.captured_value: str = ""
        self._raw_captured_name: str = ""
        self._raw_captured_is_pen: bool = False
        self._raw_detected_touch: bool = False

        self._stop_evdev = threading.Event()
        self._wake_r: int | None = None
        self._wake_w: int | None = None
        self._evdev_thread: threading.Thread | None = None

        box = self.get_content_area()
        box.set_spacing(10)
        box.set_margin_top(16)
        box.set_margin_bottom(12)
        box.set_margin_start(16)
        box.set_margin_end(16)

        prompt = Gtk.Label(
            label="Press any key or shortcut (e.g. Ctrl+Z, B, ]):"
            if allow_modifiers
            else "Press any ExpressKey, keyboard key, or pen button (e.g. BTN_STYLUS, F13):"
        )
        prompt.set_line_wrap(True)
        box.pack_start(prompt, False, False, 0)

        self.preview_label = Gtk.Label()
        self.preview_label.set_markup("<span size='large' weight='bold'>Waiting for input...</span>")
        box.pack_start(self.preview_label, True, True, 0)

        self.ctx_combo: Gtk.ComboBoxText | None = None
        if not allow_modifiers:
            ctx_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            ctx_row.pack_start(Gtk.Label(label="Pen context:", xalign=0.0), False, False, 0)
            self.ctx_combo = Gtk.ComboBoxText()
            self.ctx_combo.append("auto", "Auto (:HOVER / :TOUCH)")
            self.ctx_combo.append("none", "Always (no suffix)")
            self.ctx_combo.append("HOVER", "Force :HOVER")
            self.ctx_combo.append("TOUCH", "Force :TOUCH")
            self.ctx_combo.set_active_id("auto")
            self.ctx_combo.connect("changed", self._on_context_changed)
            ctx_row.pack_start(self.ctx_combo, True, True, 0)
            box.pack_start(ctx_row, False, False, 0)

        self.add_events(Gdk.EventMask.KEY_PRESS_MASK)
        self.connect("key-press-event", self._on_key_press)
        self.connect("response", lambda *_: self._stop_evdev_listener())
        self.connect("destroy", lambda *_: self._stop_evdev_listener())
        disable_scroll_value_change(self)
        self.show_all()

        if not allow_modifiers:
            self._start_evdev_listener()

    def _format_captured_trigger(self) -> str:
        name = self._raw_captured_name
        if not name:
            return ""
        if not self._raw_captured_is_pen or self.ctx_combo is None:
            return name
        mode = self.ctx_combo.get_active_id() or "auto"
        if mode == "none":
            return name
        if mode in ("HOVER", "TOUCH"):
            return f"{name}:{mode}"
        return f"{name}:{'TOUCH' if self._raw_detected_touch else 'HOVER'}"

    def _set_captured_preview(self, text: str) -> None:
        self.captured_value = text
        escaped = GLib.markup_escape_text(text)
        self.preview_label.set_markup(f"<span size='x-large' weight='bold'>{escaped}</span>")
        self.ok_button.set_sensitive(bool(text))

    def _on_context_changed(self, *_args: Any) -> None:
        if self._raw_captured_name:
            self._set_captured_preview(self._format_captured_trigger())

    def _start_evdev_listener(self) -> None:
        try:
            self._wake_r, self._wake_w = os.pipe()
            os.set_blocking(self._wake_r, False)
            os.set_blocking(self._wake_w, False)
        except OSError:
            self._wake_r = None
            self._wake_w = None
            return
        self._evdev_thread = threading.Thread(
            target=self._evdev_worker,
            name="kamvas-gui-evdev-capture",
            daemon=True,
        )
        self._evdev_thread.start()

    def _stop_evdev_listener(self) -> None:
        self._stop_evdev.set()
        if self._wake_w is not None:
            try:
                os.write(self._wake_w, b"q")
            except OSError:
                pass
        if self._evdev_thread is not None and self._evdev_thread.is_alive():
            self._evdev_thread.join(timeout=0.4)
        for attr in ("_wake_r", "_wake_w"):
            fd = getattr(self, attr)
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
                setattr(self, attr, None)

    def _evdev_worker(self) -> None:
        sel = selectors.DefaultSelector()
        devices: list[Any] = []
        touch_state: dict[int, bool] = {}
        daemon_sock: socket.socket | None = None
        daemon_buf = b""
        try:
            if self._wake_r is not None:
                sel.register(self._wake_r, selectors.EVENT_READ, data=("wake", None))

            # 1. Connect to running kamvas_daemon capture socket (bypasses EVIOCGRAB!)
            if os.path.exists(DAEMON_CAPTURE_SOCK_PATH):
                try:
                    daemon_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    daemon_sock.settimeout(0.3)
                    daemon_sock.connect(DAEMON_CAPTURE_SOCK_PATH)
                    daemon_sock.setblocking(False)
                    sel.register(daemon_sock.fileno(), selectors.EVENT_READ, data=("daemon", daemon_sock))
                except OSError:
                    if daemon_sock is not None:
                        try:
                            daemon_sock.close()
                        except OSError:
                            pass
                        daemon_sock = None

            # 2. Also watch local un-grabbed evdev devices (keyboards, ExpressKeys, etc.)
            if _HAS_EVDEV and _evdev_list_devices is not None and _EvdevInputDevice is not None and _evdev_ecodes is not None:
                for path in _evdev_list_devices():
                    try:
                        dev = _EvdevInputDevice(path)
                        dname = (dev.name or "").strip()
                        if dname.startswith("Kamvas-Virtual-"):
                            dev.close()
                            continue
                        caps = dev.capabilities(absinfo=False)
                        if _evdev_ecodes.EV_KEY not in caps:
                            dev.close()
                            continue
                        os.set_blocking(dev.fd, False)
                        sel.register(dev.fd, selectors.EVENT_READ, data=("evdev", dev))
                        devices.append(dev)
                        touch_state[dev.fd] = False
                    except OSError:
                        continue

            while not self._stop_evdev.is_set():
                try:
                    events = sel.select(timeout=0.25)
                except OSError:
                    break
                for key, _mask in events:
                    kind, obj = key.data
                    if kind == "wake" or obj is None:
                        continue
                    if kind == "daemon":
                        try:
                            chunk = obj.recv(1024)
                            if not chunk:
                                try:
                                    sel.unregister(obj.fileno())
                                except Exception:
                                    pass
                                continue
                            daemon_buf += chunk
                            while b"\n" in daemon_buf:
                                line, daemon_buf = daemon_buf.split(b"\n", 1)
                                try:
                                    msg = json.loads(line.decode("utf-8", errors="replace"))
                                    name = str(msg.get("name", "")).strip()
                                    if name and not _is_ignored_evdev_trigger(name):
                                        is_touch = bool(msg.get("touch", False))
                                        GLib.idle_add(self._on_evdev_captured, name, is_touch)
                                except Exception:
                                    pass
                        except BlockingIOError:
                            continue
                        except OSError:
                            try:
                                sel.unregister(obj.fileno())
                            except Exception:
                                pass
                        continue

                    dev = obj
                    try:
                        for ev in dev.read():
                            if ev.type != _evdev_ecodes.EV_KEY:
                                continue
                            if ev.code == _evdev_ecodes.BTN_TOUCH:
                                touch_state[dev.fd] = ev.value != 0
                                continue
                            if ev.code == _evdev_ecodes.BTN_TOOL_PEN and ev.value == 0:
                                touch_state[dev.fd] = False
                                continue
                            if ev.value != 1:
                                continue
                            name = _evdev_code_to_name(ev.code)
                            if not name or _is_ignored_evdev_trigger(name):
                                continue
                            is_touch = bool(touch_state.get(dev.fd, False))
                            GLib.idle_add(self._on_evdev_captured, name, is_touch)
                    except BlockingIOError:
                        continue
                    except OSError:
                        try:
                            sel.unregister(dev.fd)
                        except Exception:
                            pass
        finally:
            sel.close()
            if daemon_sock is not None:
                try:
                    daemon_sock.close()
                except OSError:
                    pass
            for dev in devices:
                try:
                    dev.close()
                except OSError:
                    pass

    def _on_evdev_captured(self, name: str, is_touch: bool) -> bool:
        if self._stop_evdev.is_set():
            return False
        self._raw_captured_name = name
        self._raw_captured_is_pen = name.startswith("BTN_STYLUS")
        self._raw_detected_touch = is_touch
        self._set_captured_preview(self._format_captured_trigger())
        return False

    def _on_key_press(self, _widget: Gtk.Widget, event: Gdk.EventKey) -> bool:
        if event.keyval in _MODIFIER_KEYVALS:
            return True

        ev_key = gdk_keyval_to_evdev(event.keyval)
        if not ev_key:
            return True

        parts: list[str] = []
        if self.allow_modifiers:
            state = event.state
            if state & Gdk.ModifierType.CONTROL_MASK:
                parts.append("KEY_LEFTCTRL")
            if state & Gdk.ModifierType.SHIFT_MASK:
                parts.append("KEY_LEFTSHIFT")
            if state & Gdk.ModifierType.MOD1_MASK:
                parts.append("KEY_LEFTALT")
            if state & Gdk.ModifierType.SUPER_MASK:
                parts.append("KEY_LEFTMETA")

        parts.append(ev_key)
        self._raw_captured_name = ", ".join(parts)
        self._raw_captured_is_pen = False
        self._raw_detected_touch = False
        self._set_captured_preview(self._raw_captured_name)
        return True


class _SelectorBox(Gtk.Box):
    """ComboBoxText with entry + dynamic autocomplete + optional evdev key capture."""

    def __init__(
        self,
        parent_dlg: Gtk.Window,
        items: list[str],
        initial_text: str = "",
        placeholder: str = "",
        *,
        allow_modifiers: bool = True,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.parent_dlg = parent_dlg
        self.allow_modifiers = allow_modifiers

        self.combo = Gtk.ComboBoxText.new_with_entry()
        for item in items:
            self.combo.append_text(item)

        self.entry: Gtk.Entry = self.combo.get_child()
        self.entry.set_text(initial_text)
        if placeholder:
            self.entry.set_placeholder_text(placeholder)
        self.entry.set_hexpand(True)
        _attach_completion(self.entry, items)

        btn_label = "Capture KEY_*" if allow_modifiers else "Capture..."
        self.capture_btn = Gtk.Button(label=btn_label)
        self.capture_btn.connect("clicked", self._on_capture)

        self.pack_start(self.combo, True, True, 0)
        self.pack_start(self.capture_btn, False, False, 0)

    def _on_capture(self, *_args: Any) -> None:
        dlg = _EvdevKeyCaptureDialog(self.parent_dlg, allow_modifiers=self.allow_modifiers)
        resp = dlg.run()
        val = dlg.captured_value
        dlg.destroy()
        if resp == Gtk.ResponseType.OK and val:
            self.entry.set_text(val)

    def get_text(self) -> str:
        return self.entry.get_text().strip()


class _KeyBindingDialog(Gtk.Dialog):
    def __init__(
        self,
        parent: Gtk.Window,
        title: str,
        raw_data: dict[str, Any],
        key_name: str = "",
        binding: str = "",
    ) -> None:
        super().__init__(title=title, transient_for=parent, flags=0)
        self.set_default_size(520, 170)
        self.add_button("Cancel", Gtk.ResponseType.CANCEL)
        self.add_button("Save", Gtk.ResponseType.OK)

        box = self.get_content_area()
        box.set_spacing(8)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)

        grid = Gtk.Grid(column_spacing=10, row_spacing=8)
        box.pack_start(grid, True, True, 0)

        self.key_selector = _SelectorBox(
            self,
            _collect_trigger_keys(raw_data),
            initial_text=key_name,
            placeholder="ex: BTN_STYLUS:HOVER, KEY_F13",
            allow_modifiers=False,
        )
        self.bind_selector = _SelectorBox(
            self,
            _collect_action_suggestions(raw_data),
            initial_text=binding,
            placeholder="ex: KEY_LEFTCTRL, KEY_Z | action:... | sh:...",
            allow_modifiers=True,
        )

        grid.attach(Gtk.Label(label="Button / Key:", xalign=0.0), 0, 0, 1, 1)
        grid.attach(self.key_selector, 1, 0, 1, 1)
        grid.attach(Gtk.Label(label="Action:", xalign=0.0), 0, 1, 1, 1)
        grid.attach(self.bind_selector, 1, 1, 1, 1)
        disable_scroll_value_change(self)
        self.show_all()


class _WheelModifierDialog(Gtk.Dialog):
    def __init__(
        self,
        parent: Gtk.Window,
        title: str,
        action_items: list[str],
        *,
        modifier: str = "ALT",
        cw: str = "",
        ccw: str = "",
    ) -> None:
        super().__init__(title=title, transient_for=parent, flags=0)
        self.set_default_size(520, 210)
        self.add_button("Cancel", Gtk.ResponseType.CANCEL)
        self.add_button("Save", Gtk.ResponseType.OK)

        box = self.get_content_area()
        box.set_spacing(8)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)

        grid = Gtk.Grid(column_spacing=10, row_spacing=8)
        box.pack_start(grid, True, True, 0)

        self.mod_combo = Gtk.ComboBoxText.new_with_entry()
        for preset in ("ALT", "SHIFT", "CTRL", "META", "ALT+SHIFT", "CTRL+ALT", "CTRL+SHIFT", "BTN_STYLUS", "BTN_STYLUS2"):
            self.mod_combo.append_text(preset)
        self.mod_combo.get_child().set_text(modifier)
        self.mod_combo.set_hexpand(True)

        self.cw_selector = _SelectorBox(
            self,
            action_items,
            initial_text=cw,
            placeholder="ex: action:pointer_move:0:24",
            allow_modifiers=True,
        )
        self.ccw_selector = _SelectorBox(
            self,
            action_items,
            initial_text=ccw,
            placeholder="ex: action:pointer_move:0:-24",
            allow_modifiers=True,
        )

        grid.attach(Gtk.Label(label="Held Modifier:", xalign=0.0), 0, 0, 1, 1)
        grid.attach(self.mod_combo, 1, 0, 1, 1)
        grid.attach(Gtk.Label(label="CW Action:", xalign=0.0), 0, 1, 1, 1)
        grid.attach(self.cw_selector, 1, 1, 1, 1)
        grid.attach(Gtk.Label(label="CCW Action:", xalign=0.0), 0, 2, 1, 1)
        grid.attach(self.ccw_selector, 1, 2, 1, 1)
        disable_scroll_value_change(self)
        self.show_all()


class _WheelModeDialog(Gtk.Dialog):
    def __init__(
        self,
        parent: Gtk.Window,
        title: str,
        raw_data: dict[str, Any],
        *,
        wheel_id: str = "wheel1",
        wheel_choices: list[str] | None = None,
        name: str = "",
        icon: str = "",
        css_class: str = "",
        cw: str = "",
        ccw: str = "",
        modifiers: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(title=title, transient_for=parent, flags=0)
        self.set_default_size(580, 460)
        self.add_button("Cancel", Gtk.ResponseType.CANCEL)
        self.add_button("Save", Gtk.ResponseType.OK)

        box = self.get_content_area()
        box.set_spacing(8)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)

        grid = Gtk.Grid(column_spacing=10, row_spacing=8)
        box.pack_start(grid, False, False, 0)

        self.wheel_combo = Gtk.ComboBoxText.new_with_entry()
        for w in (wheel_choices if wheel_choices is not None else _collect_wheel_ids(raw_data)):
            self.wheel_combo.append_text(w)
        self.wheel_combo.get_child().set_text(wheel_id)

        self.name_entry = Gtk.Entry(text=name)
        self.icon_entry = Gtk.Entry(text=icon)
        self.class_entry = Gtk.Entry(text=css_class)

        self._action_items = _collect_action_suggestions(raw_data)
        self.cw_selector = _SelectorBox(
            self,
            self._action_items,
            initial_text=cw,
            placeholder="ex: KEY_RIGHTBRACE | action:... | sh:...",
            allow_modifiers=True,
        )
        self.ccw_selector = _SelectorBox(
            self,
            self._action_items,
            initial_text=ccw,
            placeholder="ex: KEY_LEFTBRACE | action:... | sh:...",
            allow_modifiers=True,
        )

        rows = [
            ("Wheel:", self.wheel_combo),
            ("Mode Name:", self.name_entry),
            ("Icon:", self.icon_entry),
            ("CSS Class:", self.class_entry),
            ("CW Action:", self.cw_selector),
            ("CCW Action:", self.ccw_selector),
        ]
        for idx, (lbl, widget) in enumerate(rows):
            grid.attach(Gtk.Label(label=lbl, xalign=0.0), 0, idx, 1, 1)
            grid.attach(widget, 1, idx, 1, 1)

        mod_lbl = Gtk.Label(label="Modifiers (optional overrides while held, e.g. ALT, ALT+SHIFT):", xalign=0.0)
        mod_lbl.get_style_context().add_class("dim-label")
        box.pack_start(mod_lbl, False, False, 0)

        self.mods_store = Gtk.ListStore(str, str, str)
        if isinstance(modifiers, dict):
            for mk, mv in modifiers.items():
                if isinstance(mv, dict):
                    self.mods_store.append([
                        str(mk),
                        _format_binding(mv.get("cw")),
                        _format_binding(mv.get("ccw")),
                    ])

        self.mods_tree = Gtk.TreeView(model=self.mods_store)
        self.mods_tree.connect("row-activated", lambda *_: self._on_edit_mod())
        for idx, mtitle in enumerate(("Modifier", "CW Action", "CCW Action")):
            col = Gtk.TreeViewColumn(mtitle, Gtk.CellRendererText(), text=idx)
            col.set_resizable(True)
            if idx in (1, 2):
                col.set_expand(True)
            self.mods_tree.append_column(col)
        sc_mods = Gtk.ScrolledWindow()
        sc_mods.set_min_content_height(110)
        sc_mods.add(self.mods_tree)
        box.pack_start(sc_mods, True, True, 0)

        mod_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for blbl, bcb in (
            ("Add Modifier", self._on_add_mod),
            ("Edit Modifier", self._on_edit_mod),
            ("Remove Modifier", self._on_del_mod),
        ):
            btn = Gtk.Button(label=blbl)
            btn.connect("clicked", bcb)
            mod_btns.pack_start(btn, False, False, 0)
        box.pack_start(mod_btns, False, False, 0)

        disable_scroll_value_change(self)
        self.show_all()

    def _on_add_mod(self, *_args: Any) -> None:
        dlg = _WheelModifierDialog(self, "Add Wheel Modifier", self._action_items)
        if dlg.run() == Gtk.ResponseType.OK:
            mk = dlg.mod_combo.get_active_text().strip()
            cw_t = dlg.cw_selector.get_text().strip()
            ccw_t = dlg.ccw_selector.get_text().strip()
            if mk and (cw_t or ccw_t):
                self.mods_store.append([mk, cw_t, ccw_t])
        dlg.destroy()

    def _on_edit_mod(self, *_args: Any) -> None:
        model, it = self.mods_tree.get_selection().get_selected()
        if it is None:
            return
        dlg = _WheelModifierDialog(
            self,
            f"Edit Modifier '{model[it][0]}'",
            self._action_items,
            modifier=model[it][0],
            cw=model[it][1],
            ccw=model[it][2],
        )
        if dlg.run() == Gtk.ResponseType.OK:
            mk = dlg.mod_combo.get_active_text().strip()
            cw_t = dlg.cw_selector.get_text().strip()
            ccw_t = dlg.ccw_selector.get_text().strip()
            if mk and (cw_t or ccw_t):
                model[it][0] = mk
                model[it][1] = cw_t
                model[it][2] = ccw_t
        dlg.destroy()

    def _on_del_mod(self, *_args: Any) -> None:
        model, it = self.mods_tree.get_selection().get_selected()
        if it is not None:
            model.remove(it)

    def get_modifiers(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for row in self.mods_store:
            mk = str(row[0]).strip()
            if not mk:
                continue
            entry: dict[str, Any] = {}
            cw_p = _parse_binding(str(row[1]))
            ccw_p = _parse_binding(str(row[2]))
            if cw_p not in (None, ""):
                entry["cw"] = cw_p
            if ccw_p not in (None, ""):
                entry["ccw"] = ccw_p
            if entry:
                out[mk] = entry
        return out



def _extract_sway_matcher(node: dict[str, Any]) -> str | None:
    app_id = node.get("app_id")
    if app_id and str(app_id).strip():
        return f"app_id={str(app_id).strip()}"
    win_props = node.get("window_properties") or {}
    x11_class = win_props.get("class")
    if x11_class and str(x11_class).strip():
        return f"class={str(x11_class).strip()}"
    return None


def _list_sway_windows_detailed() -> list[dict[str, str]]:
    try:
        out = subprocess.check_output(
            ["swaymsg", "-t", "get_tree"],
            stderr=subprocess.DEVNULL,
            timeout=1.5,
        )
        tree = json.loads(out.decode("utf-8", errors="ignore"))
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return []

    results: list[dict[str, str]] = []
    my_pid = os.getpid()

    def _walk(node: dict[str, Any], cur_out: str, cur_ws: str) -> None:
        ntype = node.get("type")
        if ntype == "output" and node.get("name") and node.get("name") != "__i3":
            cur_out = str(node.get("name")).strip()
        elif ntype == "workspace" and node.get("name") and node.get("name") != "__i3_scratch":
            cur_ws = str(node.get("name")).strip()

        if ntype in ("con", "floating_con"):
            if node.get("pid") != my_pid and node.get("app_id") != "org.iacchus.kamvas_stroke_gui":
                app_id = str(node.get("app_id") or "").strip()
                win_props = node.get("window_properties") or {}
                win_class = str(win_props.get("class") or "").strip()
                title = str(node.get("name") or "").strip()
                if app_id or win_class or title:
                    ident = app_id or win_class or title
                    short_title = title[:34] + "..." if len(title) > 34 else title
                    lbl = f"{ident}  [ws:{cur_ws or '?'} | {cur_out or '?'}]"
                    if short_title and short_title != ident:
                        lbl += f" ({short_title})"
                    results.append(
                        {
                            "app_id": app_id,
                            "win_class": win_class,
                            "title": title,
                            "workspace": cur_ws,
                            "output": cur_out,
                            "label": lbl,
                        }
                    )
        for k in ("nodes", "floating_nodes"):
            for child in node.get(k, []) or []:
                _walk(child, cur_out, cur_ws)

    _walk(tree, "", "")
    return results


def _find_focused_sway_window_info() -> dict[str, str] | None:
    try:
        out = subprocess.check_output(
            ["swaymsg", "-t", "get_tree"],
            stderr=subprocess.DEVNULL,
            timeout=1.5,
        )
        tree = json.loads(out.decode("utf-8", errors="ignore"))
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return None

    def _walk(node: dict[str, Any], cur_out: str, cur_ws: str) -> dict[str, str] | None:
        ntype = node.get("type")
        if ntype == "output" and node.get("name") and node.get("name") != "__i3":
            cur_out = str(node.get("name")).strip()
        elif ntype == "workspace" and node.get("name") and node.get("name") != "__i3_scratch":
            cur_ws = str(node.get("name")).strip()
        if node.get("focused") is True:
            win_props = node.get("window_properties") or {}
            return {
                "app_id": str(node.get("app_id") or "").strip(),
                "win_class": str(win_props.get("class") or "").strip(),
                "title": str(node.get("name") or "").strip(),
                "workspace": cur_ws,
                "output": cur_out,
            }
        for k in ("nodes", "floating_nodes"):
            for child in node.get(k, []) or []:
                found = _walk(child, cur_out, cur_ws)
                if found is not None:
                    return found
        return None

    return _walk(tree, "", "")


class _AutoSwitchRuleDialog(Gtk.Dialog):
    def __init__(
        self,
        parent: Gtk.Window,
        title: str,
        profile_names: list[str],
        *,
        rule: dict[str, Any] | None = None,
        target_profile: str = "",
    ) -> None:
        super().__init__(title=title, transient_for=parent, flags=0)
        self.set_default_size(560, 420)
        self.add_button("Cancel", Gtk.ResponseType.CANCEL)
        self.add_button("Save Rule", Gtk.ResponseType.OK)

        self._sub_proc: subprocess.Popen[str] | None = None
        self._cancelled = False
        self._open_windows: list[dict[str, str]] = _list_sway_windows_detailed()
        r = rule or {}

        box = self.get_content_area()
        box.set_spacing(10)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(14)
        box.set_margin_end(14)

        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.open_combo = Gtk.ComboBoxText()
        self.open_combo.append_text("-- Auto-fill from open Sway window --")
        for w in self._open_windows:
            self.open_combo.append_text(w["label"])
        self.open_combo.set_active(0)
        self.open_combo.set_hexpand(True)
        self.open_combo.connect("changed", self._on_open_changed)

        self.pick_btn = Gtk.Button(label="Pick Window...")
        self.pick_btn.connect("clicked", self._on_pick_clicked)
        top_row.pack_start(self.open_combo, True, True, 0)
        top_row.pack_start(self.pick_btn, False, False, 0)
        box.pack_start(top_row, False, False, 0)

        grid = Gtk.Grid(column_spacing=10, row_spacing=7)
        box.pack_start(grid, True, True, 0)

        self.profile_combo = Gtk.ComboBoxText()
        for pname in profile_names:
            self.profile_combo.append(pname, pname)
        init_prof = str(r.get("profile") or target_profile or "")
        if init_prof and init_prof in profile_names:
            self.profile_combo.set_active_id(init_prof)
        elif profile_names:
            self.profile_combo.set_active(0)

        self.enabled_chk = Gtk.CheckButton(label="Rule enabled")
        self.enabled_chk.set_active(bool(r.get("enabled", True)))

        self.match_mode_combo = Gtk.ComboBoxText()
        self.match_mode_combo.append("all", "All filled criteria (AND)")
        self.match_mode_combo.append("any", "Any filled criterion (OR)")
        mm = str(r.get("match_mode", "all")).strip().lower()
        self.match_mode_combo.set_active_id(mm if mm in ("all", "any") else "all")

        self.match_type_combo = Gtk.ComboBoxText()
        self.match_type_combo.append("contains", "Contains (case-insensitive)")
        self.match_type_combo.append("exact", "Exact match")
        self.match_type_combo.append("regex", "Regular expression")
        mt = str(r.get("match_type", "contains")).strip().lower()
        self.match_type_combo.set_active_id(mt if mt in ("contains", "exact", "regex") else "contains")

        self.tablet_combo = Gtk.ComboBoxText()
        self.tablet_combo.append("any", "Any (ignore tablet state)")
        self.tablet_combo.append("true", "Only when Kamvas is connected")
        self.tablet_combo.append("false", "Only when Kamvas is disconnected")
        tc = str(r.get("tablet_connected", "any")).strip().lower()
        self.tablet_combo.set_active_id(tc if tc in ("any", "true", "false") else "any")

        self.app_id_entry = Gtk.Entry(text=str(r.get("app_id", "")))
        self.app_id_entry.set_placeholder_text("e.g. org.kde.krita, firefox")
        self.app_id_entry.set_hexpand(True)

        self.class_entry = Gtk.Entry(text=str(r.get("win_class", r.get("class", ""))))
        self.class_entry.set_placeholder_text("e.g. Gimp, Steam (X11/XWayland)")

        self.title_entry = Gtk.Entry(text=str(r.get("title", "")))
        self.title_entry.set_placeholder_text("e.g. YouTube, Blender")

        self.ws_entry = Gtk.Entry(text=str(r.get("workspace", "")))
        self.ws_entry.set_placeholder_text("e.g. 2, art, coding")

        self.out_entry = Gtk.Entry(text=str(r.get("output", "")))
        self.out_entry.set_placeholder_text("e.g. HDMI-A-1, eDP-1, HAT Kamvas")

        self.kw_entry = Gtk.Entry(text=str(r.get("keyword", "")))
        self.kw_entry.set_placeholder_text("Matches app_id, class, or title")

        rows: list[tuple[str, Gtk.Widget]] = [
            ("Target Profile:", self.profile_combo),
            ("Match Mode:", self.match_mode_combo),
            ("Text Matching:", self.match_type_combo),
            ("Kamvas Tablet:", self.tablet_combo),
            ("App ID (Wayland):", self.app_id_entry),
            ("Class (X11):", self.class_entry),
            ("Window Title:", self.title_entry),
            ("Workspace:", self.ws_entry),
            ("Output / Monitor:", self.out_entry),
            ("Keyword (any):", self.kw_entry),
        ]
        for idx, (lbl, widget) in enumerate(rows):
            grid.attach(Gtk.Label(label=lbl, xalign=0.0), 0, idx, 1, 1)
            grid.attach(widget, 1, idx, 1, 1)
        grid.attach(self.enabled_chk, 1, len(rows), 1, 1)

        self.pick_status = Gtk.Label(
            label="Leave unused criteria blank. Tip: combine Workspace/Output + App ID or Tablet state.",
            xalign=0.0,
        )
        self.pick_status.get_style_context().add_class("dim-label")
        box.pack_start(self.pick_status, False, False, 0)

        self.connect("destroy", self._cleanup_proc)
        disable_scroll_value_change(self)
        self.show_all()

    def _cleanup_proc(self, *_args: Any) -> None:
        self._cancelled = True
        if self._sub_proc is not None and self._sub_proc.poll() is None:
            try:
                self._sub_proc.terminate()
            except OSError:
                pass

    def _apply_window_info(self, info: dict[str, str]) -> None:
        self.app_id_entry.set_text(info.get("app_id", ""))
        self.class_entry.set_text(info.get("win_class", ""))
        self.title_entry.set_text(info.get("title", ""))
        self.ws_entry.set_text(info.get("workspace", ""))
        self.out_entry.set_text(info.get("output", ""))

    def _on_open_changed(self, combo: Gtk.ComboBoxText) -> None:
        idx = combo.get_active() - 1
        if 0 <= idx < len(self._open_windows):
            self._apply_window_info(self._open_windows[idx])

    def _on_pick_clicked(self, *_args: Any) -> None:
        self._cleanup_proc()
        self._cancelled = False
        self.pick_btn.set_sensitive(False)
        self.pick_status.set_text("Click the target window now...")
        threading.Thread(target=self._wait_for_focus, daemon=True).start()

    def _wait_for_focus(self) -> None:
        my_pid = os.getpid()
        found: dict[str, str] | None = None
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
                    if container.get("pid") == my_pid or container.get("app_id") == "org.iacchus.kamvas_stroke_gui":
                        continue
                    found = _find_focused_sway_window_info()
                    if found is None:
                        win_props = container.get("window_properties") or {}
                        found = {
                            "app_id": str(container.get("app_id") or "").strip(),
                            "win_class": str(win_props.get("class") or "").strip(),
                            "title": str(container.get("name") or "").strip(),
                            "workspace": "",
                            "output": "",
                        }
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
            GLib.idle_add(self._on_pick_done, found)

    def _on_pick_done(self, found: dict[str, str] | None) -> bool:
        self.pick_btn.set_sensitive(True)
        if found:
            self._apply_window_info(found)
            self.pick_status.set_text("Captured window criteria — clear any fields you don't want to match.")
            self.present()
        else:
            self.pick_status.set_text("Could not capture window.")
        return False

    def get_rule(self) -> dict[str, Any] | None:
        self._cleanup_proc()
        prof = (self.profile_combo.get_active_id() or self.profile_combo.get_active_text() or "").strip()
        if not prof:
            return None
        rule: dict[str, Any] = {
            "profile": prof,
            "enabled": bool(self.enabled_chk.get_active()),
            "match_mode": self.match_mode_combo.get_active_id() or "all",
            "match_type": self.match_type_combo.get_active_id() or "contains",
            "app_id": self.app_id_entry.get_text().strip(),
            "win_class": self.class_entry.get_text().strip(),
            "title": self.title_entry.get_text().strip(),
            "workspace": self.ws_entry.get_text().strip(),
            "output": self.out_entry.get_text().strip(),
            "keyword": self.kw_entry.get_text().strip(),
            "tablet_connected": self.tablet_combo.get_active_id() or "any",
        }
        has_any = any(
            rule[k] for k in ("app_id", "win_class", "title", "workspace", "output", "keyword")
        ) or rule["tablet_connected"] != "any"
        if not has_any:
            return None
        return rule


_AppProfileRuleDialog = _AutoSwitchRuleDialog


def _gdk_keyval_to_evdev_name(keyval: int) -> str | None:
    name = Gdk.keyval_name(keyval) or ""
    if not name:
        return None
    mapping = {
        "Shift_L": "KEY_LEFTSHIFT",
        "Shift_R": "KEY_RIGHTSHIFT",
        "Control_L": "KEY_LEFTCTRL",
        "Control_R": "KEY_RIGHTCTRL",
        "Alt_L": "KEY_LEFTALT",
        "Alt_R": "KEY_RIGHTALT",
        "ISO_Level3_Shift": "KEY_RIGHTALT",
        "Super_L": "KEY_LEFTMETA",
        "Super_R": "KEY_RIGHTMETA",
        "Meta_L": "KEY_LEFTMETA",
        "Meta_R": "KEY_RIGHTMETA",
        "Return": "KEY_ENTER",
        "KP_Enter": "KEY_KPENTER",
        "BackSpace": "KEY_BACKSPACE",
        "Escape": "KEY_ESC",
        "space": "KEY_SPACE",
        "Tab": "KEY_TAB",
        "ISO_Left_Tab": "KEY_TAB",
        "Caps_Lock": "KEY_CAPSLOCK",
        "Delete": "KEY_DELETE",
        "Insert": "KEY_INSERT",
        "Home": "KEY_HOME",
        "End": "KEY_END",
        "Page_Up": "KEY_PAGEUP",
        "Page_Down": "KEY_PAGEDOWN",
        "Left": "KEY_LEFT",
        "Right": "KEY_RIGHT",
        "Up": "KEY_UP",
        "Down": "KEY_DOWN",
        "minus": "KEY_MINUS",
        "equal": "KEY_EQUAL",
        "grave": "KEY_GRAVE",
        "comma": "KEY_COMMA",
        "period": "KEY_DOT",
        "slash": "KEY_SLASH",
        "backslash": "KEY_BACKSLASH",
        "semicolon": "KEY_SEMICOLON",
        "apostrophe": "KEY_APOSTROPHE",
        "bracketleft": "KEY_LEFTBRACE",
        "bracketright": "KEY_RIGHTBRACE",
    }
    if name in mapping:
        return mapping[name]
    upper = name.upper()
    if len(upper) == 1 and upper.isalnum():
        return f"KEY_{upper}"
    if upper.startswith("F") and upper[1:].isdigit():
        return f"KEY_{upper}"
    if upper.startswith("XF86"):
        return upper
    return f"KEY_{upper}"


class KeyboardSequenceRuleDialog(Gtk.Dialog):
    def __init__(
        self,
        parent: Gtk.Window,
        title: str,
        profile_names: list[str],
        suggestions: list[str],
        *,
        sequence_text: str = "",
        action_text: str = "",
        profile_text: str = "",
        enabled: bool = True,
    ) -> None:
        super().__init__(title=title, transient_for=parent, flags=0)
        self.set_default_size(540, 260)
        self.add_button("Cancel", Gtk.ResponseType.CANCEL)
        self.add_button("Save", Gtk.ResponseType.OK)
        self._recording = False
        self._recorded: list[str] = []

        box = self.get_content_area()
        box.set_spacing(10)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(14)
        box.set_margin_end(14)

        grid = Gtk.Grid(column_spacing=10, row_spacing=8)
        box.pack_start(grid, True, True, 0)

        self.seq_entry = Gtk.Entry(text=sequence_text)
        self.seq_entry.set_hexpand(True)
        self.seq_entry.set_placeholder_text("e.g. KEY_LEFTSHIFT, KEY_LEFTSHIFT  or  SHIFT, SHIFT")

        self.rec_btn = Gtk.ToggleButton(label="Record Keys")
        self.rec_btn.connect("toggled", self._on_record_toggled)
        seq_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        seq_row.pack_start(self.seq_entry, True, True, 0)
        seq_row.pack_start(self.rec_btn, False, False, 0)

        self.profile_combo = Gtk.ComboBoxText()
        self.profile_combo.append("", "Global (all profiles)")
        for pname in profile_names:
            self.profile_combo.append(pname, pname)
        self.profile_combo.set_active_id(profile_text if profile_text in profile_names else "")

        self.action_combo = Gtk.ComboBoxText.new_with_entry()
        self.action_combo.set_hexpand(True)
        for sug in suggestions:
            self.action_combo.append_text(sug)
        self.action_combo.get_child().set_text(action_text)
        self.action_combo.get_child().set_placeholder_text("e.g. action:radial_menu:default  or  sh:kitty")

        self.enabled_chk = Gtk.CheckButton(label="Rule enabled")
        self.enabled_chk.set_active(enabled)

        grid.attach(Gtk.Label(label="Key sequence:", xalign=0.0), 0, 0, 1, 1)
        grid.attach(seq_row, 1, 0, 1, 1)
        grid.attach(Gtk.Label(label="Profile scope:", xalign=0.0), 0, 1, 1, 1)
        grid.attach(self.profile_combo, 1, 1, 1, 1)
        grid.attach(Gtk.Label(label="Action:", xalign=0.0), 0, 2, 1, 1)
        grid.attach(self.action_combo, 1, 2, 1, 1)
        grid.attach(self.enabled_chk, 1, 3, 1, 1)

        hint = Gtk.Label(xalign=0.0)
        hint.set_line_wrap(True)
        hint.set_markup(
            "<small>Separate taps with commas. Aliases <code>SHIFT</code>, <code>CTRL</code>, "
            "<code>ALT</code>, <code>SUPER</code> match either Left or Right.</small>"
        )
        box.pack_start(hint, False, False, 0)

        self.connect("key-press-event", self._on_dialog_key_press)
        disable_scroll_value_change(self)
        self.show_all()

    def _on_record_toggled(self, btn: Gtk.ToggleButton) -> None:
        self._recording = btn.get_active()
        if self._recording:
            self._recorded.clear()
            btn.set_label("Recording... (click to stop)")
            self.seq_entry.set_sensitive(False)
        else:
            btn.set_label("Record Keys")
            self.seq_entry.set_sensitive(True)

    def _on_dialog_key_press(self, _widget: Gtk.Widget, event: Gdk.EventKey) -> bool:
        if not self._recording:
            return False
        kname = _gdk_keyval_to_evdev_name(event.keyval)
        if kname:
            self._recorded.append(kname)
            self.seq_entry.set_text(", ".join(self._recorded))
        return True

    def get_rule(self) -> dict[str, Any] | None:
        raw_seq = [p.strip() for p in self.seq_entry.get_text().split(",") if p.strip()]
        raw_act = self.action_combo.get_child().get_text().strip()
        if not raw_seq or not raw_act:
            return None
        parsed_act: Any = raw_act
        if raw_act.startswith("[") and raw_act.endswith("]"):
            try:
                import json as _json
                arr = _json.loads(raw_act)
                if isinstance(arr, list):
                    parsed_act = [str(x) for x in arr]
            except Exception:
                pass
        return {
            "sequence": raw_seq,
            "action": parsed_act,
            "profile": self.profile_combo.get_active_id() or "",
            "enabled": bool(self.enabled_chk.get_active()),
        }


class ProfileEditorTab(Gtk.Box):
    """GTK3 tab for editing kamvas_daemon profiles, keys and wheel modes."""

    def __init__(
        self,
        daemon_config_path: Path,
        status_cb: Any,
        *,
        state_file_override: Path | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.set_margin_top(8)
        self.set_margin_bottom(8)
        self.set_margin_start(8)
        self.set_margin_end(8)

        self.daemon_config_path = daemon_config_path
        self.status_cb = status_cb
        self._state_file_override = state_file_override
        self.raw_data: dict[str, Any] = {}
        self.current_profile: str | None = None
        self.adv_path_label: Gtk.Label | None = None
        self._adv_container: Gtk.Box | None = None
        self.kbd_path_label: Gtk.Label | None = None
        self._kbd_container: Gtk.Box | None = None

        self._build_ui()
        self.reload_config()

    def _build_ui(self) -> None:
        self.set_margin_top(12)
        self.set_margin_bottom(12)
        self.set_margin_start(12)
        self.set_margin_end(12)

        top_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        top_bar.get_style_context().add_class("kamvas-card")
        self.path_label = Gtk.Label(xalign=0.0)
        self.path_label.set_ellipsize(3)
        top_bar.pack_start(self.path_label, True, True, 0)

        btn_reload = Gtk.Button(label="Reload")
        btn_reload.connect("clicked", lambda *_: self.reload_config())
        btn_save = Gtk.Button(label="Save & Restart Daemon")
        btn_save.get_style_context().add_class("suggested-action")
        btn_save.connect("clicked", self._on_save_clicked)
        top_bar.pack_end(btn_save, False, False, 0)
        top_bar.pack_end(btn_reload, False, False, 0)
        self.pack_start(top_bar, False, False, 0)

        self.warn_label = Gtk.Label(xalign=0.0)
        self.warn_label.get_style_context().add_class("kamvas-warn-banner")
        self.warn_label.set_no_show_all(True)
        self.pack_start(self.warn_label, False, False, 0)

        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        paned.set_position(210)
        paned.set_vexpand(True)
        self.pack_start(paned, True, True, 0)

        adv_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        adv_container.set_margin_top(4)
        adv_container.set_margin_bottom(8)
        adv_container.set_margin_start(4)
        adv_container.set_margin_end(8)
        self._adv_container = adv_container

        # Left: Profiles list
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        left.set_margin_end(8)
        left_title = Gtk.Label(label="DAEMON PROFILES", xalign=0.0)
        left_title.get_style_context().add_class("kamvas-section-title")
        left.pack_start(left_title, False, False, 0)

        self.prof_listbox = Gtk.ListBox()
        self.prof_listbox.get_style_context().add_class("kamvas-sidebar-list")
        self.prof_listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.prof_listbox.connect("row-selected", self._on_profile_selected)
        sc_left = Gtk.ScrolledWindow()
        sc_left.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sc_left.add(self.prof_listbox)
        left.pack_start(sc_left, True, True, 0)

        p_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_new_p = Gtk.Button(label="+ Profile")
        btn_new_p.get_style_context().add_class("suggested-action")
        btn_new_p.connect("clicked", self._on_add_profile)
        btn_del_p = Gtk.Button(label="- Delete")
        btn_del_p.get_style_context().add_class("destructive-action")
        btn_del_p.connect("clicked", self._on_delete_profile)
        p_btns.pack_start(btn_new_p, True, True, 0)
        p_btns.pack_start(btn_del_p, True, True, 0)
        left.pack_start(p_btns, False, False, 0)
        paned.pack1(left, False, False)

        # Right: Metadata + Keys + Wheels
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        right.set_margin_start(8)
        paned.pack2(right, True, False)

        meta_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        meta_box.get_style_context().add_class("kamvas-card")
        meta_box.pack_start(Gtk.Label(label="Icon:"), False, False, 0)
        self.icon_entry = Gtk.Entry(width_chars=6)
        self.icon_entry.connect("changed", self._on_meta_changed)
        meta_box.pack_start(self.icon_entry, False, False, 0)

        meta_box.pack_start(Gtk.Label(label="Class:"), False, False, 0)
        self.class_entry = Gtk.Entry(width_chars=14)
        self.class_entry.connect("changed", self._on_meta_changed)
        meta_box.pack_start(self.class_entry, False, False, 0)

        self.default_chk = Gtk.CheckButton(label="Default profile")
        self.default_chk.connect("toggled", self._on_default_toggled)
        meta_box.pack_start(self.default_chk, False, False, 0)
        right.pack_start(meta_box, False, False, 0)

        # Keys table
        k_title = Gtk.Label(label="BUTTONS & KEYS", xalign=0.0); k_title.get_style_context().add_class("kamvas-section-title"); right.pack_start(k_title, False, False, 0)
        self.keys_store = Gtk.ListStore(str, str)
        self.keys_tree = Gtk.TreeView(model=self.keys_store)
        self.keys_tree.connect("row-activated", lambda *_: self._on_edit_key())
        for idx, title in enumerate(("Button / Key", "Action")):
            col = Gtk.TreeViewColumn(title, Gtk.CellRendererText(), text=idx)
            col.set_resizable(True)
            if idx == 1:
                col.set_expand(True)
            self.keys_tree.append_column(col)
        sc_keys = Gtk.ScrolledWindow()
        sc_keys.set_min_content_height(130)
        sc_keys.add(self.keys_tree)
        right.pack_start(sc_keys, True, True, 0)

        k_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for label, cb in (
            ("Add Key", self._on_add_key),
            ("Edit Key", self._on_edit_key),
            ("Remove Key", self._on_del_key),
        ):
            b = Gtk.Button(label=label)
            b.connect("clicked", cb)
            k_btns.pack_start(b, False, False, 0)
        right.pack_start(k_btns, False, False, 0)

        # Wheels table
        w_title = Gtk.Label(label="WHEEL MODES", xalign=0.0); w_title.get_style_context().add_class("kamvas-section-title"); right.pack_start(w_title, False, False, 0)
        self.wheels_store = Gtk.ListStore(str, int, str, str, str, str, str)
        self.wheels_tree = Gtk.TreeView(model=self.wheels_store)
        self.wheels_tree.connect("row-activated", lambda *_: self._on_edit_wheel())
        for idx, title in ((0, "Wheel"), (2, "Name"), (3, "Icon"), (4, "Class"), (5, "CW"), (6, "CCW")):
            col = Gtk.TreeViewColumn(title, Gtk.CellRendererText(), text=idx)
            col.set_resizable(True)
            if idx in (5, 6):
                col.set_expand(True)
            self.wheels_tree.append_column(col)
        sc_wheels = Gtk.ScrolledWindow()
        sc_wheels.set_min_content_height(140)
        sc_wheels.add(self.wheels_tree)
        right.pack_start(sc_wheels, True, True, 0)

        w_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for label, cb in (
            ("Add Wheel Mode", self._on_add_wheel),
            ("Edit Wheel Mode", self._on_edit_wheel),
            ("Remove Wheel Mode", self._on_del_wheel),
        ):
            b = Gtk.Button(label=label)
            b.connect("clicked", cb)
            w_btns.pack_start(b, False, False, 0)
        right.pack_start(w_btns, False, False, 0)

        # 0) Auto-Switch Profile Rules (Multi-Criteria)
        ap_expander = Gtk.Expander(label="Auto-Switch Profile Rules (Window, Workspace, Monitor, Tablet)")
        ap_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        ap_card.get_style_context().add_class("kamvas-card")
        ap_expander.add(ap_card)

        ap_opts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        ap_row1 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        self.ap_enabled_chk = Gtk.CheckButton(label="Enable automatic profile switching")
        self.ap_enabled_chk.connect("toggled", self._on_ap_toggled)
        self.ap_require_tablet_chk = Gtk.CheckButton(label="Only auto-switch when Kamvas tablet is connected")
        self.ap_require_tablet_chk.connect("toggled", self._on_ap_toggled)
        self.ap_fallback_chk = Gtk.CheckButton(label="Fallback to default profile when no rule matches")
        self.ap_fallback_chk.connect("toggled", self._on_ap_toggled)
        ap_row1.pack_start(self.ap_enabled_chk, False, False, 0)
        ap_row1.pack_start(self.ap_require_tablet_chk, False, False, 0)
        ap_opts.pack_start(ap_row1, False, False, 0)
        ap_opts.pack_start(self.ap_fallback_chk, False, False, 0)
        ap_card.pack_start(ap_opts, False, False, 0)

        # Columns: kind ("rule" | "legacy"), index_or_key, Criteria, Mode, Tablet, Target Profile, Enabled
        self.app_rules_store = Gtk.ListStore(str, str, str, str, str, str, str)
        self.app_rules_tree = Gtk.TreeView(model=self.app_rules_store)
        self.app_rules_tree.connect("row-activated", lambda *_: self._on_edit_app_rule())
        for col_idx, title in ((2, "Criteria"), (3, "Match"), (4, "Tablet"), (5, "Target Profile"), (6, "Enabled")):
            col = Gtk.TreeViewColumn(title, Gtk.CellRendererText(), text=col_idx)
            col.set_resizable(True)
            if col_idx == 2:
                col.set_expand(True)
            self.app_rules_tree.append_column(col)
        sc_ap = Gtk.ScrolledWindow()
        sc_ap.set_min_content_height(100)
        sc_ap.add(self.app_rules_tree)
        ap_card.pack_start(sc_ap, True, True, 0)

        ap_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for label, cb in (
            ("Add Rule", self._on_add_app_rule),
            ("Edit Rule", self._on_edit_app_rule),
            ("Remove Rule", self._on_del_app_rule),
        ):
            b = Gtk.Button(label=label)
            b.connect("clicked", cb)
            ap_btns.pack_start(b, False, False, 0)
        ap_card.pack_start(ap_btns, False, False, 0)
        adv_container.pack_start(ap_expander, False, False, 0)

        # 1) Tablet Grab (Click Suppression & Pointer Scope)
        exp_expander = Gtk.Expander(label="Tablet Grab (Click Suppression & Pointer Scope)")
        exp_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        exp_card.get_style_context().add_class("kamvas-card")
        exp_expander.add(exp_card)

        exp_grid = Gtk.Grid(column_spacing=12, row_spacing=6)
        exp_card.pack_start(exp_grid, False, False, 0)

        self.exp_enabled_chk = Gtk.CheckButton(label="Enable exclusive tablet grab + UInput passthrough")
        self.exp_enabled_chk.connect("toggled", self._on_exp_changed)

        self.exp_scope_combo = Gtk.ComboBoxText()
        self.exp_scope_combo.append("", "Default (Sway config)")
        self.exp_scope_combo.append("tablet", "Tablet only")
        self.exp_scope_combo.append("both", "Both monitors (*)")
        self.exp_scope_combo.connect("changed", self._on_exp_changed)

        self.exp_output_entry = Gtk.Entry(placeholder_text="HAT Kamvas 13 0xF000000E")
        self.exp_output_entry.connect("changed", self._on_exp_changed)

        self.exp_gesture_btns_entry = Gtk.Entry(placeholder_text="BTN_STYLUS, BTN_STYLUS2")
        self.exp_gesture_btns_entry.connect("changed", self._on_exp_changed)

        self.exp_freeze_chk = Gtk.CheckButton(label="Freeze cursor while holding gesture button")
        self.exp_freeze_chk.connect("toggled", self._on_exp_changed)

        self.exp_suppress_touch_chk = Gtk.CheckButton(label="Suppress BTN_TOUCH / BTN_LEFT")
        self.exp_suppress_touch_chk.connect("toggled", self._on_exp_changed)

        self.exp_suppress_btn_chk = Gtk.CheckButton(label="Suppress gesture button")
        self.exp_suppress_btn_chk.connect("toggled", self._on_exp_changed)

        self.exp_debug_chk = Gtk.CheckButton(label="Verbose debug log")
        self.exp_debug_chk.connect("toggled", self._on_exp_changed)

        exp_grid.attach(self.exp_enabled_chk, 0, 0, 2, 1)
        exp_grid.attach(self.exp_freeze_chk, 2, 0, 2, 1)
        exp_grid.attach(Gtk.Label(label="Pointer scope:", xalign=0.0), 0, 1, 1, 1)
        exp_grid.attach(self.exp_scope_combo, 1, 1, 1, 1)
        exp_grid.attach(Gtk.Label(label="Tablet output:", xalign=0.0), 2, 1, 1, 1)
        exp_grid.attach(self.exp_output_entry, 3, 1, 1, 1)
        exp_grid.attach(Gtk.Label(label="Gesture buttons:", xalign=0.0), 0, 2, 1, 1)
        exp_grid.attach(self.exp_gesture_btns_entry, 1, 2, 3, 1)
        exp_grid.attach(self.exp_suppress_touch_chk, 0, 3, 2, 1)
        exp_grid.attach(self.exp_suppress_btn_chk, 2, 3, 1, 1)
        exp_grid.attach(self.exp_debug_chk, 3, 3, 1, 1)
        adv_container.pack_start(exp_expander, False, False, 0)

        # 2) Mouse Grab (Easystroke Left-Click & Hold Delay)
        mg_expander = Gtk.Expander(label="Mouse Grab (Easystroke Button, Hold Delay & Drag)")
        mg_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        mg_card.get_style_context().add_class("kamvas-card")
        mg_expander.add(mg_card)

        mg_grid = Gtk.Grid(column_spacing=12, row_spacing=6)
        mg_card.pack_start(mg_grid, False, False, 0)

        self.mg_enabled_chk = Gtk.CheckButton(label="Enable mouse grab + Easystroke gesture mode")
        self.mg_enabled_chk.connect("toggled", self._on_mg_changed)

        self.mg_freeze_chk = Gtk.CheckButton(label="Freeze cursor during mouse gesture")
        self.mg_freeze_chk.connect("toggled", self._on_mg_changed)

        self.mg_btns_entry = Gtk.Entry(placeholder_text="BTN_LEFT, BTN_RIGHT")
        self.mg_btns_entry.connect("changed", self._on_mg_changed)

        self.mg_delay_spin = Gtk.SpinButton.new_with_range(0, 2000, 10)
        self.mg_delay_spin.connect("value-changed", self._on_mg_changed)

        self.mg_thresh_spin = Gtk.SpinButton.new_with_range(1.0, 100.0, 1.0)
        self.mg_thresh_spin.set_digits(1)
        self.mg_thresh_spin.connect("value-changed", self._on_mg_changed)

        self.mg_cancel_timeout_chk = Gtk.CheckButton(label="Cancel hold timeout when gesture movement starts")
        self.mg_cancel_timeout_chk.connect("toggled", self._on_mg_changed)

        self.mg_debug_chk = Gtk.CheckButton(label="Verbose debug log")
        self.mg_debug_chk.connect("toggled", self._on_mg_changed)

        mg_grid.attach(self.mg_enabled_chk, 0, 0, 2, 1)
        mg_grid.attach(self.mg_freeze_chk, 2, 0, 2, 1)
        mg_grid.attach(Gtk.Label(label="Gesture buttons:", xalign=0.0), 0, 1, 1, 1)
        mg_grid.attach(self.mg_btns_entry, 1, 1, 1, 1)
        mg_grid.attach(Gtk.Label(label="Hold delay (ms):", xalign=0.0), 2, 1, 1, 1)
        mg_grid.attach(self.mg_delay_spin, 3, 1, 1, 1)
        mg_grid.attach(Gtk.Label(label="Move threshold (px):", xalign=0.0), 0, 2, 1, 1)
        mg_grid.attach(self.mg_thresh_spin, 1, 2, 1, 1)
        mg_grid.attach(self.mg_debug_chk, 2, 2, 2, 1)
        mg_grid.attach(self.mg_cancel_timeout_chk, 0, 3, 4, 1)
        adv_container.pack_start(mg_expander, False, False, 0)

        # 2b) Touchpad Grab (Tap & Hold Delay -> Gesture vs Drag)
        tpg_expander = Gtk.Expander(label="Touchpad Grab (Tap & Hold Delay: 1f=Left, 2f=Right)")
        tpg_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        tpg_card.get_style_context().add_class("kamvas-card")
        tpg_expander.add(tpg_card)

        tpg_grid = Gtk.Grid(column_spacing=12, row_spacing=6)
        tpg_card.pack_start(tpg_grid, False, False, 0)

        self.tpg_enabled_chk = Gtk.CheckButton(label="Enable touchpad tap-and-hold gestures")
        self.tpg_enabled_chk.connect("toggled", self._on_tpg_changed)

        self.tpg_freeze_chk = Gtk.CheckButton(label="Freeze cursor during touchpad gesture")
        self.tpg_freeze_chk.connect("toggled", self._on_tpg_changed)

        self.tpg_delay_spin = Gtk.SpinButton.new_with_range(40, 2000, 10)
        self.tpg_delay_spin.connect("value-changed", self._on_tpg_changed)

        self.tpg_thresh_spin = Gtk.SpinButton.new_with_range(2.0, 100.0, 1.0)
        self.tpg_thresh_spin.set_digits(1)
        self.tpg_thresh_spin.connect("value-changed", self._on_tpg_changed)

        self.tpg_tap_max_spin = Gtk.SpinButton.new_with_range(60, 600, 10)
        self.tpg_tap_max_spin.connect("value-changed", self._on_tpg_changed)

        self.tpg_dbl_win_spin = Gtk.SpinButton.new_with_range(100, 1000, 10)
        self.tpg_dbl_win_spin.connect("value-changed", self._on_tpg_changed)

        self.tpg_scale_spin = Gtk.SpinButton.new_with_range(0.02, 2.0, 0.05)
        self.tpg_scale_spin.set_digits(2)
        self.tpg_scale_spin.connect("value-changed", self._on_tpg_changed)

        self.tpg_cancel_timeout_chk = Gtk.CheckButton(label="Cancel hold timeout when gesture movement starts")
        self.tpg_cancel_timeout_chk.connect("toggled", self._on_tpg_changed)

        self.tpg_debug_chk = Gtk.CheckButton(label="Verbose debug log")
        self.tpg_debug_chk.connect("toggled", self._on_tpg_changed)

        tpg_grid.attach(self.tpg_enabled_chk, 0, 0, 2, 1)
        tpg_grid.attach(self.tpg_freeze_chk, 2, 0, 2, 1)
        tpg_grid.attach(Gtk.Label(label="Hold delay (ms):", xalign=0.0), 0, 1, 1, 1)
        tpg_grid.attach(self.tpg_delay_spin, 1, 1, 1, 1)
        tpg_grid.attach(Gtk.Label(label="Move threshold (px):", xalign=0.0), 2, 1, 1, 1)
        tpg_grid.attach(self.tpg_thresh_spin, 3, 1, 1, 1)
        tpg_grid.attach(Gtk.Label(label="Tap max (ms):", xalign=0.0), 0, 2, 1, 1)
        tpg_grid.attach(self.tpg_tap_max_spin, 1, 2, 1, 1)
        tpg_grid.attach(Gtk.Label(label="Double-tap window (ms):", xalign=0.0), 2, 2, 1, 1)
        tpg_grid.attach(self.tpg_dbl_win_spin, 3, 2, 1, 1)
        tpg_grid.attach(Gtk.Label(label="Pixel scale:", xalign=0.0), 0, 3, 1, 1)
        tpg_grid.attach(self.tpg_scale_spin, 1, 3, 1, 1)
        tpg_grid.attach(self.tpg_debug_chk, 2, 3, 2, 1)
        tpg_grid.attach(self.tpg_cancel_timeout_chk, 0, 4, 4, 1)
        adv_container.pack_start(tpg_expander, False, False, 0)

        # Dedicated Keyboard Tab Container
        kbd_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self._kbd_container = kbd_container

        # KBD 1) Keyboard Key Actions (for selected profile)
        ka_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        ka_card.get_style_context().add_class("kamvas-card")
        self.kbd_ka_hdr = Gtk.Label(label="KEYBOARD KEY ACTIONS", xalign=0.0)
        self.kbd_ka_hdr.get_style_context().add_class("kamvas-section-title")
        ka_card.pack_start(self.kbd_ka_hdr, False, False, 0)

        self.kbd_keys_store = Gtk.ListStore(str, str)
        self.kbd_keys_tree = Gtk.TreeView(model=self.kbd_keys_store)
        self.kbd_keys_tree.connect("row-activated", lambda *_: self._on_edit_kbd_key())
        for idx, title in enumerate(("Key / Trigger", "Action / Shortcut")):
            col = Gtk.TreeViewColumn(title, Gtk.CellRendererText(), text=idx)
            col.set_resizable(True)
            if idx == 1:
                col.set_expand(True)
            self.kbd_keys_tree.append_column(col)
        sc_ka = Gtk.ScrolledWindow()
        sc_ka.set_min_content_height(130)
        sc_ka.add(self.kbd_keys_tree)
        ka_card.pack_start(sc_ka, True, True, 0)

        ka_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for label, cb in (
            ("Add Key Action", self._on_add_kbd_key),
            ("Edit Key Action", self._on_edit_kbd_key),
            ("Remove Key Action", self._on_del_kbd_key),
        ):
            b = Gtk.Button(label=label)
            b.connect("clicked", cb)
            ka_btns.pack_start(b, False, False, 0)
        ka_card.pack_start(ka_btns, False, False, 0)
        kbd_container.pack_start(ka_card, False, False, 0)

        # KBD 2) Keyboard Multi-Tap Sequences
        ks_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        ks_card.get_style_context().add_class("kamvas-card")
        ks_hdr = Gtk.Label(label="KEYBOARD MULTI-TAP SEQUENCES", xalign=0.0)
        ks_hdr.get_style_context().add_class("kamvas-section-title")
        ks_card.pack_start(ks_hdr, False, False, 0)

        ks_grid = Gtk.Grid(column_spacing=12, row_spacing=6)
        ks_card.pack_start(ks_grid, False, False, 0)

        self.ks_enabled_chk = Gtk.CheckButton(label="Enable keyboard multi-tap sequences (read-only evdev)")
        self.ks_enabled_chk.connect("toggled", self._on_ks_changed)
        self.ks_debug_chk = Gtk.CheckButton(label="Verbose debug log")
        self.ks_debug_chk.connect("toggled", self._on_ks_changed)
        self.ks_tap_max_spin = Gtk.SpinButton.new_with_range(60, 1000, 10)
        self.ks_tap_max_spin.connect("value-changed", self._on_ks_changed)
        self.ks_timeout_spin = Gtk.SpinButton.new_with_range(100, 1500, 10)
        self.ks_timeout_spin.connect("value-changed", self._on_ks_changed)
        self.ks_kw_entry = Gtk.Entry(placeholder_text="(blank = auto-detect keyboards / keyd)")
        self.ks_kw_entry.set_hexpand(True)
        self.ks_kw_entry.connect("changed", self._on_ks_changed)

        ks_grid.attach(self.ks_enabled_chk, 0, 0, 2, 1)
        ks_grid.attach(self.ks_debug_chk, 2, 0, 2, 1)
        ks_grid.attach(Gtk.Label(label="Tap max (ms):", xalign=0.0), 0, 1, 1, 1)
        ks_grid.attach(self.ks_tap_max_spin, 1, 1, 1, 1)
        ks_grid.attach(Gtk.Label(label="Sequence timeout (ms):", xalign=0.0), 2, 1, 1, 1)
        ks_grid.attach(self.ks_timeout_spin, 3, 1, 1, 1)
        ks_grid.attach(Gtk.Label(label="Device keywords:", xalign=0.0), 0, 2, 1, 1)
        ks_grid.attach(self.ks_kw_entry, 1, 2, 3, 1)

        self.ks_rules_store = Gtk.ListStore(str, str, str, str)
        self.ks_rules_tree = Gtk.TreeView(model=self.ks_rules_store)
        self.ks_rules_tree.connect("row-activated", lambda *_: self._on_edit_ks_rule())
        for idx, title in enumerate(("Sequence", "Profile", "Action", "Enabled")):
            col = Gtk.TreeViewColumn(title, Gtk.CellRendererText(), text=idx)
            col.set_resizable(True)
            if idx in (0, 2):
                col.set_expand(True)
            self.ks_rules_tree.append_column(col)
        sc_ks = Gtk.ScrolledWindow()
        sc_ks.set_min_content_height(130)
        sc_ks.add(self.ks_rules_tree)
        ks_card.pack_start(sc_ks, True, True, 0)

        ks_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for label, cb in (
            ("Add Sequence", self._on_add_ks_rule),
            ("Edit Sequence", self._on_edit_ks_rule),
            ("Remove Sequence", self._on_del_ks_rule),
        ):
            b = Gtk.Button(label=label)
            b.connect("clicked", cb)
            ks_btns.pack_start(b, False, False, 0)
        ks_card.pack_start(ks_btns, False, False, 0)
        kbd_container.pack_start(ks_card, False, False, 0)

        # KBD 3) Keyboard Knob (wheel3) Modes
        kw_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        kw_card.get_style_context().add_class("kamvas-card")
        self.kbd_knob_hdr = Gtk.Label(label="KEYBOARD KNOB MODES (WHEEL3)", xalign=0.0)
        self.kbd_knob_hdr.get_style_context().add_class("kamvas-section-title")
        kw_card.pack_start(self.kbd_knob_hdr, False, False, 0)

        self.kbd_knob_store = Gtk.ListStore(int, str, str, str, str, str)
        self.kbd_knob_tree = Gtk.TreeView(model=self.kbd_knob_store)
        self.kbd_knob_tree.connect("row-activated", lambda *_: self._on_edit_kbd_knob())
        for idx, title in ((1, "Name"), (2, "Icon"), (3, "Class"), (4, "CW"), (5, "CCW")):
            col = Gtk.TreeViewColumn(title, Gtk.CellRendererText(), text=idx)
            col.set_resizable(True)
            if idx in (4, 5):
                col.set_expand(True)
            self.kbd_knob_tree.append_column(col)
        sc_kw = Gtk.ScrolledWindow()
        sc_kw.set_min_content_height(110)
        sc_kw.add(self.kbd_knob_tree)
        kw_card.pack_start(sc_kw, True, True, 0)

        kw_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for label, cb in (
            ("Add Knob Mode", self._on_add_kbd_knob),
            ("Edit Knob Mode", self._on_edit_kbd_knob),
            ("Remove Knob Mode", self._on_del_kbd_knob),
        ):
            b = Gtk.Button(label=label)
            b.connect("clicked", cb)
            kw_btns.pack_start(b, False, False, 0)
        kw_card.pack_start(kw_btns, False, False, 0)
        kbd_container.pack_start(kw_card, False, False, 0)

        # 3) Advanced Daemon Settings
        adv_expander = Gtk.Expander(label="Advanced Daemon Settings (Paths, Devices, Pen Buttons, Thresholds, Directional)")
        adv_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        adv_box.get_style_context().add_class("kamvas-card")
        adv_expander.add(adv_box)

        d_hdr = Gtk.Label(label="DAEMON & DEBUG", xalign=0.0)
        d_hdr.get_style_context().add_class("kamvas-section-title")
        adv_box.pack_start(d_hdr, False, False, 0)

        d_grid = Gtk.Grid(column_spacing=12, row_spacing=6)
        adv_box.pack_start(d_grid, False, False, 0)

        self.adv_state_file = Gtk.Entry()
        self.adv_state_file.set_hexpand(True)
        self.adv_state_file.connect("changed", self._on_adv_changed)

        self.adv_uinput_name = Gtk.Entry()
        self.adv_uinput_name.connect("changed", self._on_adv_changed)

        self.adv_name_keywords = Gtk.Entry()
        self.adv_name_keywords.set_hexpand(True)
        self.adv_name_keywords.connect("changed", self._on_adv_changed)

        self.adv_rescan = Gtk.SpinButton.new_with_range(0.5, 30.0, 0.5)
        self.adv_rescan.set_digits(1)
        self.adv_rescan.connect("value-changed", self._on_adv_changed)

        self.adv_notify = Gtk.CheckButton(label="Notify enabled")
        self.adv_notify.connect("toggled", self._on_adv_changed)

        self.adv_log_sync = Gtk.CheckButton(label="Log sync events (debug)")
        self.adv_log_sync.connect("toggled", self._on_adv_changed)

        d_grid.attach(Gtk.Label(label="State JSON:", xalign=0.0), 0, 0, 1, 1)
        d_grid.attach(self.adv_state_file, 1, 0, 3, 1)
        d_grid.attach(Gtk.Label(label="Name keywords:", xalign=0.0), 0, 1, 1, 1)
        d_grid.attach(self.adv_name_keywords, 1, 1, 3, 1)
        d_grid.attach(Gtk.Label(label="UInput keyboard:", xalign=0.0), 0, 2, 1, 1)
        d_grid.attach(self.adv_uinput_name, 1, 2, 1, 1)
        d_grid.attach(Gtk.Label(label="Rescan (s):", xalign=0.0), 2, 2, 1, 1)
        d_grid.attach(self.adv_rescan, 3, 2, 1, 1)
        d_grid.attach(self.adv_notify, 0, 3, 2, 1)
        d_grid.attach(self.adv_log_sync, 2, 3, 2, 1)

        pt_hdr = Gtk.Label(label="PEN BUTTONS & THRESHOLDS", xalign=0.0)
        pt_hdr.get_style_context().add_class("kamvas-section-title")
        adv_box.pack_start(pt_hdr, False, False, 0)

        pt_grid = Gtk.Grid(column_spacing=12, row_spacing=6)
        adv_box.pack_start(pt_grid, False, False, 0)

        self.adv_btn_near = Gtk.Entry()
        self.adv_btn_near.connect("changed", self._on_adv_changed)
        self.adv_btn_mid = Gtk.Entry()
        self.adv_btn_mid.connect("changed", self._on_adv_changed)
        self.adv_btn_top = Gtk.Entry()
        self.adv_btn_top.connect("changed", self._on_adv_changed)

        self.adv_tip_dist = Gtk.SpinButton.new_with_range(1.0, 500.0, 1.0)
        self.adv_tip_dist.set_digits(1)
        self.adv_tip_dist.connect("value-changed", self._on_adv_changed)

        self.adv_press_ratio = Gtk.SpinButton.new_with_range(0.1, 1.0, 0.02)
        self.adv_press_ratio.set_digits(2)
        self.adv_press_ratio.connect("value-changed", self._on_adv_changed)

        self.adv_press_cd = Gtk.SpinButton.new_with_range(0.05, 5.0, 0.05)
        self.adv_press_cd.set_digits(2)
        self.adv_press_cd.connect("value-changed", self._on_adv_changed)

        self.adv_tilt_mag = Gtk.SpinButton.new_with_range(1.0, 90.0, 1.0)
        self.adv_tilt_mag.set_digits(1)
        self.adv_tilt_mag.connect("value-changed", self._on_adv_changed)

        self.adv_tilt_cd = Gtk.SpinButton.new_with_range(0.05, 5.0, 0.05)
        self.adv_tilt_cd.set_digits(2)
        self.adv_tilt_cd.connect("value-changed", self._on_adv_changed)

        pt_grid.attach(Gtk.Label(label="Near tip:", xalign=0.0), 0, 0, 1, 1)
        pt_grid.attach(self.adv_btn_near, 1, 0, 1, 1)
        pt_grid.attach(Gtk.Label(label="Middle:", xalign=0.0), 2, 0, 1, 1)
        pt_grid.attach(self.adv_btn_mid, 3, 0, 1, 1)
        pt_grid.attach(Gtk.Label(label="Top:", xalign=0.0), 4, 0, 1, 1)
        pt_grid.attach(self.adv_btn_top, 5, 0, 1, 1)

        pt_grid.attach(Gtk.Label(label="Tip tap max dist:", xalign=0.0), 0, 1, 1, 1)
        pt_grid.attach(self.adv_tip_dist, 1, 1, 1, 1)
        pt_grid.attach(Gtk.Label(label="Pressure ratio:", xalign=0.0), 2, 1, 1, 1)
        pt_grid.attach(self.adv_press_ratio, 3, 1, 1, 1)
        pt_grid.attach(Gtk.Label(label="Pressure cd (s):", xalign=0.0), 4, 1, 1, 1)
        pt_grid.attach(self.adv_press_cd, 5, 1, 1, 1)

        pt_grid.attach(Gtk.Label(label="Tilt magnitude:", xalign=0.0), 0, 2, 1, 1)
        pt_grid.attach(self.adv_tilt_mag, 1, 2, 1, 1)
        pt_grid.attach(Gtk.Label(label="Tilt cd (s):", xalign=0.0), 2, 2, 1, 1)
        pt_grid.attach(self.adv_tilt_cd, 3, 2, 1, 1)

        gd_hdr = Gtk.Label(label="GRAB DEVICE FILTERS", xalign=0.0)
        gd_hdr.get_style_context().add_class("kamvas-section-title")
        adv_box.pack_start(gd_hdr, False, False, 0)

        gd_grid = Gtk.Grid(column_spacing=12, row_spacing=6)
        adv_box.pack_start(gd_grid, False, False, 0)

        self.adv_tg_kw = Gtk.Entry()
        self.adv_tg_kw.set_hexpand(True)
        self.adv_tg_kw.connect("changed", self._on_adv_changed)
        self.adv_tg_uinput = Gtk.Entry()
        self.adv_tg_uinput.connect("changed", self._on_adv_changed)

        self.adv_mg_kw = Gtk.Entry()
        self.adv_mg_kw.set_hexpand(True)
        self.adv_mg_kw.set_placeholder_text("(blank = auto-detect mice)")
        self.adv_mg_kw.connect("changed", self._on_adv_changed)
        self.adv_mg_excl = Gtk.Entry()
        self.adv_mg_excl.set_hexpand(True)
        self.adv_mg_excl.connect("changed", self._on_adv_changed)
        self.adv_mg_uinput = Gtk.Entry()
        self.adv_mg_uinput.connect("changed", self._on_adv_changed)

        gd_grid.attach(Gtk.Label(label="Tablet grab keywords:", xalign=0.0), 0, 0, 1, 1)
        gd_grid.attach(self.adv_tg_kw, 1, 0, 1, 1)
        gd_grid.attach(Gtk.Label(label="Tablet UInput:", xalign=0.0), 2, 0, 1, 1)
        gd_grid.attach(self.adv_tg_uinput, 3, 0, 1, 1)
        gd_grid.attach(Gtk.Label(label="Mouse grab keywords:", xalign=0.0), 0, 1, 1, 1)
        gd_grid.attach(self.adv_mg_kw, 1, 1, 1, 1)
        gd_grid.attach(Gtk.Label(label="Mouse UInput:", xalign=0.0), 2, 1, 1, 1)
        gd_grid.attach(self.adv_mg_uinput, 3, 1, 1, 1)
        gd_grid.attach(Gtk.Label(label="Mouse exclude keywords:", xalign=0.0), 0, 2, 1, 1)
        gd_grid.attach(self.adv_mg_excl, 1, 2, 3, 1)

        dg_hdr = Gtk.Label(label="DIRECTIONAL GESTURES", xalign=0.0)
        dg_hdr.get_style_context().add_class("kamvas-section-title")
        adv_box.pack_start(dg_hdr, False, False, 0)

        dg_grid = Gtk.Grid(column_spacing=12, row_spacing=6)
        adv_box.pack_start(dg_grid, False, False, 0)

        self.adv_dg_enabled = Gtk.CheckButton(label="Enabled")
        self.adv_dg_enabled.connect("toggled", self._on_adv_changed)
        self.adv_dg_touch = Gtk.CheckButton(label="Require touch")
        self.adv_dg_touch.connect("toggled", self._on_adv_changed)
        self.adv_dg_profile = Gtk.Entry()
        self.adv_dg_profile.connect("changed", self._on_adv_changed)
        self.adv_dg_held = Gtk.Entry()
        self.adv_dg_held.connect("changed", self._on_adv_changed)
        self.adv_dg_min_delta = Gtk.SpinButton.new_with_range(10.0, 2000.0, 10.0)
        self.adv_dg_min_delta.set_digits(1)
        self.adv_dg_min_delta.connect("value-changed", self._on_adv_changed)
        self.adv_dg_orth = Gtk.SpinButton.new_with_range(5.0, 1000.0, 5.0)
        self.adv_dg_orth.set_digits(1)
        self.adv_dg_orth.connect("value-changed", self._on_adv_changed)
        self.adv_dg_cd = Gtk.SpinButton.new_with_range(0.05, 5.0, 0.05)
        self.adv_dg_cd.set_digits(2)
        self.adv_dg_cd.connect("value-changed", self._on_adv_changed)

        self.adv_dg_up = Gtk.Entry()
        self.adv_dg_up.connect("changed", self._on_adv_changed)
        self.adv_dg_down = Gtk.Entry()
        self.adv_dg_down.connect("changed", self._on_adv_changed)
        self.adv_dg_left = Gtk.Entry()
        self.adv_dg_left.connect("changed", self._on_adv_changed)
        self.adv_dg_right = Gtk.Entry()
        self.adv_dg_right.connect("changed", self._on_adv_changed)

        dg_grid.attach(self.adv_dg_enabled, 0, 0, 1, 1)
        dg_grid.attach(self.adv_dg_touch, 1, 0, 1, 1)
        dg_grid.attach(Gtk.Label(label="Profile:", xalign=0.0), 2, 0, 1, 1)
        dg_grid.attach(self.adv_dg_profile, 3, 0, 1, 1)
        dg_grid.attach(Gtk.Label(label="Held keys:", xalign=0.0), 0, 1, 1, 1)
        dg_grid.attach(self.adv_dg_held, 1, 1, 1, 1)
        dg_grid.attach(Gtk.Label(label="Min delta:", xalign=0.0), 2, 1, 1, 1)
        dg_grid.attach(self.adv_dg_min_delta, 3, 1, 1, 1)
        dg_grid.attach(Gtk.Label(label="Orth tolerance:", xalign=0.0), 0, 2, 1, 1)
        dg_grid.attach(self.adv_dg_orth, 1, 2, 1, 1)
        dg_grid.attach(Gtk.Label(label="Cooldown (s):", xalign=0.0), 2, 2, 1, 1)
        dg_grid.attach(self.adv_dg_cd, 3, 2, 1, 1)
        dg_grid.attach(Gtk.Label(label="Up:", xalign=0.0), 0, 3, 1, 1)
        dg_grid.attach(self.adv_dg_up, 1, 3, 1, 1)
        dg_grid.attach(Gtk.Label(label="Down:", xalign=0.0), 2, 3, 1, 1)
        dg_grid.attach(self.adv_dg_down, 3, 3, 1, 1)
        dg_grid.attach(Gtk.Label(label="Left:", xalign=0.0), 0, 4, 1, 1)
        dg_grid.attach(self.adv_dg_left, 1, 4, 1, 1)
        dg_grid.attach(Gtk.Label(label="Right:", xalign=0.0), 2, 4, 1, 1)
        dg_grid.attach(self.adv_dg_right, 3, 4, 1, 1)

        adv_container.pack_start(adv_expander, False, False, 0)

    def build_advanced_tab(self) -> Gtk.Widget:
        tab = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        tab.set_margin_top(12)
        tab.set_margin_bottom(12)
        tab.set_margin_start(12)
        tab.set_margin_end(12)

        top_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        top_bar.get_style_context().add_class("kamvas-card")
        self.adv_path_label = Gtk.Label(xalign=0.0)
        self.adv_path_label.set_ellipsize(3)
        self.adv_path_label.set_text(f"Daemon config: {self.daemon_config_path}")
        top_bar.pack_start(self.adv_path_label, True, True, 0)

        btn_reload = Gtk.Button(label="Reload")
        btn_reload.connect("clicked", lambda *_: self.reload_config())
        btn_save = Gtk.Button(label="Save & Restart Daemon")
        btn_save.get_style_context().add_class("suggested-action")
        btn_save.connect("clicked", self._on_save_clicked)
        top_bar.pack_end(btn_save, False, False, 0)
        top_bar.pack_end(btn_reload, False, False, 0)
        tab.pack_start(top_bar, False, False, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.set_propagate_natural_height(False)
        scroll.set_propagate_natural_width(False)
        if self._adv_container is not None:
            scroll.add(self._adv_container)
        tab.pack_start(scroll, True, True, 0)

        disable_scroll_value_change(tab)
        return tab

    def build_keyboard_tab(self) -> Gtk.Widget:
        tab = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        tab.set_margin_top(12)
        tab.set_margin_bottom(12)
        tab.set_margin_start(12)
        tab.set_margin_end(12)

        top_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        top_bar.get_style_context().add_class("kamvas-card")
        self.kbd_path_label = Gtk.Label(xalign=0.0)
        self.kbd_path_label.set_ellipsize(3)
        self.kbd_path_label.set_text(f"Daemon config: {self.daemon_config_path}")
        top_bar.pack_start(self.kbd_path_label, True, True, 0)

        btn_reload = Gtk.Button(label="Reload")
        btn_reload.connect("clicked", lambda *_: self.reload_config())
        btn_save = Gtk.Button(label="Save & Restart Daemon")
        btn_save.get_style_context().add_class("suggested-action")
        btn_save.connect("clicked", self._on_save_clicked)
        top_bar.pack_end(btn_save, False, False, 0)
        top_bar.pack_end(btn_reload, False, False, 0)
        tab.pack_start(top_bar, False, False, 0)

        prof_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        prof_bar.get_style_context().add_class("kamvas-card")
        prof_lbl = Gtk.Label(label="Editing Profile:", xalign=0.0)
        prof_lbl.get_style_context().add_class("kamvas-section-title")
        prof_bar.pack_start(prof_lbl, False, False, 0)
        self.kbd_prof_combo = Gtk.ComboBoxText()
        self.kbd_prof_combo.connect("changed", self._on_kbd_profile_changed)
        prof_bar.pack_start(self.kbd_prof_combo, False, False, 0)

        self.kbd_active_badge = Gtk.Label(label="", xalign=0.0)
        self.kbd_active_badge.get_style_context().add_class("dim-label")
        prof_bar.pack_start(self.kbd_active_badge, True, True, 0)

        self.kbd_sync_btn = Gtk.Button(label="Use Daemon Active")
        self.kbd_sync_btn.connect("clicked", self._on_kbd_sync_active_clicked)
        prof_bar.pack_end(self.kbd_sync_btn, False, False, 0)
        tab.pack_start(prof_bar, False, False, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.set_propagate_natural_height(False)
        scroll.set_propagate_natural_width(False)
        if self._kbd_container is not None:
            scroll.add(self._kbd_container)
        tab.pack_start(scroll, True, True, 0)

        disable_scroll_value_change(tab)
        self._populate_keyboard_tab_profiles()
        return tab

    def reload_config(self) -> None:
        cfg_txt = f"Daemon config: {self.daemon_config_path}"
        self.path_label.set_text(cfg_txt)
        if self.adv_path_label is not None:
            self.adv_path_label.set_text(cfg_txt)
        if self.kbd_path_label is not None:
            self.kbd_path_label.set_text(cfg_txt)
        if self.daemon_config_path.exists():
            with self.daemon_config_path.open("rb") as fh:
                self.raw_data = tomllib.load(fh)
            if not self.raw_data.get("profiles"):
                self.warn_label.set_text(
                    f"No [profiles.*] sections found in {self.daemon_config_path}. Pass -d <daemon_config.toml> or click '+ Profile'."
                )
                self.warn_label.show()
            else:
                self.warn_label.hide()
        else:
            self.raw_data = {"daemon": {}, "profiles": {}}
            self.warn_label.set_text(
                f"Config file not found: {self.daemon_config_path} (launch with -d /path/to/kamvas_daemon/config.toml)"
            )
            self.warn_label.show()
        self._populate_app_profiles()
        self._populate_experimental_grab()
        self._populate_mouse_grab()
        self._populate_touchpad_grab()
        self._populate_kbd_sequences()
        self._populate_advanced()
        self._refresh_profiles_list()
        self._populate_keyboard_tab_profiles()

    @staticmethod
    def _split_csv(raw: str) -> list[str]:
        return [p.strip() for p in raw.split(",") if p.strip()]

    @staticmethod
    def _summarize_auto_rule(rule: dict[str, Any]) -> str:
        parts: list[str] = []
        for k, lbl in (
            ("app_id", "app_id"),
            ("win_class", "class"),
            ("class", "class"),
            ("title", "title"),
            ("workspace", "ws"),
            ("output", "out"),
            ("keyword", "kw"),
        ):
            val = str(rule.get(k, "")).strip()
            if val:
                parts.append(f"{lbl}={val}")
        return " | ".join(parts) if parts else "(tablet state only)"

    def _populate_app_profiles(self) -> None:
        self._updating_ap = True
        d = self.raw_data.get("daemon", {})
        self.ap_enabled_chk.set_active(bool(d.get("auto_switch_by_window", False)))
        self.ap_require_tablet_chk.set_active(bool(d.get("auto_switch_require_tablet", False)))
        self.ap_fallback_chk.set_active(bool(d.get("auto_switch_fallback_default", True)))
        self.app_rules_store.clear()

        rules = self.raw_data.get("auto_switch_rules", [])
        if isinstance(rules, list):
            for idx, r in enumerate(rules):
                if not isinstance(r, dict):
                    continue
                mode_str = f"{r.get('match_mode', 'all')}/{r.get('match_type', 'contains')}"
                tc_str = str(r.get("tablet_connected", "any"))
                self.app_rules_store.append([
                    "rule",
                    str(idx),
                    self._summarize_auto_rule(r),
                    mode_str,
                    tc_str,
                    str(r.get("profile", "")),
                    "yes" if r.get("enabled", True) else "no",
                ])

        ap = self.raw_data.get("app_profiles", {})
        if isinstance(ap, dict):
            for matcher, target in ap.items():
                self.app_rules_store.append([
                    "legacy",
                    str(matcher),
                    str(matcher),
                    "legacy",
                    "any",
                    str(target),
                    "yes",
                ])
        self._updating_ap = False

    def _on_ap_toggled(self, *_args: Any) -> None:
        if getattr(self, "_updating_ap", False):
            return
        d = self.raw_data.setdefault("daemon", {})
        d["auto_switch_by_window"] = self.ap_enabled_chk.get_active()
        d["auto_switch_require_tablet"] = self.ap_require_tablet_chk.get_active()
        d["auto_switch_fallback_default"] = self.ap_fallback_chk.get_active()

    def _on_add_app_rule(self, *_args: Any) -> None:
        prof_names = list(self.raw_data.get("profiles", {}).keys())
        if not prof_names:
            self.status_cb("Create a profile first before adding an auto-switch rule")
            return
        dlg = _AutoSwitchRuleDialog(
            self.get_toplevel(),
            "Add Auto-Switch Rule",
            prof_names,
            target_profile=self.current_profile or prof_names[0],
        )
        resp = dlg.run()
        rule = dlg.get_rule()
        dlg.destroy()
        if resp == Gtk.ResponseType.OK and rule is not None:
            self.raw_data.setdefault("auto_switch_rules", []).append(rule)
            self._populate_app_profiles()
            self.status_cb(f"Added auto-switch rule -> '{rule['profile']}' (unsaved)")

    def _on_edit_app_rule(self, *_args: Any) -> None:
        model, it = self.app_rules_tree.get_selection().get_selected()
        if it is None:
            return
        kind, key = model[it][0], model[it][1]
        prof_names = list(self.raw_data.get("profiles", {}).keys())

        if kind == "rule":
            idx = int(key)
            rules = self.raw_data.setdefault("auto_switch_rules", [])
            if idx >= len(rules):
                return
            cur_rule = rules[idx]
            dlg = _AutoSwitchRuleDialog(
                self.get_toplevel(),
                "Edit Auto-Switch Rule",
                prof_names,
                rule=cur_rule,
            )
            resp = dlg.run()
            new_rule = dlg.get_rule()
            dlg.destroy()
            if resp == Gtk.ResponseType.OK and new_rule is not None:
                rules[idx] = new_rule
                self._populate_app_profiles()
                self.status_cb(f"Updated auto-switch rule -> '{new_rule['profile']}' (unsaved)")
        else:
            # Legacy [app_profiles] entry: convert to structured rule on edit
            ap = self.raw_data.get("app_profiles", {})
            old_target = str(ap.get(key, "")) if isinstance(ap, dict) else ""
            init_rule: dict[str, Any] = {"profile": old_target, "enabled": True}
            low = key.lower()
            if low.startswith("app_id="):
                init_rule["app_id"] = key.split("=", 1)[1]
                init_rule["match_type"] = "exact"
            elif low.startswith("class="):
                init_rule["win_class"] = key.split("=", 1)[1]
                init_rule["match_type"] = "exact"
            else:
                init_rule["keyword"] = key
            dlg = _AutoSwitchRuleDialog(
                self.get_toplevel(),
                f"Edit Rule '{key}'",
                prof_names,
                rule=init_rule,
            )
            resp = dlg.run()
            new_rule = dlg.get_rule()
            dlg.destroy()
            if resp == Gtk.ResponseType.OK and new_rule is not None:
                if isinstance(ap, dict):
                    ap.pop(key, None)
                self.raw_data.setdefault("auto_switch_rules", []).append(new_rule)
                self._populate_app_profiles()
                self.status_cb(f"Updated rule -> '{new_rule['profile']}' (unsaved)")

    def _on_del_app_rule(self, *_args: Any) -> None:
        model, it = self.app_rules_tree.get_selection().get_selected()
        if it is None:
            return
        kind, key = model[it][0], model[it][1]
        if kind == "rule":
            idx = int(key)
            rules = self.raw_data.get("auto_switch_rules", [])
            if isinstance(rules, list) and 0 <= idx < len(rules):
                rules.pop(idx)
        else:
            ap = self.raw_data.get("app_profiles", {})
            if isinstance(ap, dict):
                ap.pop(key, None)
        self._populate_app_profiles()
        self.status_cb("Removed auto-switch rule (unsaved)")

    def _populate_experimental_grab(self) -> None:
        exp = self.raw_data.get("tablet_grab")
        if not isinstance(exp, dict):
            exp = self.raw_data.get("experimental_tablet_grab", {})
        if not isinstance(exp, dict):
            exp = {}
        self._updating_exp = True
        self.exp_enabled_chk.set_active(bool(exp.get("enabled", False)))
        scope = str(exp.get("pointer_scope", "")).strip().lower()
        if scope not in ("", "tablet", "both"):
            scope = ""
        self.exp_scope_combo.set_active_id(scope)
        self.exp_output_entry.set_text(str(exp.get("tablet_output", "HAT Kamvas 13 0xF000000E")))
        btns = exp.get("gesture_buttons", ["BTN_STYLUS"])
        self.exp_gesture_btns_entry.set_text(_format_binding(btns))
        self.exp_freeze_chk.set_active(bool(exp.get("freeze_cursor", False)))
        self.exp_suppress_touch_chk.set_active(bool(exp.get("suppress_touch", True)))
        self.exp_suppress_btn_chk.set_active(bool(exp.get("suppress_gesture_button", True)))
        self.exp_debug_chk.set_active(bool(exp.get("debug_log", False)))
        self._updating_exp = False

    def _on_exp_changed(self, *_args: Any) -> None:
        if getattr(self, "_updating_exp", False):
            return
        if "tablet_grab" not in self.raw_data and isinstance(self.raw_data.get("experimental_tablet_grab"), dict):
            self.raw_data["tablet_grab"] = dict(self.raw_data.pop("experimental_tablet_grab"))
        else:
            self.raw_data.pop("experimental_tablet_grab", None)
        exp = self.raw_data.setdefault("tablet_grab", {})
        btns = self._split_csv(self.exp_gesture_btns_entry.get_text())
        exp["gesture_buttons"] = btns or ["BTN_STYLUS"]
        exp["enabled"] = self.exp_enabled_chk.get_active()
        exp["pointer_scope"] = self.exp_scope_combo.get_active_id() or ""
        out_name = self.exp_output_entry.get_text().strip()
        if out_name:
            exp["tablet_output"] = out_name
        exp["freeze_cursor"] = self.exp_freeze_chk.get_active()
        exp["suppress_touch"] = self.exp_suppress_touch_chk.get_active()
        exp["suppress_gesture_button"] = self.exp_suppress_btn_chk.get_active()
        exp["debug_log"] = self.exp_debug_chk.get_active()

    def _populate_mouse_grab(self) -> None:
        mg = self.raw_data.get("mouse_grab", {})
        if not isinstance(mg, dict):
            mg = {}
        self._updating_mg = True
        self.mg_enabled_chk.set_active(bool(mg.get("enabled", False)))
        self.mg_freeze_chk.set_active(bool(mg.get("freeze_cursor", True)))
        btns = mg.get("gesture_buttons")
        if isinstance(btns, list) and btns:
            self.mg_btns_entry.set_text(", ".join(str(b) for b in btns))
        else:
            self.mg_btns_entry.set_text(str(mg.get("gesture_button", "BTN_LEFT")))
        self.mg_delay_spin.set_value(float(mg.get("hold_delay_ms", 220)))
        self.mg_thresh_spin.set_value(float(mg.get("move_threshold_px", 14.0)))
        self.mg_cancel_timeout_chk.set_active(bool(mg.get("cancel_timeout_on_move", True)))
        self.mg_debug_chk.set_active(bool(mg.get("debug_log", False)))
        self._updating_mg = False

    def _on_mg_changed(self, *_args: Any) -> None:
        if getattr(self, "_updating_mg", False):
            return
        mg = self.raw_data.setdefault("mouse_grab", {})
        mg.pop("gesture_button", None)
        mg["enabled"] = self.mg_enabled_chk.get_active()
        mg["freeze_cursor"] = self.mg_freeze_chk.get_active()
        btns = _parse_binding(self.mg_btns_entry.get_text())
        if isinstance(btns, str):
            btns = [btns] if btns else ["BTN_LEFT"]
        mg["gesture_buttons"] = btns or ["BTN_LEFT"]
        mg["hold_delay_ms"] = int(self.mg_delay_spin.get_value())
        mg["move_threshold_px"] = round(self.mg_thresh_spin.get_value(), 1)
        mg["cancel_timeout_on_move"] = self.mg_cancel_timeout_chk.get_active()
        mg["debug_log"] = self.mg_debug_chk.get_active()

    def _populate_touchpad_grab(self) -> None:
        tpg = self.raw_data.get("touchpad_grab", {})
        if not isinstance(tpg, dict):
            tpg = {}
        self._updating_tpg = True
        self.tpg_enabled_chk.set_active(bool(tpg.get("enabled", False)))
        self.tpg_freeze_chk.set_active(bool(tpg.get("freeze_cursor", True)))
        self.tpg_delay_spin.set_value(float(tpg.get("hold_delay_ms", 220)))
        self.tpg_thresh_spin.set_value(float(tpg.get("move_threshold_px", 16.0)))
        self.tpg_tap_max_spin.set_value(float(tpg.get("tap_max_ms", 220)))
        self.tpg_dbl_win_spin.set_value(float(tpg.get("double_tap_window_ms", 320)))
        self.tpg_scale_spin.set_value(float(tpg.get("pixel_scale", 0.25)))
        self.tpg_cancel_timeout_chk.set_active(bool(tpg.get("cancel_timeout_on_move", True)))
        self.tpg_debug_chk.set_active(bool(tpg.get("debug_log", False)))
        self._updating_tpg = False

    def _on_tpg_changed(self, *_args: Any) -> None:
        if getattr(self, "_updating_tpg", False):
            return
        tpg = self.raw_data.setdefault("touchpad_grab", {})
        tpg["enabled"] = self.tpg_enabled_chk.get_active()
        tpg["freeze_cursor"] = self.tpg_freeze_chk.get_active()
        tpg["hold_delay_ms"] = int(self.tpg_delay_spin.get_value())
        tpg["move_threshold_px"] = round(self.tpg_thresh_spin.get_value(), 1)
        tpg["tap_max_ms"] = int(self.tpg_tap_max_spin.get_value())
        tpg["double_tap_window_ms"] = int(self.tpg_dbl_win_spin.get_value())
        tpg["pixel_scale"] = round(self.tpg_scale_spin.get_value(), 2)
        tpg["cancel_timeout_on_move"] = self.tpg_cancel_timeout_chk.get_active()
        tpg["debug_log"] = self.tpg_debug_chk.get_active()

    def _populate_kbd_sequences(self) -> None:
        ks = self.raw_data.get("keyboard_sequences", {})
        if not isinstance(ks, dict):
            ks = {}
        self._updating_ks = True
        self.ks_enabled_chk.set_active(bool(ks.get("enabled", False)))
        self.ks_debug_chk.set_active(bool(ks.get("debug_log", False)))
        self.ks_tap_max_spin.set_value(float(ks.get("tap_max_ms", 260)))
        self.ks_timeout_spin.set_value(float(ks.get("sequence_timeout_ms", 380)))
        self.ks_kw_entry.set_text(", ".join(str(k) for k in ks.get("target_device_keywords", [])))
        self._updating_ks = False
        self._refresh_ks_rules_table()

    def _refresh_ks_rules_table(self) -> None:
        self.ks_rules_store.clear()
        ks = self.raw_data.get("keyboard_sequences", {})
        if not isinstance(ks, dict):
            return
        for rule in ks.get("rules", []):
            if not isinstance(rule, dict):
                continue
            seq = rule.get("sequence", [])
            seq_txt = ", ".join(str(x) for x in seq) if isinstance(seq, list) else str(seq)
            prof_txt = str(rule.get("profile", "")).strip() or "Global"
            act_txt = _format_binding(rule.get("action"))
            en_txt = "Yes" if rule.get("enabled", True) else "No"
            self.ks_rules_store.append([seq_txt, prof_txt, act_txt, en_txt])

    def _on_ks_changed(self, *_args: Any) -> None:
        if getattr(self, "_updating_ks", False):
            return
        ks = self.raw_data.setdefault("keyboard_sequences", {})
        ks["enabled"] = self.ks_enabled_chk.get_active()
        ks["debug_log"] = self.ks_debug_chk.get_active()
        ks["tap_max_ms"] = int(self.ks_tap_max_spin.get_value())
        ks["sequence_timeout_ms"] = int(self.ks_timeout_spin.get_value())
        ks["target_device_keywords"] = self._split_csv(self.ks_kw_entry.get_text())

    def _selected_ks_rule_index(self) -> int | None:
        sel = self.ks_rules_tree.get_selection()
        model, tree_iter = sel.get_selected()
        if tree_iter is None:
            return None
        path = model.get_path(tree_iter)
        return path.get_indices()[0] if path else None

    def _on_add_ks_rule(self, *_args: Any) -> None:
        pnames = list(self.raw_data.get("profiles", {}).keys())
        dlg = KeyboardSequenceRuleDialog(
            self.get_toplevel(),
            "Add Keyboard Sequence Rule",
            pnames,
            _collect_action_suggestions(self.raw_data),
        )
        if dlg.run() == Gtk.ResponseType.OK:
            rule = dlg.get_rule()
            if rule is not None:
                ks = self.raw_data.setdefault("keyboard_sequences", {})
                rules = ks.setdefault("rules", [])
                rules.append(rule)
                self._refresh_ks_rules_table()
        dlg.destroy()

    def _on_edit_ks_rule(self, *_args: Any) -> None:
        idx = self._selected_ks_rule_index()
        if idx is None:
            return
        ks = self.raw_data.setdefault("keyboard_sequences", {})
        rules = ks.setdefault("rules", [])
        if idx >= len(rules) or not isinstance(rules[idx], dict):
            return
        cur = rules[idx]
        seq_raw = cur.get("sequence", [])
        seq_txt = ", ".join(str(x) for x in seq_raw) if isinstance(seq_raw, list) else str(seq_raw)
        pnames = list(self.raw_data.get("profiles", {}).keys())
        dlg = KeyboardSequenceRuleDialog(
            self.get_toplevel(),
            "Edit Keyboard Sequence Rule",
            pnames,
            _collect_action_suggestions(self.raw_data),
            sequence_text=seq_txt,
            action_text=_format_binding(cur.get("action")),
            profile_text=str(cur.get("profile", "")).strip(),
            enabled=bool(cur.get("enabled", True)),
        )
        if dlg.run() == Gtk.ResponseType.OK:
            rule = dlg.get_rule()
            if rule is not None:
                rules[idx] = rule
                self._refresh_ks_rules_table()
        dlg.destroy()

    def _on_del_ks_rule(self, *_args: Any) -> None:
        idx = self._selected_ks_rule_index()
        if idx is None:
            return
        ks = self.raw_data.get("keyboard_sequences", {})
        rules = ks.get("rules", []) if isinstance(ks, dict) else []
        if 0 <= idx < len(rules):
            rules.pop(idx)
            self._refresh_ks_rules_table()

    def _read_daemon_active_profile(self) -> str | None:
        if self._state_file_override is not None:
            st_path = self._state_file_override
        else:
            raw_sf = str(self.raw_data.get("daemon", {}).get("state_file", "~/.local/state/kamvas_daemon_state.json"))
            st_path = Path(raw_sf).expanduser()
        try:
            if st_path.exists():
                data = json.loads(st_path.read_text(encoding="utf-8"))
                prof = str(data.get("profile", "")).strip()
                return prof or None
        except (OSError, json.JSONDecodeError):
            pass
        return None

    def _update_kbd_active_badge(self) -> None:
        if not hasattr(self, "kbd_active_badge"):
            return
        active_daemon = self._read_daemon_active_profile()
        selected = self._kbd_selected_profile()
        if active_daemon:
            if selected == active_daemon:
                self.kbd_active_badge.set_text(f"Daemon active: {active_daemon} (synced)")
                self.kbd_sync_btn.set_sensitive(False)
            else:
                self.kbd_active_badge.set_text(f"Daemon active: {active_daemon}")
                pnames = list(self.raw_data.get("profiles", {}).keys())
                self.kbd_sync_btn.set_sensitive(active_daemon in pnames)
        else:
            self.kbd_active_badge.set_text("Daemon state unavailable")
            self.kbd_sync_btn.set_sensitive(False)

    def _on_kbd_sync_active_clicked(self, *_args: Any) -> None:
        active_daemon = self._read_daemon_active_profile()
        pnames = list(self.raw_data.get("profiles", {}).keys())
        if active_daemon and active_daemon in pnames:
            self.kbd_prof_combo.set_active_id(active_daemon)

    def _populate_keyboard_tab_profiles(self) -> None:
        if not hasattr(self, "kbd_prof_combo"):
            return
        self._updating_kbd_prof = True
        pnames = list(self.raw_data.get("profiles", {}).keys())
        cur = self.kbd_prof_combo.get_active_id()
        if not cur or cur not in pnames:
            active_daemon = self._read_daemon_active_profile()
            default_prof = str(self.raw_data.get("daemon", {}).get("default_profile", "")).strip()
            for candidate in (active_daemon, default_prof, self.current_profile):
                if candidate and candidate in pnames:
                    cur = candidate
                    break
        self.kbd_prof_combo.remove_all()
        for pname in pnames:
            self.kbd_prof_combo.append(pname, pname)
        if cur and cur in pnames:
            self.kbd_prof_combo.set_active_id(cur)
        elif pnames:
            self.kbd_prof_combo.set_active(0)
        self._updating_kbd_prof = False
        self._refresh_kbd_tab_tables()

    def _on_kbd_profile_changed(self, *_args: Any) -> None:
        if getattr(self, "_updating_kbd_prof", False):
            return
        self._refresh_kbd_tab_tables()

    def _kbd_selected_profile(self) -> str | None:
        if hasattr(self, "kbd_prof_combo"):
            return self.kbd_prof_combo.get_active_id() or self.current_profile
        return self.current_profile

    def _refresh_kbd_tab_tables(self) -> None:
        self.kbd_keys_store.clear()
        self.kbd_knob_store.clear()
        pname = self._kbd_selected_profile()
        if hasattr(self, "kbd_ka_hdr"):
            self.kbd_ka_hdr.set_text(f"KEYBOARD KEY ACTIONS — {pname}" if pname else "KEYBOARD KEY ACTIONS")
        if hasattr(self, "kbd_knob_hdr"):
            self.kbd_knob_hdr.set_text(f"KEYBOARD KNOB MODES (WHEEL3) — {pname}" if pname else "KEYBOARD KNOB MODES (WHEEL3)")
        self._update_kbd_active_badge()
        if not pname:
            return
        pdata = self.raw_data.get("profiles", {}).get(pname, {})
        if not isinstance(pdata, dict):
            return
        keys = pdata.get("keys", {})
        if isinstance(keys, dict):
            for kname, kval in keys.items():
                if not str(kname).upper().startswith("BTN_"):
                    self.kbd_keys_store.append([str(kname), _format_binding(kval)])
        wheels = pdata.get("wheels", {})
        knob_modes = wheels.get("wheel3", []) if isinstance(wheels, dict) else []
        if isinstance(knob_modes, list):
            for idx, m in enumerate(knob_modes):
                if isinstance(m, dict):
                    self.kbd_knob_store.append([
                        idx,
                        str(m.get("name", "")),
                        str(m.get("icon", "")),
                        str(m.get("class", "")),
                        _format_binding(m.get("cw")),
                        _format_binding(m.get("ccw")),
                    ])

    def _on_add_kbd_key(self, *_args: Any) -> None:
        pname = self._kbd_selected_profile()
        if not pname:
            return
        dlg = _KeyBindingDialog(
            self.get_toplevel(),
            f"Add Keyboard Action ({pname})",
            self.raw_data,
        )
        resp = dlg.run()
        key = dlg.key_selector.get_text().strip()
        raw_b = dlg.bind_selector.get_text()
        dlg.destroy()
        if resp == Gtk.ResponseType.OK and key:
            pdata = self.raw_data.setdefault("profiles", {}).setdefault(pname, {})
            pdata.setdefault("keys", {})[key] = _parse_binding(raw_b)
            self._refresh_kbd_tab_tables()
            if pname == self.current_profile:
                self._populate_profile_details()
            self.status_cb(f"Added keyboard action '{key}' in {pname} (unsaved)")

    def _on_edit_kbd_key(self, *_args: Any) -> None:
        pname = self._kbd_selected_profile()
        if not pname:
            return
        model, it = self.kbd_keys_tree.get_selection().get_selected()
        if it is None:
            return
        old_key = model[it][0]
        old_b = model[it][1]
        dlg = _KeyBindingDialog(
            self.get_toplevel(),
            f"Edit Keyboard Action ({pname})",
            self.raw_data,
            old_key,
            old_b,
        )
        resp = dlg.run()
        new_key = dlg.key_selector.get_text().strip()
        raw_b = dlg.bind_selector.get_text()
        dlg.destroy()
        if resp == Gtk.ResponseType.OK and new_key:
            pdata = self.raw_data.setdefault("profiles", {}).setdefault(pname, {})
            keys = pdata.setdefault("keys", {})
            if new_key != old_key:
                keys.pop(old_key, None)
            keys[new_key] = _parse_binding(raw_b)
            self._refresh_kbd_tab_tables()
            if pname == self.current_profile:
                self._populate_profile_details()
            self.status_cb(f"Updated keyboard action '{new_key}' in {pname} (unsaved)")

    def _on_del_kbd_key(self, *_args: Any) -> None:
        pname = self._kbd_selected_profile()
        if not pname:
            return
        model, it = self.kbd_keys_tree.get_selection().get_selected()
        if it is None:
            return
        kname = model[it][0]
        keys = self.raw_data.get("profiles", {}).get(pname, {}).get("keys", {})
        if isinstance(keys, dict):
            keys.pop(kname, None)
        self._refresh_kbd_tab_tables()
        if pname == self.current_profile:
            self._populate_profile_details()
        self.status_cb(f"Removed keyboard action '{kname}' from {pname} (unsaved)")

    def _on_add_kbd_knob(self, *_args: Any) -> None:
        pname = self._kbd_selected_profile()
        if not pname:
            return
        dlg = _WheelModeDialog(
            self.get_toplevel(),
            f"Add Knob Mode ({pname})",
            self.raw_data,
            wheel_id="wheel3",
            wheel_choices=["wheel3"],
        )
        resp = dlg.run()
        wid = dlg.wheel_combo.get_active_text().strip() or "wheel3"
        name = dlg.name_entry.get_text().strip()
        icon = dlg.icon_entry.get_text().strip()
        css = dlg.class_entry.get_text().strip()
        cw = dlg.cw_selector.get_text()
        ccw = dlg.ccw_selector.get_text()
        mods = dlg.get_modifiers()
        dlg.destroy()
        if resp == Gtk.ResponseType.OK and name:
            entry: dict[str, Any] = {
                "name": name,
                "icon": icon,
                "class": css,
                "cw": _parse_binding(cw),
                "ccw": _parse_binding(ccw),
            }
            if mods:
                entry["modifiers"] = mods
            pdata = self.raw_data.setdefault("profiles", {}).setdefault(pname, {})
            pdata.setdefault("wheels", {}).setdefault(wid, []).append(entry)
            self._refresh_kbd_tab_tables()
            if pname == self.current_profile:
                self._populate_profile_details()
            self.status_cb(f"Added knob mode '{name}' in {pname} (unsaved)")

    def _on_edit_kbd_knob(self, *_args: Any) -> None:
        pname = self._kbd_selected_profile()
        if not pname:
            return
        model, it = self.kbd_knob_tree.get_selection().get_selected()
        if it is None:
            return
        idx = int(model[it][0])
        modes = self.raw_data.get("profiles", {}).get(pname, {}).get("wheels", {}).get("wheel3", [])
        if not isinstance(modes, list) or idx >= len(modes) or not isinstance(modes[idx], dict):
            return
        cur = modes[idx]
        dlg = _WheelModeDialog(
            self.get_toplevel(),
            f"Edit Knob Mode ({pname})",
            self.raw_data,
            wheel_id="wheel3",
            wheel_choices=["wheel3"],
            name=str(cur.get("name", "")),
            icon=str(cur.get("icon", "")),
            css_class=str(cur.get("class", "")),
            cw=_format_binding(cur.get("cw")),
            ccw=_format_binding(cur.get("ccw")),
            modifiers=cur.get("modifiers") if isinstance(cur.get("modifiers"), dict) else None,
        )
        resp = dlg.run()
        entry: dict[str, Any] = {
            "name": dlg.name_entry.get_text().strip(),
            "icon": dlg.icon_entry.get_text().strip(),
            "class": dlg.class_entry.get_text().strip(),
            "cw": _parse_binding(dlg.cw_selector.get_text()),
            "ccw": _parse_binding(dlg.ccw_selector.get_text()),
        }
        mods = dlg.get_modifiers()
        if mods:
            entry["modifiers"] = mods
        dlg.destroy()
        if resp == Gtk.ResponseType.OK and entry["name"]:
            modes[idx] = entry
            self._refresh_kbd_tab_tables()
            if pname == self.current_profile:
                self._populate_profile_details()
            self.status_cb(f"Updated knob mode '{entry['name']}' in {pname} (unsaved)")

    def _on_del_kbd_knob(self, *_args: Any) -> None:
        pname = self._kbd_selected_profile()
        if not pname:
            return
        model, it = self.kbd_knob_tree.get_selection().get_selected()
        if it is None:
            return
        idx = int(model[it][0])
        modes = self.raw_data.get("profiles", {}).get(pname, {}).get("wheels", {}).get("wheel3", [])
        if isinstance(modes, list) and 0 <= idx < len(modes):
            modes.pop(idx)
        self._refresh_kbd_tab_tables()
        if pname == self.current_profile:
            self._populate_profile_details()
        self.status_cb(f"Removed knob mode from {pname} (unsaved)")

    def _populate_advanced(self) -> None:
        self._updating_adv = True
        d = self.raw_data.get("daemon", {})
        dbg = self.raw_data.get("debug", {})
        pb = self.raw_data.get("pen_buttons", {})
        thr = self.raw_data.get("thresholds", {})
        tg = self.raw_data.get("tablet_grab") or self.raw_data.get("experimental_tablet_grab") or {}
        mg = self.raw_data.get("mouse_grab", {})
        dg = self.raw_data.get("directional_gestures", {})
        dgb = dg.get("bindings", {}) if isinstance(dg, dict) else {}

        self.adv_state_file.set_text(str(self._state_file_override) if self._state_file_override is not None else str(d.get("state_file", "~/.local/state/kamvas_daemon_state.json")))
        self.adv_uinput_name.set_text(str(d.get("uinput_name", "Kamvas-Virtual-Macro-Keyboard")))
        self.adv_name_keywords.set_text(_format_binding(d.get("name_keywords", [])))
        self.adv_rescan.set_value(float(d.get("rescan_interval", 2.0)))
        self.adv_notify.set_active(bool(d.get("notify_enabled", True)))
        self.adv_log_sync.set_active(bool(dbg.get("log_sync_events", False)))

        self.adv_btn_near.set_text(str(pb.get("near_tip", "BTN_STYLUS2")))
        self.adv_btn_mid.set_text(str(pb.get("middle", "BTN_STYLUS")))
        self.adv_btn_top.set_text(str(pb.get("top", "BTN_STYLUS3")))

        self.adv_tip_dist.set_value(float(thr.get("tip_tap_max_distance", 25.0)))
        self.adv_press_ratio.set_value(float(thr.get("pressure_peak_ratio", 0.88)))
        self.adv_press_cd.set_value(float(thr.get("pressure_cooldown", 0.6)))
        self.adv_tilt_mag.set_value(float(thr.get("tilt_peak_magnitude", 34.0)))
        self.adv_tilt_cd.set_value(float(thr.get("tilt_cooldown", 0.6)))

        self.adv_tg_kw.set_text(_format_binding(tg.get("target_device_keywords", [])))
        self.adv_tg_uinput.set_text(str(tg.get("passthrough_uinput_name", "Kamvas-Virtual-Tablet-Passthrough")))
        self.adv_mg_kw.set_text(_format_binding(mg.get("target_device_keywords", [])))
        self.adv_mg_excl.set_text(_format_binding(mg.get("exclude_device_keywords", [])))
        self.adv_mg_uinput.set_text(str(mg.get("passthrough_uinput_name", "Kamvas-Virtual-Mouse-Passthrough")))

        self.adv_dg_enabled.set_active(bool(dg.get("enabled", False)))
        self.adv_dg_touch.set_active(bool(dg.get("touch", False)))
        self.adv_dg_profile.set_text(str(dg.get("profile", "")))
        self.adv_dg_held.set_text(_format_binding(dg.get("held_keys", [])))
        self.adv_dg_min_delta.set_value(float(dg.get("min_delta", 120.0)))
        self.adv_dg_orth.set_value(float(dg.get("orth_tolerance", 80.0)))
        self.adv_dg_cd.set_value(float(dg.get("cooldown", 0.4)))
        self.adv_dg_up.set_text(_format_binding(dgb.get("up", "")))
        self.adv_dg_down.set_text(_format_binding(dgb.get("down", "")))
        self.adv_dg_left.set_text(_format_binding(dgb.get("left", "")))
        self.adv_dg_right.set_text(_format_binding(dgb.get("right", "")))
        self._updating_adv = False

    def _on_adv_changed(self, *_args: Any) -> None:
        if getattr(self, "_updating_adv", False):
            return
        d = self.raw_data.setdefault("daemon", {})
        d["state_file"] = self.adv_state_file.get_text().strip() or "~/.local/state/kamvas_daemon_state.json"
        d["uinput_name"] = self.adv_uinput_name.get_text().strip() or "Kamvas-Virtual-Macro-Keyboard"
        d["name_keywords"] = self._split_csv(self.adv_name_keywords.get_text())
        d["rescan_interval"] = round(self.adv_rescan.get_value(), 1)
        d["notify_enabled"] = self.adv_notify.get_active()

        dbg = self.raw_data.setdefault("debug", {})
        dbg["log_sync_events"] = self.adv_log_sync.get_active()

        pb = self.raw_data.setdefault("pen_buttons", {})
        pb["near_tip"] = self.adv_btn_near.get_text().strip() or "BTN_STYLUS2"
        pb["middle"] = self.adv_btn_mid.get_text().strip() or "BTN_STYLUS"
        pb["top"] = self.adv_btn_top.get_text().strip() or "BTN_STYLUS3"

        thr = self.raw_data.setdefault("thresholds", {})
        thr["tip_tap_max_distance"] = round(self.adv_tip_dist.get_value(), 1)
        thr["pressure_peak_ratio"] = round(self.adv_press_ratio.get_value(), 2)
        thr["pressure_cooldown"] = round(self.adv_press_cd.get_value(), 2)
        thr["tilt_peak_magnitude"] = round(self.adv_tilt_mag.get_value(), 1)
        thr["tilt_cooldown"] = round(self.adv_tilt_cd.get_value(), 2)

        tg = self.raw_data.setdefault("tablet_grab", {})
        tg["target_device_keywords"] = self._split_csv(self.adv_tg_kw.get_text())
        tg["passthrough_uinput_name"] = self.adv_tg_uinput.get_text().strip() or "Kamvas-Virtual-Tablet-Passthrough"

        mg = self.raw_data.setdefault("mouse_grab", {})
        mg["target_device_keywords"] = self._split_csv(self.adv_mg_kw.get_text())
        mg["exclude_device_keywords"] = self._split_csv(self.adv_mg_excl.get_text())
        mg["passthrough_uinput_name"] = self.adv_mg_uinput.get_text().strip() or "Kamvas-Virtual-Mouse-Passthrough"

        dg = self.raw_data.setdefault("directional_gestures", {})
        dg["enabled"] = self.adv_dg_enabled.get_active()
        dg["touch"] = self.adv_dg_touch.get_active()
        dg["profile"] = self.adv_dg_profile.get_text().strip()
        dg["held_keys"] = self._split_csv(self.adv_dg_held.get_text())
        dg["min_delta"] = round(self.adv_dg_min_delta.get_value(), 1)
        dg["orth_tolerance"] = round(self.adv_dg_orth.get_value(), 1)
        dg["cooldown"] = round(self.adv_dg_cd.get_value(), 2)

        dgb = dg.setdefault("bindings", {})
        dgb["up"] = _parse_binding(self.adv_dg_up.get_text())
        dgb["down"] = _parse_binding(self.adv_dg_down.get_text())
        dgb["left"] = _parse_binding(self.adv_dg_left.get_text())
        dgb["right"] = _parse_binding(self.adv_dg_right.get_text())

    def _refresh_profiles_list(self) -> None:
        for child in self.prof_listbox.get_children():
            self.prof_listbox.remove(child)
        profiles = self.raw_data.get("profiles", {})
        first_row = None
        selected_row = None
        for pname, pdata in profiles.items():
            row = Gtk.ListBoxRow()
            row._profile_name = pname  # type: ignore[attr-defined]
            icon = str(pdata.get("icon", "")).strip() if isinstance(pdata, dict) else ""
            disp = f"{icon}  {pname}" if icon else pname
            lbl = Gtk.Label(label=disp, xalign=0.0)
            lbl.set_margin_top(6)
            lbl.set_margin_bottom(6)
            lbl.set_margin_start(8)
            lbl.set_margin_end(8)
            row.add(lbl)
            self.prof_listbox.add(row)
            if first_row is None:
                first_row = row
            if pname == self.current_profile:
                selected_row = row
        self.prof_listbox.show_all()
        target = selected_row or first_row
        if target is not None:
            self.prof_listbox.select_row(target)

    def _on_profile_selected(self, _lb: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if row is None:
            self.current_profile = None
            return
        self.current_profile = getattr(row, "_profile_name", None)
        self._populate_profile_details()

    def _populate_profile_details(self) -> None:
        pdata = self.raw_data.get("profiles", {}).get(self.current_profile or "", {})
        self._updating_meta = True
        self.icon_entry.set_text(str(pdata.get("icon", "")))
        self.class_entry.set_text(str(pdata.get("class", "")))
        default_p = self.raw_data.get("daemon", {}).get("default_profile", "")
        self.default_chk.set_active(self.current_profile == default_p)
        self._updating_meta = False

        self.keys_store.clear()
        for k, v in pdata.get("keys", {}).items():
            self.keys_store.append([str(k), _format_binding(v)])

        self.wheels_store.clear()
        for wid, modes in pdata.get("wheels", {}).items():
            if not isinstance(modes, list):
                continue
            for idx, m in enumerate(modes):
                self.wheels_store.append([
                    str(wid),
                    idx,
                    str(m.get("name", "")),
                    str(m.get("icon", "")),
                    str(m.get("class", "")),
                    _format_binding(m.get("cw")),
                    _format_binding(m.get("ccw")),
                ])

    def _on_meta_changed(self, *_args: Any) -> None:
        if getattr(self, "_updating_meta", False) or not self.current_profile:
            return
        pdata = self.raw_data.setdefault("profiles", {}).setdefault(self.current_profile, {})
        pdata["icon"] = self.icon_entry.get_text().strip()
        pdata["class"] = self.class_entry.get_text().strip()

    def _on_default_toggled(self, btn: Gtk.CheckButton) -> None:
        if getattr(self, "_updating_meta", False) or not self.current_profile:
            return
        if btn.get_active():
            self.raw_data.setdefault("daemon", {})["default_profile"] = self.current_profile

    def _on_add_profile(self, *_args: Any) -> None:
        dlg = Gtk.Dialog(title="New Profile", transient_for=self.get_toplevel(), flags=0)
        dlg.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dlg.add_button("Create", Gtk.ResponseType.OK)
        entry = Gtk.Entry(placeholder_text="ex: Krita, Blender, Desktop")
        box = dlg.get_content_area()
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)
        box.pack_start(entry, True, True, 0)
        disable_scroll_value_change(dlg)
        dlg.show_all()
        resp = dlg.run()
        name = entry.get_text().strip()
        dlg.destroy()
        if resp == Gtk.ResponseType.OK and name:
            profiles = self.raw_data.setdefault("profiles", {})
            if name not in profiles:
                profiles[name] = {
                    "icon": "✏️",
                    "class": name.lower(),
                    "keys": {},
                    "wheel_rel_map": {"REL_WHEEL": "wheel1", "REL_HWHEEL": "wheel2"},
                    "wheel_key_map": {
                        "KEY_F20": ["wheel1", "ccw"],
                        "KEY_F21": ["wheel1", "cw"],
                        "KEY_F22": ["wheel2", "ccw"],
                        "KEY_F23": ["wheel2", "cw"],
                    },
                    "wheels": {"wheel1": [], "wheel2": []},
                }
                order = self.raw_data.setdefault("daemon", {}).setdefault("profile_order", [])
                if name not in order:
                    order.append(name)
                self.current_profile = name
                self._refresh_profiles_list()

    def _on_delete_profile(self, *_args: Any) -> None:
        if not self.current_profile:
            return
        self.raw_data.get("profiles", {}).pop(self.current_profile, None)
        order = self.raw_data.get("daemon", {}).get("profile_order", [])
        if self.current_profile in order:
            order.remove(self.current_profile)
        self.current_profile = None
        self._refresh_profiles_list()

    def _on_add_key(self, *_args: Any) -> None:
        if not self.current_profile:
            return
        dlg = _KeyBindingDialog(self.get_toplevel(), "Add Key Binding", self.raw_data)
        resp = dlg.run()
        kname = dlg.key_selector.get_text()
        btext = dlg.bind_selector.get_text()
        dlg.destroy()
        if resp == Gtk.ResponseType.OK and kname:
            pdata = self.raw_data["profiles"][self.current_profile]
            pdata.setdefault("keys", {})[kname] = _parse_binding(btext)
            self._populate_profile_details()

    def _on_edit_key(self, *_args: Any) -> None:
        if not self.current_profile:
            return
        model, it = self.keys_tree.get_selection().get_selected()
        if it is None:
            return
        old_k, old_b = model[it][0], model[it][1]
        dlg = _KeyBindingDialog(self.get_toplevel(), f"Edit '{old_k}'", self.raw_data, old_k, old_b)
        resp = dlg.run()
        new_k = dlg.key_selector.get_text()
        new_b = dlg.bind_selector.get_text()
        dlg.destroy()
        if resp == Gtk.ResponseType.OK and new_k:
            keys = self.raw_data["profiles"][self.current_profile].setdefault("keys", {})
            if new_k != old_k:
                keys.pop(old_k, None)
            keys[new_k] = _parse_binding(new_b)
            self._populate_profile_details()

    def _on_del_key(self, *_args: Any) -> None:
        if not self.current_profile:
            return
        model, it = self.keys_tree.get_selection().get_selected()
        if it is None:
            return
        self.raw_data["profiles"][self.current_profile].get("keys", {}).pop(model[it][0], None)
        self._populate_profile_details()

    def _on_add_wheel(self, *_args: Any) -> None:
        if not self.current_profile:
            return
        dlg = _WheelModeDialog(self.get_toplevel(), "Add Wheel Mode", self.raw_data)
        resp = dlg.run()
        wid = dlg.wheel_combo.get_active_text().strip() or "wheel1"
        name = dlg.name_entry.get_text().strip()
        icon = dlg.icon_entry.get_text().strip()
        css = dlg.class_entry.get_text().strip()
        cw = dlg.cw_selector.get_text()
        ccw = dlg.ccw_selector.get_text()
        mods = dlg.get_modifiers()
        dlg.destroy()
        if resp == Gtk.ResponseType.OK and name:
            entry: dict[str, Any] = {
                "name": name,
                "icon": icon,
                "class": css,
                "cw": _parse_binding(cw),
                "ccw": _parse_binding(ccw),
            }
            if mods:
                entry["modifiers"] = mods
            wheels = self.raw_data["profiles"][self.current_profile].setdefault("wheels", {})
            wheels.setdefault(wid, []).append(entry)
            self._populate_profile_details()
            if self.current_profile == self._kbd_selected_profile():
                self._refresh_kbd_tab_tables()

    def _on_edit_wheel(self, *_args: Any) -> None:
        if not self.current_profile:
            return
        model, it = self.wheels_tree.get_selection().get_selected()
        if it is None:
            return
        wid, idx = model[it][0], model[it][1]
        cur_modes = self.raw_data.get("profiles", {}).get(self.current_profile, {}).get("wheels", {}).get(wid, [])
        cur_mode = cur_modes[idx] if isinstance(cur_modes, list) and idx < len(cur_modes) and isinstance(cur_modes[idx], dict) else {}
        dlg = _WheelModeDialog(
            self.get_toplevel(),
            f"Edit '{model[it][2]}'",
            self.raw_data,
            wheel_id=wid,
            name=model[it][2],
            icon=model[it][3],
            css_class=model[it][4],
            cw=model[it][5],
            ccw=model[it][6],
            modifiers=cur_mode.get("modifiers") if isinstance(cur_mode.get("modifiers"), dict) else None,
        )
        resp = dlg.run()
        new_wid = dlg.wheel_combo.get_active_text().strip() or wid
        entry: dict[str, Any] = {
            "name": dlg.name_entry.get_text().strip(),
            "icon": dlg.icon_entry.get_text().strip(),
            "class": dlg.class_entry.get_text().strip(),
            "cw": _parse_binding(dlg.cw_selector.get_text()),
            "ccw": _parse_binding(dlg.ccw_selector.get_text()),
        }
        mods = dlg.get_modifiers()
        if mods:
            entry["modifiers"] = mods
        dlg.destroy()
        if resp == Gtk.ResponseType.OK and entry["name"]:
            wheels = self.raw_data["profiles"][self.current_profile].setdefault("wheels", {})
            if new_wid == wid:
                wheels[wid][idx] = entry
            else:
                wheels[wid].pop(idx)
                wheels.setdefault(new_wid, []).append(entry)
            self._populate_profile_details()
            if self.current_profile == self._kbd_selected_profile():
                self._refresh_kbd_tab_tables()

    def _on_del_wheel(self, *_args: Any) -> None:
        if not self.current_profile:
            return
        model, it = self.wheels_tree.get_selection().get_selected()
        if it is None:
            return
        wid, idx = model[it][0], model[it][1]
        self.raw_data["profiles"][self.current_profile].get("wheels", {}).get(wid, []).pop(idx)
        self._populate_profile_details()

    def _on_save_clicked(self, *_args: Any) -> None:
        self.daemon_config_path.parent.mkdir(parents=True, exist_ok=True)
        self.daemon_config_path.write_text(dump_daemon_toml(self.raw_data), encoding="utf-8")
        subprocess.Popen(["systemctl", "--user", "restart", "kamvas-profile-daemon.service"])
        self.status_cb("Daemon profiles saved & kamvas-profile-daemon.service restarted")
