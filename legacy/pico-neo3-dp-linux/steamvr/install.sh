#!/bin/bash
# Compila e instala el driver en ~/.local/share/pico-dp/steamvr/picodp y lo registra en SteamVR.
#   ./install.sh            instalar / actualizar
#   ./install.sh --remove   quitar el registro
set -euo pipefail
cd "$(dirname "$0")"
DEST="$HOME/.local/share/pico-dp/steamvr/picodp"
VR="${STEAMVR:-$HOME/.local/share/Steam/steamapps/common/SteamVR}"
REG="$VR/bin/vrpathreg.sh"
[ -x "$REG" ] || { echo "no encuentro $REG (define STEAMVR=/ruta/a/SteamVR)"; exit 1; }
if [ "${1:-}" = "--remove" ]; then
    "$REG" removedriver "$DEST" || true
    echo "driver quitado del registro (los ficheros siguen en $DEST)"; exit 0
fi
./build.sh
mkdir -p "$DEST"
cp -r picodp/. "$DEST/"
"$REG" adddriver "$DEST"
"$REG" show | sed -n '/External Drivers/,$p'
echo "OK: instalado en $DEST"
