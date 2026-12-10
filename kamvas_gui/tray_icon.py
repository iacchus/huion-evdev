#!/usr/bin/env python3
"""System tray (StatusNotifierItem) support for kamvas_gui.

Uses AyatanaAppIndicator3 / AppIndicator3 when available, and falls back to
a zero-dependency pure Gio.DBus StatusNotifierItem implementation for Waybar/Sway.
"""
from __future__ import annotations

from typing import Callable

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gio, GLib, Gtk  # noqa: E402

_SNI_XML = """
<node>
  <interface name="org.kde.StatusNotifierItem">
    <method name="Activate">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="SecondaryActivate">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="Scroll">
      <arg name="delta" type="i" direction="in"/>
      <arg name="orientation" type="s" direction="in"/>
    </method>
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <signal name="NewTitle"/>
    <signal name="NewIcon"/>
    <signal name="NewStatus">
      <arg name="status" type="s"/>
    </signal>
  </interface>
</node>
"""


def _try_load_appindicator():
    for mod_name in ("AyatanaAppIndicator3", "AppIndicator3"):
        try:
            gi.require_version(mod_name, "0.1")
            mod = __import__(f"gi.repository.{mod_name}", fromlist=[mod_name])
            return mod
        except (ValueError, ImportError):
            continue
    return None


class KamvasTrayIcon:
    """Tray icon controller with AyatanaAppIndicator3 + Gio.DBus SNI fallback."""

    def __init__(
        self,
        *,
        on_toggle: Callable[[], None],
        on_quit: Callable[[], None],
        icon_name: str = "input-tablet",
        title: str = "Kamvas Stroke Manager",
    ) -> None:
        self._on_toggle = on_toggle
        self._on_quit = on_quit
        self._icon_name = icon_name
        self._title = title
        self._indicator = None
        self._menu: Gtk.Menu | None = None
        self._bus_id: int = 0
        self._reg_id: int = 0
        self._dbus_conn: Gio.DBusConnection | None = None
        self.active = False

        appind = _try_load_appindicator()
        if appind is not None:
            self._init_appindicator(appind)
        else:
            self._init_dbus_sni()

    def _init_appindicator(self, appind) -> None:
        ind = appind.Indicator.new(
            "kamvas-gui",
            self._icon_name,
            appind.IndicatorCategory.APPLICATION_STATUS,
        )
        ind.set_status(appind.IndicatorStatus.ACTIVE)
        ind.set_title(self._title)

        menu = Gtk.Menu()
        toggle_item = Gtk.MenuItem(label="Show / Hide")
        toggle_item.connect("activate", lambda *_: self._on_toggle())
        menu.append(toggle_item)

        menu.append(Gtk.SeparatorMenuItem())

        quit_item = Gtk.MenuItem(label="Quit")
        quit_item.connect("activate", lambda *_: self._on_quit())
        menu.append(quit_item)

        menu.show_all()
        ind.set_menu(menu)
        self._indicator = ind
        self._menu = menu
        self.active = True

    def _init_dbus_sni(self) -> None:
        try:
            node_info = Gio.DBusNodeInfo.new_for_xml(_SNI_XML)
            iface_info = node_info.lookup_interface("org.kde.StatusNotifierItem")
            self._bus_id = Gio.bus_own_name(
                Gio.BusType.SESSION,
                "org.kde.StatusNotifierItem-kamvas-gui",
                Gio.BusNameOwnerFlags.NONE,
                lambda conn, _name: self._on_bus_acquired(conn, iface_info),
                None,
                None,
            )
            self.active = self._bus_id != 0
        except Exception as exc:
            print(f"[WARN] Tray icon disabled: {exc}")
            self.active = False

    def _on_bus_acquired(self, conn: Gio.DBusConnection, iface_info: Gio.DBusInterfaceInfo) -> None:
        self._dbus_conn = conn
        self._reg_id = conn.register_object(
            "/StatusNotifierItem",
            iface_info,
            self._handle_method_call,
            self._handle_get_property,
            None,
        )
        try:
            conn.call(
                "org.kde.StatusNotifierWatcher",
                "/StatusNotifierWatcher",
                "org.kde.StatusNotifierWatcher",
                "RegisterStatusNotifierItem",
                GLib.Variant("(s)", ("org.kde.StatusNotifierItem-kamvas-gui",)),
                None,
                Gio.DBusCallFlags.NONE,
                -1,
                None,
                None,
            )
        except Exception as exc:
            print(f"[WARN] StatusNotifierWatcher registration failed: {exc}")

    def _handle_method_call(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _object_path: str,
        _interface_name: str,
        method_name: str,
        _parameters: GLib.Variant,
        invocation: Gio.DBusMethodInvocation,
    ) -> None:
        if method_name in ("Activate", "SecondaryActivate"):
            GLib.idle_add(self._on_toggle)
        invocation.return_value(None)

    def _handle_get_property(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _object_path: str,
        _interface_name: str,
        property_name: str,
    ) -> GLib.Variant | None:
        props = {
            "Category": GLib.Variant("s", "ApplicationStatus"),
            "Id": GLib.Variant("s", "kamvas-gui"),
            "Title": GLib.Variant("s", self._title),
            "Status": GLib.Variant("s", "Active"),
            "IconName": GLib.Variant("s", self._icon_name),
            "ItemIsMenu": GLib.Variant("b", False),
        }
        return props.get(property_name)

    def cleanup(self) -> None:
        if self._dbus_conn is not None and self._reg_id:
            try:
                self._dbus_conn.unregister_object(self._reg_id)
            except Exception:
                pass
            self._reg_id = 0
        if self._bus_id:
            try:
                Gio.bus_unown_name(self._bus_id)
            except Exception:
                pass
            self._bus_id = 0
