# Pico Neo 3 Link en DP con Bazzite/BC-250: resumen completo de la sesión Linux (2026-11-26)

Este documento lo generó otra sesión de Claude (Claude Code en la BC-250), que ejecutó los pasos de Linux del README
de `pico-neo3-dp-linux`. Es autocontenido. Los logs crudos están en `resultados/RESULTADOS.md` y en los `host-*.txt`.

## TL;DR

| Tema | Estado |
|---|---|
| HID `2d40:0016` en `/dev/hidraw6` | ✅ Funciona. Handshake 72 Hz OK (exit 0) |
| Poses HMD/mandos por HID | ❌ **No llegan.** Solo ESTADO `0x62` (~1 Hz) y CHAPERONE `0x80` (~199 Hz) |
| Modo DP 1920x3664@72 | ✅ **Resuelto.** amdgpu lo descartaba: DCN 2.0.1 exige hsync ≥ 8 y el EDID del Pico trae 4 |
| Imagen en el visor | ✅ Confirmada (escritorio visible, girado/vertical: es el panel nativo portrait) |
| EDID non-desktop (DRM lease) | ✅ `non-desktop=True`, X11/KDE ignora el visor |
| Automático al enchufar (udev + systemd) | ✅ Funciona tras dos arreglos en el paquete |
| Paso 2 (captura en Windows) / paso 3 (tshark) | ⏳ No hecho. Necesita Windows |
| Driver OpenVR/Monado y modelo de distorsión | ⏳ Pendiente |

## Entorno

- **Host:** Bazzite (Fedora 44 ostree), kernel `7.2.11-ogc4.1.fc44.x86_64`, sesión **KDE en X11**.
  - Claude Code se ejecutó dentro de un toolbox "Fedora Linux 45 (Container Image)", sin lsusb, udevadm, lspci ni sudo.
  - Los comandos que necesitaban root o herramientas del host los ejecutó el usuario en una terminal del host.
- **GPU:** `01:00.0 Cyan Skillfish [BC-250] [1002:13fe]`, subsystem `1022:0000`, driver `amdgpu`.
  - Display Core v3.2.384 en **DCN 2.0.1**.
  - VRAM 512M, `card1`, conectores `card1-DP-1` (el visor) y `card1-DP-2` (desconectado).
- **Secure Boot / lockdown:** `[none] integrity confidentiality`, así que debugfs `edid_override` funciona.
- **Cmdline:** incluye `amdgpu.bc250_cc_write_mode=3`, pero el kernel lo ignora (`amdgpu: unknown parameter 'bc250_cc_write_mode' ignored`).
- **Ruido en dmesg** al arrancar, probablemente normal en la BC-250:
  - WARNING `dal_irq_service_ack/set: non-implemented irq source` y `Failed to clear hpd(rx) source=3..12 on init`;
  - `Failed to setup vendor infoframe on connector DP-1: -22`;
  - `Failed to add display topology, DTM TA is not initialized` (HDCP).

## 1. Identificación USB/HID

```
Bus 006 Device 003: ID 2d40:0016 "Pico" "MTP _SN:25A9EC88"  serial PA7P50MGG5280229W
USB 2.10, High Speed 480 Mb/s, bcdDevice 4.19, 500 mA, 4 interfaces:
  if0 Audio Control (Speaker + Microphone)
  if1 Audio Streaming alt1: EP 0x01 OUT isoc 200 B, PCM 2ch 16-bit 48 kHz (altavoz)
  if2 Audio Streaming alt1: EP 0x81 IN  isoc 200 B, PCM 2ch 16-bit 48 kHz (micro)
  if3 HID 3/0/0, bcdHID 1.01, report descriptor 29 B
      EP 0x82 IN  interrupt 64 B bInterval 4
      EP 0x02 OUT interrupt 64 B bInterval 4   → write() en hidraw va por interrupt OUT (no SET_REPORT)
hidraw6: hid-generic, HID_PHYS=usb-0000:00:10.0-1/input3, iface 6-1:1.3, crw-rw-rw-
report descriptor: 05 01 09 00 a1 01 85 aa 15 00 25 ff 19 01 29 08 95 3f 75 08 81 02 19 01 29 08 91 02 c0
  → Input ID 0xAA 63+1 = 64 B, Output ID 0xAA 63+1 = 64 B
```

## 2. HID: handshake, monitor y dump

`python3 linux/pico_dp.py handshake` devolvió **EXIT=0**:
```
-> peticion frecuencia DP 72 Hz: aa 64 64 72 72 48 00 00 00...
<- CHAPERONE sub=0x00 count=73 raw=00 80 00 49 00 46 04 56 9e 3f 0a d7 83 3e c5 20...
CHAPERONE 596 mensajes ~198.7 Hz
HID: hay datos pero no pose HMD estable
OK: visor en modo DP (HID activo + enlace DP).
```

`monitor` (8 s) y `dump` (10 s) guardaron 1989 informes en `resultados/sesion.tsv`:
- `aa 00 80`: **CHAPERONE**, 1988 informes. Son 11 informes distintos que se repiten en ciclo (≈181 veces cada uno),
  con cabecera `aa 00 80 00 49 00` y luego floats LE. Parece una geometría de límites fija enviada en trozos (count=73), no tracking.
- `aa 00 62`: **ESTADO**, 1 informe en 10 s.
  - `codigo=2 hdr=[00 00]`, más 3 bloques de 4 floats que el script etiqueta ipd58/ipd63/ipd69.
  - Raw: `aa00620000267462bdd02016bf69e42b3e80ce29bf98b8273e5e380abfe7a4bcbc39536abf675ccb3e908ad0be45d005be13f622bf267462bdd02016bf69e42b`
  - En los arranques automáticos justo tras conectar: `codigo=1`, 3 mensajes en 3 s (~1 Hz). En sesiones más largas: `codigo=2`. Significado sin confirmar.
- **No apareció ningún informe de pose** (tipos 0/1/2 de PROTOCOL.md §3.1), ni de HMD ni de mandos.
  - No se probó con el visor puesto en la cabeza (sensor de proximidad).
  - Hipótesis abiertas: hace falta el visor puesto, otro comando PC→visor, o un estado del visor que PICO Link provoca.
  - La captura de Windows (paso 2) lo resolvería.

## 3. EDID original del visor (card1-DP-1, 256 bytes)

```
00 ff ff ff ff ff ff 00 41 32 08 00 00 00 00 00 14 1f 01 04 a5 00 00 78 e7 00 00 00 00 00 00 00
00 00 00 00 00 00 01 01 01 01 01 01 01 01 01 01 01 01 01 01 01 01 00 00 00 10 00 00 00 00 00 00
00 00 00 00 00 00 00 00 00 00 00 00 00 10 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 fc 00 50
69 63 6f 20 4e 65 6f 33 20 50 72 00 00 00 00 fe 00 50 69 63 6f 20 4e 65 6f 33 20 50 72 6f 01 f1
70 12 79 00 00 03 00 14 18 dd 00 00 7f 07 67 00 3b 80 03 00 4f 0e db 00 9f 80 01 00 00 00 00 00
(ceros) ... 66 90
```
- PNP `PIR`, producto `0x0008`, nombre "Pico Neo3 Pr". Fabricado semana 20 de 2021. EDID 1.4 digital, 8 bpc.
- El bloque base **no trae DTD**. El único timing está en la extensión **DisplayID 1.2, Type I** (`primary use 0x00`, así que no es HMD):
  `566.01 MHz, 1920x3664, H 1920/1980/1984/2024, V 3664/3824/3826/3884, 72.0 Hz`.
  Solo anuncia 72 Hz, no 90 Hz.

## 4. Causa del 640x480 y arreglo

Con `drm.debug=0x16`:
```
Pruned mode 1920 x 3664 (clk 566010) RGB 8-bpc -- Controller validation failure   (también con 10 y 6 bpc)
create_validate_stream_for_sink:8613 Unhandled validation failure 5
Rejected mode: "1920x3664": 72 566010 1920 1980 1984 2024 3664 3824 3826 3884 0x40 0x5 (ERROR)
```
- "Controller validation failure" es `DC_FAIL_CONTROLLER_VALIDATE` de `optc201_validate_timing()`,
  en `drivers/gpu/drm/amd/display/dc/optc/dcn201/dcn201_optc.c`. Esa función exige:
  `min_h_sync_width = 8`, `min_h_blank = 32`, `min_v_blank = 3`, `min_v_sync_width = 1`.
- **El Pico usa hsync width = 4**, y por eso se rechaza. Lo demás pasa: hblank 104, vblank 220, vsync 2.
- **Arreglo en el EDID:** hsync offset 60→56 y width 4→8. H total 2024, hblank 104, back porch 40, reloj y 72 Hz quedan **idénticos**.
  - Solo cambian 2 bytes del descriptor Type I: offset 144 `0x3b→0x37` y offset 146 `0x03→0x07`. Los checksums no varían.
  - Antes: `18 dd 00 00 7f 07 67 00 3b 80 03 00 4f 0e db 00 9f 80 01 00`
  - Después: `18 dd 00 00 7f 07 67 00 37 80 07 00 4f 0e db 00 9f 80 01 00`
- Resultado con el override: `Probed mode: "1920x3664": 72 566010 1920 1976 1984 2024 3664 3824 3826 3884`, y `modes` = `1920x3664`.
- **Detalle importante de amdgpu:** `echo detect > /sys/class/drm/card1-DP-1/status` **no relee el EDID**, porque reutiliza
  el sink de la última detección. Para que se aplique `edid_override` hay que escribir `1` en
  `/sys/kernel/debug/dri/1/DP-1/trigger_hotplug`, o re-enchufar el DP.

## 5. Imagen y enlace DP

- `xrandr --output DP-1 --mode 1920x3664 --rate 72` hizo que **el visor mostrara el escritorio**, girado y vertical, porque el panel nativo es portrait con los ojos apilados.
- `link_settings` (debugfs): `Current: 4 0x14 0  Verified: 4 0x14 16  Reported: 4 0x14 16`.
  - Son 4 lanes HBR2 (5.4 Gbps), unos 17.3 Gbps útiles.
  - El modo necesita unos 13.6 Gbps a 24 bpp, así que **72 Hz va sin DSC**.
- Efecto secundario: `xrandr --output DP-1 --off` dejó el framebuffer X en 1920x3664 y el escritorio diminuto. Se arregla con `xrandr --fb 1920x1080`.
- En xrandr, DP-1 es la única salida.

## 6. EDID HMD (non-desktop)

- `pico-hmd-hsync8.edid` (384 B) = EDID con hsync 8 + extensión CTA nueva con **Microsoft HMD VSDB v3** (desktop_usage=0).
- El kernel lee 3 bloques; `pico_edid.py info` del conector da `non-desktop=True`, y `modes` = `1920x3664`.
- X11/KDE: `DP-1 disconnected primary`. La pantalla sigue en 1920x1080 y el escritorio no usa el visor.
  - `xrandr --prop` no muestra una propiedad "non-desktop" (sí `_KDE_SCREEN_INDEX: 1`, `max bpc: 10`, `vrr_capable: 0`).
  - Comprobación pendiente: `drm_info`/`modetest -c`, propiedad "non-desktop" del conector.

## 7. Automatización (README paso 5 y paso 6 con `install.sh --edid`)

Instalado:
- `~/.local/bin/pico_dp.py` y `pico_edid.py`;
- el servicio de usuario `pico-dp-handshake@.service`, con `PICO_DP_RATE=72`;
- en `/etc/udev/rules.d/`: `70-pico-neo3-dp.rules` y `71-pico-neo3-dp-edid.rules`;
- el servicio de sistema `/etc/systemd/system/pico-edid-override@.service`;
- `/usr/local/bin/pico_edid.py`;
- `/etc/pico-dp/pico-hmd.edid`, idéntico a `pico-hmd-hsync8.edid`.

Problemas encontrados y **cambios hechos al paquete** (ya instalados):
1. **`linux/pico_edid.py`, `reprobe()`:** antes solo escribía `detect`, lo que en amdgpu no aplicaba el override.
   Ahora escribe primero `1` en `…/DP-1/trigger_hotplug` (al lado del `edid_override`) y después `detect`.
2. **`linux/pico-edid-override@.service`:** `--wait 20` → `--wait 300`, y se añadió `TimeoutStartSec=330`.
   - Tras enumerar el USB, el enlace DP del visor tardó más de 20 s y el servicio fallaba con
     "no aparece ningun DP con el EDID del visor (PIR 0x0008)".
   - El drop-in `10-timeout-abort.conf` de Fedora limita además a 90 s por defecto.

Prueba final, desenchufando y volviendo a enchufar:
```
20:59:48 Stopping … override quitado en card1-DP-1           (al desconectar)
21:00:09 Starting pico-edid-override@hidraw6.service
21:00:18 EDID HMD cargado en card1-DP-1 (/sys/kernel/debug/dri/1/DP-1/edid_override)
→ modes 1920x3664, EDID 384 B, non-desktop=True
handshake automático: DP conectado a +12.6 s, "OK: visor en modo DP"
```

## 8. Pendiente / siguientes pasos

1. **Poses:** por qué solo llegan CHAPERONE y ESTADO.
   - Lo primero, repetir con el visor **puesto**: `python3 linux/pico_dp.py monitor --seconds 20`.
   - Si siguen sin llegar, hace falta la **captura en Windows** (README paso 2) para ver qué más manda PICO Link al visor.
2. **Modelo de distorsión** desde `driver_pico.dll`.
3. **Driver** OpenVR (`driver_picodp.so`) o Monado.
   - Display: 1920x3664 portrait (2 × 1920x1832, rotado), 72 Hz, `Prop_EdidVendorID` PIR (0x4132 en EDID), `ProductID 0x0008`.
   - Con X11 el lease se hace por RandR. Sin probar todavía con SteamVR.
4. Opcional: `drm_info | grep -i non-desktop` para confirmar la propiedad DRM.
5. Si alguna vez se instala sin `--edid`, recordar que el override de debugfs se pierde al reiniciar.

## Ficheros en `resultados/`

| Fichero | Contenido |
|---|---|
| `RESULTADOS.md` | Todos los logs crudos en orden |
| `pico-identify.txt`, `handshake.txt`, `monitor.txt`, `dump-*.txt`, `edid.txt` | Salidas desde el toolbox |
| `sesion.tsv` | Dump HID crudo (1989 informes, `monotonic_ns<TAB>hex64`) |
| `host-*.txt` | Salidas del host: lspci, lsusb, udev, dmesg, drm.debug, override, xrandr, link_settings, automatización |
| `pico-orig.edid` | EDID original del visor |
| `pico-hsync8.edid` | EDID con hsync 8 (sin marca HMD) |
| `pico-hmd-hsync8.edid` | EDID con hsync 8 + HMD VSDB. **Es el que está instalado** en `/etc/pico-dp/pico-hmd.edid` |
| `pico-hmd.edid` | HMD VSDB con hsync 4: **no sirve** en la BC-250 |
| `probar-hmd.sh` | Script de prueba manual del EDID HMD |
