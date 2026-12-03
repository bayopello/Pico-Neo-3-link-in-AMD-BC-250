#!/usr/bin/env bash
# install.sh - instalador completo de Pico Neo 3 VR por DisplayPort (Bazzite / AMD BC-250).
#
#   ./install.sh                comprueba dependencias e instala todo (pide la contrasena de sudo)
#   ./install.sh --comprobar    solo comprueba dependencias, no instala nada
#   ./install.sh --desinstalar  quita todo lo instalado
#
# Ver README.md para los pasos y las dependencias.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
STEAMVR="${STEAMVR:-$HOME/.local/share/Steam/steamapps/common/SteamVR}"
fatal=0

ok()   { printf '  \033[32mOK\033[0m %s\n' "$*"; }
warn() { printf '  \033[33m!!\033[0m %s\n' "$*"; }
bad()  { printf '  \033[31mXX\033[0m %s\n' "$*"; fatal=1; }
need() { if command -v "$1" >/dev/null; then ok "$1"; else bad "falta '$1' -> $2"; fi; }
want() { if command -v "$1" >/dev/null; then ok "$1"; else warn "falta '$1' (opcional) -> $2"; fi; }

if [[ ${1:-} == --desinstalar ]]; then
    "$here/linux/instalar-pico-vr.sh" --desinstalar || true
    STEAMVR="$STEAMVR" "$here/steamvr/install.sh" --remove || true
    "$here/linux/install.sh" --uninstall || true
    read -rp "Borrar tambien el EDID /etc/pico-dp? [s/N] " r
    [[ $r == [sS] ]] && sudo rm -rf /etc/pico-dp
    echo "Desinstalado."
    exit 0
fi

echo "== Comprobando dependencias"
need python3 "viene con Bazzite"
need g++ "rpm-ostree install gcc-c++ y reinicia"
need xrandr "rpm-ostree install xrandr"
if python3 -c "import PyQt6.QtWidgets" 2>/dev/null; then ok "PyQt6"; else bad "falta PyQt6 -> rpm-ostree install python3-pyqt6 y reinicia"; fi
want wmctrl "rpm-ostree install wmctrl (cierra la ventana de Steam al entrar en VR)"
want notify-send "rpm-ostree install libnotify (avisos)"
want paplay "rpm-ostree install pulseaudio-utils (sonidos de aviso)"
want pactl "rpm-ostree install pulseaudio-utils (audio del visor por defecto)"

if lspci -nn 2>/dev/null | grep -qi '1002:13fe'; then ok "GPU AMD BC-250 (Cyan Skillfish 1002:13fe)"
elif lsmod | grep -q '^amdgpu'; then warn "no es una BC-250: probado solo en la BC-250 (amdgpu sí está)"
else bad "no hay GPU amdgpu"; fi

if [[ ${XDG_SESSION_TYPE:-} == x11 ]]; then ok "sesion X11"
else warn "la sesion es '${XDG_SESSION_TYPE:-?}': hace falta Plasma X11 (rpm-ostree install plasma-workspace-x11, y elegir 'Plasma (X11)' al iniciar sesion)"; fi

if [[ -x $STEAMVR/bin/vrpathreg.sh ]]; then ok "SteamVR en $STEAMVR"
elif [[ -d $HOME/.var/app/com.valvesoftware.Steam ]]; then bad "Steam en Flatpak no esta soportado: usa el Steam nativo de Bazzite"
else bad "no encuentro SteamVR: instalalo desde Steam y abrelo una vez (o define STEAMVR=/ruta/a/SteamVR)"; fi

lock=$(cat /sys/kernel/security/lockdown 2>/dev/null || echo "[none]")
if [[ $lock == *"[none]"* ]]; then ok "kernel sin lockdown (el EDID se puede cargar por debugfs)"
else bad "kernel lockdown $lock (Secure Boot): desactiva Secure Boot en la BIOS"; fi

if grep -q 'amdgpu.lockup_timeout' /proc/cmdline; then ok "amdgpu.lockup_timeout en la linea del kernel"
else warn "recomendado: rpm-ostree kargs --append=amdgpu.lockup_timeout=30000 (evita cuelgues de la GPU en juegos pesados)"; fi

if (( fatal )); then
    echo; echo "Faltan dependencias obligatorias (XX). Instalalas y vuelve a ejecutar ./install.sh"; exit 1
fi
[[ ${1:-} == --comprobar ]] && { echo; echo "Todo listo para instalar."; exit 0; }

echo; echo "== 1/4 Herramientas del visor, reglas udev y EDID (sudo)"
"$here/linux/install.sh" --edid

echo; echo "== 2/4 EDID del visor -> /etc/pico-dp/pico-hmd.edid"
if [[ -f /etc/pico-dp/pico-hmd.edid ]] && ! cmp -s "$here/edid/pico-hmd.edid" /etc/pico-dp/pico-hmd.edid; then
    sudo cp /etc/pico-dp/pico-hmd.edid /etc/pico-dp/pico-hmd.edid.bak
    echo "  (el anterior queda en /etc/pico-dp/pico-hmd.edid.bak)"
fi
sudo install -Dm644 "$here/edid/pico-hmd.edid" /etc/pico-dp/pico-hmd.edid

echo; echo "== 3/4 Driver de SteamVR (picodp)"
STEAMVR="$STEAMVR" "$here/steamvr/install.sh"

echo; echo "== 4/4 Aplicacion 'Pico VR' y modo enchufar y jugar"
"$here/linux/instalar-pico-vr.sh"

cat <<'EOF'

Instalacion terminada.
  - Abre "Pico VR" desde el menu de aplicaciones o el escritorio.
  - Si el visor ya estaba enchufado, desenchufalo y vuelve a enchufarlo (DP primero, luego USB).
  - Primera vez: en el visor, abre PICO Link y elige el modo DP (cable).
EOF
