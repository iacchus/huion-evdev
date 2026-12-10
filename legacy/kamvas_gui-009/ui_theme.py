#!/usr/bin/env python3
from __future__ import annotations

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gtk  # noqa: E402

APP_CSS = b"""
window.kamvas-window,
dialog {
    background-color: #1e1e2e;
    color: #cdd6f4;
}

headerbar {
    background-color: #181825;
    background-image: none;
    border-bottom: 1px solid #313244;
    color: #cdd6f4;
    padding: 4px 10px;
}

headerbar .title {
    font-weight: 700;
    color: #f5f7ff;
}

headerbar .subtitle {
    color: #9399b2;
    font-size: 11px;
}

notebook > header {
    background-color: #181825;
    border-bottom: 1px solid #313244;
    padding: 0 8px;
}

notebook > header tab {
    background-color: transparent;
    color: #9399b2;
    border: none;
    border-bottom: 2px solid transparent;
    padding: 8px 16px;
    font-weight: 600;
}

notebook > header tab:hover {
    color: #cdd6f4;
}

notebook > header tab:checked {
    color: #38bdf8;
    border-bottom: 2px solid #38bdf8;
}

notebook > stack {
    background-color: #1e1e2e;
}

.kamvas-card {
    background-color: #181825;
    border: 1px solid #313244;
    border-radius: 8px;
    padding: 12px;
}

.kamvas-section-title {
    color: #38bdf8;
    font-weight: 700;
    font-size: 12px;
    letter-spacing: 0.4px;
}

.kamvas-sidebar {
    background-color: #181825;
    border: 1px solid #313244;
    border-radius: 8px;
}

list.kamvas-sidebar-list {
    background-color: transparent;
    padding: 4px;
}

list.kamvas-sidebar-list > row {
    border-radius: 6px;
    margin: 2px 2px;
    padding: 2px 4px;
    color: #bac2de;
}

list.kamvas-sidebar-list > row:hover {
    background-color: #24273a;
}

list.kamvas-sidebar-list > row:selected {
    background-color: rgba(23, 147, 209, 0.25);
    border: 1px solid rgba(56, 189, 248, 0.45);
    color: #ffffff;
}

.kamvas-badge {
    background-color: #313244;
    color: #cdd6f4;
    border-radius: 10px;
    padding: 1px 7px;
    font-size: 11px;
    font-weight: 600;
}

treeview.view {
    background-color: #181825;
    color: #cdd6f4;
    border: 1px solid #313244;
}

treeview.view:selected {
    background-color: rgba(23, 147, 209, 0.30);
    color: #ffffff;
}

treeview.view header button {
    background-color: #202233;
    background-image: none;
    color: #a6adc8;
    border: none;
    border-bottom: 1px solid #313244;
    border-right: 1px solid #26283b;
    font-weight: 600;
    padding: 6px 8px;
}

scrolledwindow {
    border: 1px solid #313244;
    border-radius: 8px;
    background-color: #181825;
}

entry,
spinbutton {
    background-color: #181825;
    color: #cdd6f4;
    border: 1px solid #3b3e54;
    border-radius: 6px;
    padding: 5px 8px;
}

entry:focus,
spinbutton:focus {
    border-color: #38bdf8;
}

button {
    background-color: #26283b;
    background-image: none;
    color: #cdd6f4;
    border: 1px solid #3b3e54;
    border-radius: 6px;
    padding: 5px 11px;
    font-weight: 500;
}

button:hover {
    background-color: #31344d;
    border-color: #585b70;
}

button:disabled {
    opacity: 0.45;
}

button.kamvas-btn-primary {
    background-color: #1793d1;
    color: #ffffff;
    border: 1px solid #38bdf8;
    font-weight: 600;
}

button.kamvas-btn-primary:hover {
    background-color: #1ea4e8;
}

button.kamvas-btn-danger {
    background-color: #342029;
    color: #f38ba8;
    border: 1px solid #6b3546;
}

button.kamvas-btn-danger:hover {
    background-color: #492836;
}

.kamvas-status-bar {
    background-color: #181825;
    border: 1px solid #313244;
    border-radius: 6px;
    padding: 4px 10px;
}

.kamvas-status-ok {
    color: #a6e3a1;
    font-weight: 600;
    font-size: 12px;
}

.kamvas-status-off {
    color: #f38ba8;
    font-weight: 600;
    font-size: 12px;
}

.kamvas-armed-banner {
    background-color: #133046;
    border: 1px solid #38bdf8;
    border-radius: 6px;
    padding: 6px 10px;
    color: #e0f2fe;
    font-weight: 600;
}

.kamvas-warn-banner {
    background-color: #382817;
    border: 1px solid #fab387;
    border-radius: 6px;
    padding: 6px 10px;
    color: #fde68a;
}

.dim-label {
    color: #9399b2;
}
"""


def apply_kamvas_theme() -> None:
    """Install the dark slate + Arch/Kamvas cyan GTK3 CSS theme."""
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
