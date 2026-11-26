#!/usr/bin/env bash
# analyze_pcap.sh - extrae de una captura USBPcap (Windows) o usbmon (Linux) el dialogo
# con el Pico Neo 3 Link (VID 2d40) y lo resume con pcap_to_replay.py.
#
#   analyze_pcap.sh usbpcap1.pcap [--markers markers.csv] [--out DIR]
#
# Salida en DIR (defecto: <pcap>_analisis/):
#   dispositivos.tsv      bus/direccion/PID de cada dispositivo 2d40 visto
#   descriptores.txt      descriptores de dispositivo/config/interfaz/endpoint/HID (tshark -V)
#   transferencias.tsv    todas las transferencias con datos de esos dispositivos
#   timeline.tsv, out_reports.json, resumen.txt   (de pcap_to_replay.py)
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
pcap="" markers="" out=""
while [[ $# -gt 0 ]]; do
    case $1 in
        --markers) markers=$2; shift 2 ;;
        --out) out=$2; shift 2 ;;
        -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
        *) pcap=$1; shift ;;
    esac
done
[[ -f $pcap ]] || { echo "uso: $0 captura.pcap [--markers markers.csv] [--out DIR]"; exit 1; }
out=${out:-${pcap%.*}_analisis}
mkdir -p "$out"

# --- tshark: nativo, Homebrew (incluido en Bazzite), Flatpak o distrobox
if command -v tshark >/dev/null; then
    TS=(tshark)
elif command -v flatpak >/dev/null && flatpak info org.wireshark.Wireshark >/dev/null 2>&1; then
    TS=(flatpak run --filesystem=host --command=tshark org.wireshark.Wireshark)
else
    cat <<'EOF'
No encuentro tshark. En Bazzite cualquiera de estas opciones sirve (ninguna toca el sistema base):
  brew install wireshark                              # Homebrew viene con Bazzite
  flatpak install flathub org.wireshark.Wireshark     # luego este script usa el flatpak
  distrobox create -n re -i fedora:latest && distrobox enter re -- sudo dnf -y install wireshark-cli
EOF
    exit 1
fi
echo "tshark: ${TS[*]}"

# --- campos disponibles en ESTA version de tshark (los nombres cambian entre versiones)
fields_file=$(mktemp)
trap 'rm -f "$fields_file"' EXIT
"${TS[@]}" -G fields 2>/dev/null | awk -F'\t' '$1=="F"{print $3}' > "$fields_file"
have() { grep -qxF "$1" "$fields_file"; }

# --- 1. dispositivos 2d40 (necesita los descriptores: re-enchufar durante la captura)
"${TS[@]}" -r "$pcap" -Y 'usb.idVendor == 0x2d40' -T fields -e usb.bus_id -e usb.device_address -e usb.idProduct \
    2>/dev/null | sort -u > "$out/dispositivos.tsv" || true
filter=""
while IFS=$'\t' read -r bus addr pid; do
    [[ -n $addr ]] || continue
    echo "  dispositivo PICO: bus $bus direccion $addr PID ${pid:-?}"
    filter+="${filter:+ || }(usb.bus_id == $bus && usb.device_address == $addr)"
done < "$out/dispositivos.tsv"
if [[ -z $filter ]]; then
    echo "  aviso: no hay descriptores con VID 2d40 en la captura (¿no re-enchufaste el visor?)."
    echo "  Uso heuristica: todas las transferencias de 64 bytes; pcap_to_replay.py buscara el 0xAA."
    filter="usb.data_len == 64"
fi

# --- 2. descriptores en claro
desc="($filter) && (usb.bDescriptorType"
have usbhid.item && desc+=" || usbhid.item"
have usb.bInterfaceClass && desc+=" || usb.bInterfaceClass"
desc+=")"
"${TS[@]}" -r "$pcap" -Y "$desc" -V > "$out/descriptores.txt" 2>/dev/null || true
echo "  descriptores -> $out/descriptores.txt ($(wc -l < "$out/descriptores.txt") lineas)"

# --- 3. transferencias con datos -> TSV
want=(frame.number frame.time_epoch usb.src usb.dst usb.bus_id usb.device_address usb.endpoint_address
      usb.transfer_type usb.irp_info.direction usb.urb_type usb.data_len usb.setup.bmRequestType
      usb.setup.bRequest usb.setup.wValue usb.setup.wIndex usbhid.setup.bRequest
      usbhid.data usb.capdata usb.data_fragment usb.control.Response)
args=()
for f in "${want[@]}"; do have "$f" && args+=(-e "$f"); done
datafilt=""
for f in usbhid.data usb.capdata usb.data_fragment usb.control.Response; do
    have "$f" && datafilt+="${datafilt:+ || }$f"
done
if ! "${TS[@]}" -r "$pcap" -Y "($filter) && ($datafilt)" -T fields -E header=y -E separator=/t -E occurrence=f \
        "${args[@]}" > "$out/transferencias.tsv" 2> "$out/tshark_errores.txt"; then
    echo "  tshark fallo extrayendo transferencias:"; sed 's/^/    /' "$out/tshark_errores.txt" | head -20
    [[ -s $out/transferencias.tsv ]] || exit 1   # un pcap cortado al final da aviso pero deja datos
fi
echo "  transferencias -> $out/transferencias.tsv ($(($(wc -l < "$out/transferencias.tsv") - 1)) filas)"

# --- 4. resumen
py_args=("$out/transferencias.tsv" --out "$out")
[[ -n $markers ]] && py_args+=(--markers "$markers")
python3 "$here/pcap_to_replay.py" "${py_args[@]}"
