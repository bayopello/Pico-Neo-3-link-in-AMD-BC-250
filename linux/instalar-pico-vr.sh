#!/usr/bin/env bash
# instalar-pico-vr.sh - instala el modo "enchufar y jugar" del Pico Neo 3 (no necesita sudo).
#
#   ./instalar-pico-vr.sh              instala/actualiza y lo deja activo en cada inicio de sesion
#   ./instalar-pico-vr.sh --desinstalar
#
# Requisitos ya instalados antes (install.sh --edid): EDID del visor y servicio de handshake.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
app="$HOME/.local/share/pico-dp/app"
unit="$HOME/.config/systemd/user"
apps="$HOME/.local/share/applications"
desk=$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Escritorio")

if [[ ${1:-} == --desinstalar ]]; then
    systemctl --user disable --now picovr-auto.service 2>/dev/null || true
    rm -rf "$app" "$unit/picovr-auto.service" "$apps/pico-vr.desktop" "$desk/pico-vr.desktop"
    systemctl --user daemon-reload
    echo "Pico VR desinstalado."
    exit 0
fi

mkdir -p "$app" "$unit" "$apps"
for f in picovr.py picovr_auto.py picovr_app.py pico-vr.sh; do
    install -m755 "$here/$f" "$app/$f"
done
install -m644 "$here/picovr-auto.service" "$unit/picovr-auto.service"

cat > "$apps/pico-vr.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Pico VR
GenericName=Pico Neo 3 por DP
Comment=Enchufa el Pico y juega: SteamVR arranca y se cierra solo
Exec=$app/pico-vr.sh
Icon=audio-headset
Terminal=false
Categories=Game;
EOF
install -m755 "$apps/pico-vr.desktop" "$desk/pico-vr.desktop"
gio set "$desk/pico-vr.desktop" metadata::trusted true 2>/dev/null || true

systemctl --user daemon-reload
systemctl --user enable --now picovr-auto.service
systemctl --user restart picovr-auto.service
echo "Listo: 'Pico VR' esta en el menu y en el escritorio; el servicio automatico esta activo."
