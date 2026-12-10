#!/usr/bin/env python3
from __future__ import annotations

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gtk  # noqa: E402

# Minimal, theme-agnostic CSS that respects the user's native GTK3 theme
# while providing clean spacing, cards, badges, and status indicators.
APP_CSS = b"""
.kamvas-card {
    background-color: alpha(@theme_fg_color, 0.03);
    border: 1px solid alpha(@theme_fg_color, 0.14);
    border-radius: 6px;
    padding: 12px;
}

.kamvas-section-title {
    font-weight: 700;
    font-size: 11px;
    letter-spacing: 0.5px;
    opacity: 0.78;
}

list.kamvas-sidebar-list {
    background-color: transparent;
    padding: 4px;
}

list.kamvas-sidebar-list > row {
    border-radius: 5px;
    margin: 1px 2px;
    padding: 2px 4px;
}

.kamvas-badge {
    background-color: alpha(@theme_fg_color, 0.12);
    border-radius: 10px;
    padding: 1px 7px;
    font-size: 11px;
    font-weight: 600;
}

.kamvas-status-bar {
    border-top: 1px solid alpha(@theme_fg_color, 0.12);
    padding-top: 6px;
}

.kamvas-status-ok {
    color: #16a34a;
    font-weight: 600;
    font-size: 12px;
}

.kamvas-status-off {
    color: #dc2626;
    font-weight: 600;
    font-size: 12px;
}

.kamvas-armed-banner {
    background-color: alpha(#0284c7, 0.14);
    border: 1px solid alpha(#0284c7, 0.45);
    border-radius: 6px;
    padding: 6px 10px;
    font-weight: 600;
}

.kamvas-warn-banner {
    background-color: alpha(#d97706, 0.14);
    border: 1px solid alpha(#d97706, 0.45);
    border-radius: 6px;
    padding: 6px 10px;
}
"""


def _on_blocked_widget_scroll(widget: Gtk.Widget, event: Gdk.EventScroll) -> bool:
    """Block scroll-wheel value changes while still scrolling any ancestor ScrolledWindow."""
    parent = widget.get_parent()
    while parent is not None:
        if isinstance(parent, Gtk.ScrolledWindow):
            vadj = parent.get_vadjustment()
            if vadj is not None:
                step = vadj.get_step_increment() or 30.0
                upper = max(vadj.get_lower(), vadj.get_upper() - vadj.get_page_size())
                if event.direction == Gdk.ScrollDirection.UP:
                    vadj.set_value(max(vadj.get_lower(), vadj.get_value() - step))
                elif event.direction == Gdk.ScrollDirection.DOWN:
                    vadj.set_value(min(upper, vadj.get_value() + step))
                elif event.direction == Gdk.ScrollDirection.SMOOTH:
                    ok, _dx, dy = event.get_scroll_deltas()
                    if ok and dy:
                        vadj.set_value(max(vadj.get_lower(), min(upper, vadj.get_value() + dy * step)))
            return True
        parent = parent.get_parent()
    return True


def disable_scroll_value_change(root: Gtk.Widget) -> None:
    """Recursively prevent mouse-wheel scrolling from changing SpinButton/ComboBox/Scale values."""
    if isinstance(root, (Gtk.SpinButton, Gtk.ComboBox, Gtk.Scale)):
        if not getattr(root, "_kamvas_scroll_blocked", False):
            root.connect("scroll-event", _on_blocked_widget_scroll)
            root._kamvas_scroll_blocked = True  # type: ignore[attr-defined]
    if isinstance(root, Gtk.Container):
        for child in root.get_children():
            disable_scroll_value_change(child)


def apply_kamvas_theme() -> None:
    """Install lightweight layout/semantic CSS without overriding the system GTK theme."""
    screen = Gdk.Screen.get_default()
    if screen is None:
        return
    provider = Gtk.CssProvider()
    provider.load_from_data(APP_CSS)
    Gtk.StyleContext.add_provider_for_screen(
        screen,
        provider,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
    )
