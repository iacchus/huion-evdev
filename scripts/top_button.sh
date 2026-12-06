#!/bin/bash
# Auto-detect qdbus6 or qdbus
QDBUS=$(command -v qdbus6 || command -v qdbus)

# Trigger Krita's "Mirror View" (M) directly via D-Bus
$QDBUS org.kde.krita /krita/MainWindow_1 org.kde.KMainWindow.activateAction "mirror_canvas"

# Other useful D-Bus action names you can swap in:
# "view_show_canvas_only"  -> Toggle Canvas-Only Mode (Tab)
# "erase_action"           -> Toggle Eraser Mode (E)
# "reset_canvas_rotation"  -> Reset Canvas Rotation (5)
# "deselect"               -> Deselect (Ctrl+Shift+A)
# "krita_filter_invert"    -> Invert Colors (Ctrl+I)

notify-send "top button pressed" "top button"
