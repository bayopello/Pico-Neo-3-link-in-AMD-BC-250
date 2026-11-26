#!/usr/bin/env bash
# pico-identify.sh - recoge en un solo informe todo lo necesario para identificar el
# Pico Neo 3 Link en Linux: VID/PID, interfaces, endpoints, hidraw, report descriptor,
# mensajes del kernel, conectores DP/EDID y la GPU.
#
#   ./pico-identify.sh [informe.txt]
# No necesita root; si 'sudo -n' funciona anade lsusb -v completo y dmesg.
set -u
here=$(cd "$(dirname "$0")" && pwd)
out=${1:-pico-report-$(date +%Y%m%d-%H%M%S).txt}
py() { if [[ -f $here/$1 ]]; then python3 "$here/$1" "${@:2}"; else command "$1" "${@:2}"; fi; }

run() { printf '\n$ %s\n' "$*"; "$@" 2>&1; }
hexdump_file() { if command -v xxd >/dev/null; then xxd "$1"; else od -An -tx1 -v "$1"; fi; }

{
echo "# Pico Neo 3 Link - informe de identificacion $(date -Is)"
run uname -r
run sh -c '. /etc/os-release; echo "$PRETTY_NAME"'
run sh -c 'rpm-ostree status --booted 2>/dev/null | head -12'
run sh -c "lspci -nnk | grep -A3 -Ei 'vga|display|3d controller'"   # driver real de la BC-250
run sh -c 'cat /sys/kernel/security/lockdown 2>/dev/null || echo "(sin lockdown)"'

echo; echo "################ USB"
run lsusb
run lsusb -t
run lsusb -d 2d40:
run lsusb -v -d 2d40:                  # interfaces, clase, endpoints (parcial sin root)
if sudo -n true 2>/dev/null; then run sudo lsusb -v -d 2d40:; fi
run sh -c "usb-devices 2>/dev/null | awk -v RS= -v ORS='\n\n' '/Vendor=2d40/'"

echo; echo "################ hidraw"
found=0
for h in /sys/class/hidraw/hidraw*; do
    [[ -e $h/device/uevent ]] || continue
    grep -qi '2D40' "$h/device/uevent" || continue
    found=1
    n=/dev/$(basename "$h")
    run cat "$h/device/uevent"
    run udevadm info -q property -n "$n"
    run sh -c "udevadm info -a -n $n | grep -E 'KERNELS==|SUBSYSTEMS==|DRIVERS==|idVendor|idProduct|bInterface|bNumEndpoints|manufacturer|product' | head -40"
    run ls -l "$n"
    run getfacl -p "$n"
    echo; echo "report descriptor de $n:"; hexdump_file "$h/device/report_descriptor"
done
[[ $found == 1 ]] || echo "(ningun hidraw con VID 2d40: ¿visor encendido, USB del cable DP enchufado, modo DP?)"
run py pico_dp.py list -v

echo; echo "################ kernel"
run sh -c 'journalctl -k -b --no-pager 2>/dev/null | grep -iE "2d40|pico|hidraw|hid-generic|usb [0-9.-]+: (new|USB disconnect|Product:|Manufacturer:)|dsc|DP-[0-9]" | tail -80'
if sudo -n true 2>/dev/null; then run sh -c 'sudo dmesg | grep -iE "2d40|pico|hid|dsc|DP-[0-9]" | tail -60'; fi

echo; echo "################ DisplayPort / EDID"
for c in /sys/class/drm/card*-*; do
    [[ -e $c/status ]] || continue
    printf '%s: %s\n' "$(basename "$c")" "$(cat "$c/status")"
done
run py pico_dp.py drm --all
for e in /sys/class/drm/card*-DP-*/edid; do
    [[ -s $e ]] || continue
    run py pico_edid.py info "$e"
    command -v edid-decode >/dev/null && run edid-decode "$e"
done
} | tee "$out"
echo
echo "informe guardado en: $out"
