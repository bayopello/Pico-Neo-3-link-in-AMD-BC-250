#!/usr/bin/env bash
# Carga pico-hmd-hsync8.edid (hsync 8 + Microsoft HMD VSDB = non-desktop) en DP-1,
# fuerza re-deteccion y guarda todo en resultados/host-hmd-hsync8.txt.
# Ejecutar en el HOST (no en el toolbox):  sudo -v && ./resultados/probar-hmd.sh
cd "$(dirname "$0")/.." || exit 1
OUT=resultados/host-hmd-hsync8.txt
D=/sys/kernel/debug/dri/1/DP-1
C=/sys/class/drm/card1-DP-1
sudo -v || exit 1
{
echo "# $(date -Is)"
echo '$ esperando visor en DP-1 (max 60 s)'
for i in $(seq 60); do [[ $(cat $C/status) == connected ]] && break; sleep 1; done
cat $C/status
echo '$ override'
sudo python3 linux/pico_edid.py override --connector card1-DP-1 --edid resultados/pico-hmd-hsync8.edid; echo "EXIT=$?"
echo 0x16 | sudo tee /sys/module/drm/parameters/debug >/dev/null
echo '$ trigger_hotplug'; echo 1 | sudo tee $D/trigger_hotplug; sleep 4
echo 0 | sudo tee /sys/module/drm/parameters/debug >/dev/null
echo '$ modes';   cat $C/modes
echo '$ enabled'; cat $C/enabled
echo '$ edid size / bytes 144-146'; stat -c %s $C/edid; od -An -tx1 -j144 -N3 $C/edid
echo '$ pico_edid info (conector)'; python3 linux/pico_edid.py info $C/edid
echo '$ xrandr --prop (DP-1)'; xrandr --prop 2>&1 | sed -n '/^DP-1 /,/^DP-2 /p' | grep -vE '^\s+[0-9]+x[0-9]+ ' | head -40
echo '$ xrandr --query (cabecera)'; xrandr --query 2>&1 | grep -E 'Screen|connected'
echo '$ dmesg'; sudo dmesg | tail -300 | grep -iE 'non.?desktop|DP-1.*(Probed|Pruned|Rejected|EDID changed)|Probed mode|validation|detect_link'
} > "$OUT" 2>&1
echo "hecho -> $OUT"
