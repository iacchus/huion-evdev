#!/usr/bin/env python3
from __future__ import annotations

import json
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

DEFAULT_DAEMON_CONFIG_PATH = Path.home() / ".config/kamvas-daemon/config.toml"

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

    for section, val in data.items():
        if section in {
            "daemon",
            "pen_buttons",
            "thresholds",
            "debug",
            "directional_gestures",
            "tablet_grab",
            "experimental_tablet_grab",
            "profiles",
        }:
            continue
        if isinstance(val, dict):
            lines.append(f"[{section}]")
            for k, v in val.items():
                lines.append(f"{k} = {_toml_value(v)}")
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


class _EvdevKeyCaptureDialog(Gtk.Dialog):
    """Modal dialog that captures a key or chord and formats it as evdev KEY_*."""

    def __init__(self, parent: Gtk.Window, *, allow_modifiers: bool = True) -> None:
        super().__init__(title="Capture Evdev Key", transient_for=parent, flags=0)
        self.set_default_size(360, 150)
        self.allow_modifiers = allow_modifiers
        self.add_button("Cancel", Gtk.ResponseType.CANCEL)
        self.ok_button = self.add_button("Use Key", Gtk.ResponseType.OK)
        self.ok_button.set_sensitive(False)

        self.captured_value: str = ""

        box = self.get_content_area()
        box.set_spacing(10)
        box.set_margin_top(16)
        box.set_margin_bottom(12)
        box.set_margin_start(16)
        box.set_margin_end(16)

        prompt = Gtk.Label(
            label="Press any key or shortcut (e.g. Ctrl+Z, B, ]):"
            if allow_modifiers
            else "Press the physical key to bind (e.g. F13, Space):"
        )
        prompt.set_line_wrap(True)
        box.pack_start(prompt, False, False, 0)

        self.preview_label = Gtk.Label()
        self.preview_label.set_markup("<span size='large' weight='bold'>Waiting for key...</span>")
        box.pack_start(self.preview_label, True, True, 0)

        self.add_events(Gdk.EventMask.KEY_PRESS_MASK)
        self.connect("key-press-event", self._on_key_press)
        self.show_all()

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
        self.captured_value = ", ".join(parts)
        escaped = GLib.markup_escape_text(self.captured_value)
        self.preview_label.set_markup(f"<span size='x-large' weight='bold'>{escaped}</span>")
        self.ok_button.set_sensitive(True)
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

        self.capture_btn = Gtk.Button(label="Capture KEY_*")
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
        self.show_all()


class _WheelModeDialog(Gtk.Dialog):
    def __init__(
        self,
        parent: Gtk.Window,
        title: str,
        raw_data: dict[str, Any],
        *,
        wheel_id: str = "wheel1",
        name: str = "",
        icon: str = "",
        css_class: str = "",
        cw: str = "",
        ccw: str = "",
    ) -> None:
        super().__init__(title=title, transient_for=parent, flags=0)
        self.set_default_size(520, 290)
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

        self.wheel_combo = Gtk.ComboBoxText.new_with_entry()
        for w in _collect_wheel_ids(raw_data):
            self.wheel_combo.append_text(w)
        self.wheel_combo.get_child().set_text(wheel_id)

        self.name_entry = Gtk.Entry(text=name)
        self.icon_entry = Gtk.Entry(text=icon)
        self.class_entry = Gtk.Entry(text=css_class)

        action_items = _collect_action_suggestions(raw_data)
        self.cw_selector = _SelectorBox(
            self,
            action_items,
            initial_text=cw,
            placeholder="ex: KEY_RIGHTBRACE | action:... | sh:...",
            allow_modifiers=True,
        )
        self.ccw_selector = _SelectorBox(
            self,
            action_items,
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
        self.show_all()


class ProfileEditorTab(Gtk.Box):
    """GTK3 tab for editing kamvas_daemon profiles, keys and wheel modes."""

    def __init__(self, daemon_config_path: Path, status_cb: Any) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.set_margin_top(8)
        self.set_margin_bottom(8)
        self.set_margin_start(8)
        self.set_margin_end(8)

        self.daemon_config_path = daemon_config_path
        self.status_cb = status_cb
        self.raw_data: dict[str, Any] = {}
        self.current_profile: str | None = None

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
        btn_save.get_style_context().add_class("kamvas-btn-primary")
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
        self.pack_start(paned, True, True, 0)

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
        btn_new_p.get_style_context().add_class("kamvas-btn-primary")
        btn_new_p.connect("clicked", self._on_add_profile)
        btn_del_p = Gtk.Button(label="- Delete")
        btn_del_p.get_style_context().add_class("kamvas-btn-danger")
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

        # Tablet Grab (Click Suppression & Pointer Scope)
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
        exp_grid.attach(self.exp_suppress_touch_chk, 0, 2, 2, 1)
        exp_grid.attach(self.exp_suppress_btn_chk, 2, 2, 1, 1)
        exp_grid.attach(self.exp_debug_chk, 3, 2, 1, 1)

        self.pack_start(exp_expander, False, False, 0)

    def reload_config(self) -> None:
        self.path_label.set_text(f"Daemon config: {self.daemon_config_path}")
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
        self._populate_experimental_grab()
        self._refresh_profiles_list()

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
        if "gesture_buttons" not in exp:
            exp["gesture_buttons"] = ["BTN_STYLUS"]
        exp["enabled"] = self.exp_enabled_chk.get_active()
        exp["pointer_scope"] = self.exp_scope_combo.get_active_id() or ""
        out_name = self.exp_output_entry.get_text().strip()
        if out_name:
            exp["tablet_output"] = out_name
        exp["freeze_cursor"] = self.exp_freeze_chk.get_active()
        exp["suppress_touch"] = self.exp_suppress_touch_chk.get_active()
        exp["suppress_gesture_button"] = self.exp_suppress_btn_chk.get_active()
        exp["debug_log"] = self.exp_debug_chk.get_active()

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
        dlg.destroy()
        if resp == Gtk.ResponseType.OK and name:
            wheels = self.raw_data["profiles"][self.current_profile].setdefault("wheels", {})
            wheels.setdefault(wid, []).append({
                "name": name,
                "icon": icon,
                "class": css,
                "cw": _parse_binding(cw),
                "ccw": _parse_binding(ccw),
            })
            self._populate_profile_details()

    def _on_edit_wheel(self, *_args: Any) -> None:
        if not self.current_profile:
            return
        model, it = self.wheels_tree.get_selection().get_selected()
        if it is None:
            return
        wid, idx = model[it][0], model[it][1]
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
        )
        resp = dlg.run()
        new_wid = dlg.wheel_combo.get_active_text().strip() or wid
        entry = {
            "name": dlg.name_entry.get_text().strip(),
            "icon": dlg.icon_entry.get_text().strip(),
            "class": dlg.class_entry.get_text().strip(),
            "cw": _parse_binding(dlg.cw_selector.get_text()),
            "ccw": _parse_binding(dlg.ccw_selector.get_text()),
        }
        dlg.destroy()
        if resp == Gtk.ResponseType.OK and entry["name"]:
            wheels = self.raw_data["profiles"][self.current_profile].setdefault("wheels", {})
            if new_wid == wid:
                wheels[wid][idx] = entry
            else:
                wheels[wid].pop(idx)
                wheels.setdefault(new_wid, []).append(entry)
            self._populate_profile_details()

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
