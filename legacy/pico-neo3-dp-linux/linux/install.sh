#!/usr/bin/env bash
# install.sh - instala las herramientas del Pico Neo 3 Link en Bazzite (sin rpm-ostree:
# todo va a $HOME, /etc y /usr/local, que son escribibles en sistemas ostree).
#
#   ./install.sh               ~/.local/bin + systemd --user + regla udev (pide sudo)
#   ./install.sh --edid        ademas: override EDID HMD automatico (root)
#   ./install.sh --vmon        ademas: monitor virtual 1920x1080 en DP-2 al arrancar (root)
#   ./install.sh --uninstall
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
bin="$HOME/.local/bin"
unit="$HOME/.config/systemd/user"
conf="$HOME/.config/pico-dp"

if [[ ${1:-} == --uninstall ]]; then
    rm -f "$bin/pico_dp.py" "$bin/pico_edid.py" "$unit/pico-dp-handshake@.service"
    systemctl --user daemon-reload || true
    sudo rm -f /etc/udev/rules.d/70-pico-neo3-dp.rules /etc/udev/rules.d/71-pico-neo3-dp-edid.rules \
        /etc/systemd/system/pico-edid-override@.service /usr/local/bin/pico_dp.py /usr/local/bin/pico_edid.py \
        /etc/systemd/system/pico-virtual-monitor.service /usr/local/bin/pico_vmon.py /etc/sudoers.d/pico-vmon
    sudo systemctl daemon-reload
    sudo udevadm control --reload-rules
    echo "desinstalado (se conservan $conf y /etc/pico-dp)"
    exit 0
fi

command -v python3 >/dev/null || { echo "falta python3"; exit 1; }

install -Dm755 "$here/pico_dp.py" "$bin/pico_dp.py"
install -Dm755 "$here/pico_edid.py" "$bin/pico_edid.py"
install -Dm644 "$here/pico-dp-handshake@.service" "$unit/pico-dp-handshake@.service"
mkdir -p "$conf" "$HOME/.local/state/pico-dp"
if [[ ! -f $conf/pico-dp.conf ]]; then
    cat > "$conf/pico-dp.conf" <<'EOF'
# Frecuencia que se pide al visor al conectarlo:
#   72 = sin DSC (empieza aqui en la BC-250)   90 = PICO Link dice que requiere DSC   0 = no pedir
PICO_DP_RATE=72
# 1 = tras el chaperone enviar 'request sensor' (arranca las poses, como driver_pico.dll); 0 = no
PICO_DP_SENSOR=1
EOF
fi
systemctl --user daemon-reload

echo "instalando la regla udev en /etc/udev/rules.d (sudo)..."
sudo install -Dm644 "$here/70-pico-neo3-dp.rules" /etc/udev/rules.d/70-pico-neo3-dp.rules

if [[ " $* " == *" --edid "* ]]; then
    sudo install -Dm755 "$here/pico_dp.py" /usr/local/bin/pico_dp.py
    sudo install -Dm755 "$here/pico_edid.py" /usr/local/bin/pico_edid.py
    sudo install -Dm644 "$here/pico-edid-override@.service" /etc/systemd/system/pico-edid-override@.service
    sudo install -Dm644 "$here/71-pico-neo3-dp-edid.rules" /etc/udev/rules.d/71-pico-neo3-dp-edid.rules
    sudo systemctl daemon-reload
    if [[ ! -f /etc/pico-dp/pico-hmd.edid ]]; then
        echo "AVISO: falta /etc/pico-dp/pico-hmd.edid. Con el visor en modo DP conectado:"
        echo "  pico_edid.py extract --connector card1-DP-1 pico-orig.edid"
        echo "  pico_edid.py make-hmd pico-orig.edid pico-hmd.edid    # incluye hsync>=8 para la BC-250"
        echo "  sudo install -Dm644 pico-hmd.edid /etc/pico-dp/pico-hmd.edid"
    fi
    if grep -qE '\[(integrity|confidentiality)\]' /sys/kernel/security/lockdown 2>/dev/null; then
        echo "AVISO: kernel lockdown activo (Secure Boot): el override por debugfs no funcionara."
    fi
fi

if [[ " $* " == *" --vmon "* ]]; then
    sudo install -Dm755 "$here/pico_vmon.py" /usr/local/bin/pico_vmon.py
    sudo install -Dm644 "$here/pico-virtual-monitor.service" /etc/systemd/system/pico-virtual-monitor.service
    sudo systemctl daemon-reload
    sudo systemctl enable --now pico-virtual-monitor.service
    # picovr.py apaga DP-2 durante el VR (si no, el visor se queda en negro) y lo reenciende al salir:
    # permiso sin contrasena SOLO para "pico_vmon.py on" y "pico_vmon.py off".
    tmp=$(mktemp)
    printf '%s ALL=(root) NOPASSWD: /usr/local/bin/pico_vmon.py on, /usr/local/bin/pico_vmon.py off\n' "$USER" > "$tmp"
    if sudo visudo -cf "$tmp" >/dev/null; then
        sudo install -Dm440 "$tmp" /etc/sudoers.d/pico-vmon
    else
        echo "AVISO: regla sudoers invalida, no instalada"
    fi
    rm -f "$tmp"
    /usr/local/bin/pico_vmon.py status
fi

sudo udevadm control --reload-rules
sudo udevadm trigger --action=change --subsystem-match=hidraw
sudo udevadm trigger --action=change --subsystem-match=usb --attr-match=idVendor=2d40 || true

case ":$PATH:" in *":$bin:"*) ;; *) echo "nota: anade $bin a tu PATH";; esac
echo
echo "Listo. Con el visor conectado y la app PICO Link del visor en modo DP:"
echo "  pico_dp.py list"
echo "  pico_dp.py handshake          (o deja que lo haga udev al enchufar)"
echo "  journalctl --user -u 'pico-dp-handshake@*' -e"
