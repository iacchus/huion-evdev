#!/usr/bin/env bash

CMD_PIPE="/tmp/tablet_binder_cmd"

# Garante que não existam duas instâncias rodando ao recarregar o Sway
for pid in $(pgrep -f "sway_tablet_autoswitch.sh"); do
    [ "$pid" != "$$" ] && kill "$pid" 2>/dev/null
done

# Escuta eventos de foco de janela do Sway em tempo real
swaymsg -t subscribe -m '["window"]' | jq --unbuffered -r '
    select(.change == "focus") |
    (.container.app_id // .container.window_properties.class // "")
' | while IFS= read -r app_id; do
    [ -p "$CMD_PIPE" ] || continue

    case "${app_id,,}" in
        *krita*)
            echo "set_profile:Krita" > "$CMD_PIPE"
            ;;
        *)
            echo "set_profile:Desktop" > "$CMD_PIPE"
            ;;
    esac
done
