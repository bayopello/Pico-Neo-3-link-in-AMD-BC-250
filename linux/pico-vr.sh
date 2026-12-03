#!/usr/bin/env bash
# Pico VR: abre la ventana de control del PICO Neo 3 por DP (y arranca el servicio si estaba parado).
app="$HOME/.local/share/pico-dp/app"
systemctl --user is-active --quiet picovr-auto.service || systemctl --user start picovr-auto.service
exec /usr/bin/python3 "$app/picovr_app.py" "$@"
