# Pico Neo 3 Link en modo DisplayPort con Bazzite (BC-250)

Investigación y herramientas mínimas para usar el Neo 3 Link por cable DP en Linux sin PICO Link.
El protocolo sale del análisis estático de **tu** instalación de PICO Link 1.2.9.1: ver [PROTOCOL.md](PROTOCOL.md).

## Veredicto (léelo primero)

1. **Sí se puede hablar con el visor desde Linux sin PICO Link.** Es un HID USB estándar (`2d40:0016`)
   con informes de 64 bytes y report ID `0xAA`. En todo lo analizado no hay cifrado, firma ni comprobación
   de firmware. El "handshake" del PC consiste en un único informe fijo: `AA 64 64 72 72 48` (72 Hz) o `…5A` (90 Hz).
2. **Pero tu premisa tiene dos fallos**, y lo dice el propio PICO Link:
   - **El modo DP no lo activa el PC.** Se activa *en el visor*: app PICO Link del visor → modo DP.
     El PC solo pide la frecuencia y lee el estado. No existe ningún otro comando PC → visor.
   - **PICO Link sí hace falta durante la sesión.** `driver_pico.dll` *es* el driver de SteamVR:
     lee sin parar por ese HID la pose de la cabeza y de los mandos, compone, aplica la distorsión de las lentes
     (una malla) y presenta en modo directo. Un monitor DP genérico **no** es un HMD para SteamVR.
     Sin un driver, SteamVR en Linux dirá que no hay visor, aunque el panel reciba imagen.
3. **Lo que falta para jugar es un driver para Linux** (un `.so` de OpenVR para SteamVR, o un driver de Monado)
   que lea esos mismos informes. Su formato ya está decodificado. Además hacen falta:
   - el **modelo de distorsión**, que está en `driver_pico.dll` y es el siguiente paso de ingeniería inversa;
   - que el kernel marque el panel como **non-desktop** (`pico_edid.py`).
4. No es un problema de DRM ni de "romper" nada: es trabajo de driver.

```
Windows (hoy)                                    Linux (objetivo)
visor ─DP──────────▶ GPU (direct mode NV/AMD)    visor ─DP──────────▶ BC-250 (DRM lease, non-desktop)
visor ─USB HID 2d40:0016 ─▶ driver_pico.dll       visor ─/dev/hidrawN ─▶ driver nuevo (OpenVR .so / Monado)
        poses (tipos 0/1/2), estado/IPD (3),               mismo protocolo (PROTOCOL.md)
        chaperone (4); hápticas ◀─
PICO Link.exe: pide 72/90 Hz, UI                 pico_dp.py handshake: pide 72/90 Hz, verifica y cierra
```

## Contenido

| # pedido | Fichero | Qué hace |
|---|---|---|
| 1 | `windows/capture_pico_usb.bat` + `.ps1` | Captura USBPcap guiada en **todos** los root hubs. Guarda marcas de tiempo, logs de SteamVR/PICO Link y **exporta los EDID** que recuerda Windows. |
| 2 | `analysis/analyze_pcap.sh` + `pcap_to_replay.py` | tshark → transferencias de `2d40` → timeline, `out_reports.json` (para replay) y `resumen.txt` (códigos de estado por paso del guion). |
| 3 | `linux/pico_dp.py` | Handshake, verificación, monitor en vivo, dump, send/replay y DRM/EDID. **Solo usa la biblioteca estándar de Python**: nada que instalar. |
| 4 | `linux/70-pico-neo3-dp.rules` | `uaccess` en el hidraw y arranque del servicio de usuario al conectar. |
| 5 | Sección [SteamVR y Monado](#7-steamvr-y-monado-la-verdad) + `linux/pico_edid.py` + `71-…-edid.rules` + `pico-edid-override@.service` | Lo que de verdad necesitan SteamVR y Monado; EDID non-desktop solo mientras el visor está conectado. |
| 6 | `linux/pico-dp-handshake@.service` + `linux/install.sh` | Servicio `systemd --user` y un instalador que no usa `rpm-ostree`. |
| + | `linux/pico-identify.sh` | Un informe con todo lo de identificación (pásamelo cuando lo ejecutes). |

## Limitaciones de tu hardware (BC-250)

- **Una sola salida DP 1.4.** El visor la ocupa. Para el monitor: un hub MST (la documentación de la comunidad
  da como máximo 2 pantallas) o trabajar por SSH / escritorio remoto. Por eso el override del EDID se quita al desconectar el visor.
- **Sin codificación de vídeo por hardware** (el firmware del VCN está bloqueado). WiVRn/ALVR/Steam Link
  irían con x264 por CPU. En tu caso el cable DP no es un capricho: es la única forma de tener buena imagen.
- **90 Hz:** PICO Link dice que requiere DSC. No he podido confirmar que el bloque de pantalla de Cyan Skillfish
  (DCN 2.01) haga DSC en Linux. **Empieza en 72 Hz.** Si en `cat /sys/class/drm/card*-DP-*/modes` no aparece
  el modo de 90 Hz que anuncia el EDID, el driver lo ha descartado.
- **Driver gráfico:** el kernel usa `amdgpu` (Cyan Skillfish) con RADV (Mesa ≥ 25.1). Lo que llamas "driver bc250"
  suele ser el conjunto de ajustes y el governor de la comunidad. Compruébalo con `lspci -nnk | grep -A3 -i vga`:
  si sale otro driver, dímelo, porque cambia el plan de DRM lease.

## Paso a paso

### 0. En el visor

Pon el visor en modo DP: app **PICO Link del visor** → modo DP. Ver la pantalla en negro es lo correcto.
Conecta el cable: DP a la BC-250 y USB a la BC-250.

### 1. Identificar el dispositivo USB (Linux)

```bash
lsusb -d 2d40:                                     # VID/PID; esperado 2d40:0016
lsusb -v -d 2d40:0016 | less                       # interfaces/endpoints (sudo para todos los campos)
usb-devices | awk -v RS= '/Vendor=2d40/'           # clase de interfaz (Cls=03 = HID), driver usbhid
sudo dmesg -w | grep -iE '2d40|pico|hid'           # o: journalctl -kf  (enchufa el cable mientras tanto)
grep -l 2D40 /sys/class/hidraw/hidraw*/device/uevent    # ¿qué /dev/hidrawN es?
udevadm info -q property -n /dev/hidrawN
udevadm info -a -n /dev/hidrawN | grep -E 'idVendor|idProduct|bInterface|DRIVERS'
xxd /sys/class/hidraw/hidrawN/device/report_descriptor   # (od -An -tx1 si no hay xxd)
python3 linux/pico_dp.py list -v                   # todo lo anterior, ya interpretado
./linux/pico-identify.sh                           # informe completo en un .txt
```

Esperado: interfaz de clase 3 (HID), endpoint interrupt IN (y quizá OUT) de 64 bytes, y un report descriptor
con **Output ID 0xAA** de 63 bytes. `pico_dp.py list` avisa si no lo encuentra.

### 2. Captura en Windows (para verificar y completar)

Con el análisis estático ya no hace falta para *descubrir* el protocolo, pero sirve para **confirmar**:
el mapeo de botones, el significado de los códigos de estado, los timings y el EDID.

1. Instala Wireshark **marcando el componente USBPcap** y reinicia.
2. Ejecuta `windows\capture_pico_usb.bat`, que se eleva solo a administrador.
3. Sigue los 13 pasos que te muestra. Cada ENTER guarda una marca en `markers.csv`.
4. Te dice qué `usbpcapN.pcap` contiene el VID 2D40 y lo comprime todo en `C:\pico_capture\<fecha>.zip`.

> **Privacidad:** USBPcap graba *todo* el USB de cada root hub, teclado incluido. No escribas contraseñas
> mientras captura y no compartas los `.pcap` en público; `transferencias.tsv` ya va filtrado solo al visor.

**Qué filtrar:** solo las transferencias **HID interrupt** (y `SET_REPORT` de control si no hay endpoint OUT)
del dispositivo `2d40:0016`. No hay bulk ni vendor-specific. El script captura los descriptores re-enchufando el visor,
y `analyze_pcap.sh` filtra solo por ese bus y dirección.

### 3. Análisis con tshark (en Bazzite)

```bash
brew install wireshark            # o: flatpak install flathub org.wireshark.Wireshark (el script lo usa)
analysis/analyze_pcap.sh usbpcap2.pcap --markers markers.csv
less usbpcap2_analisis/resumen.txt
python3 linux/pico_edid.py info edid/*.bin      # EDID del visor exportado de Windows
```

`resumen.txt` contiene: los informes OUT distintos (deberías ver `frecuencia DP 72/90 Hz` y `chaperone`),
la frecuencia de cada tipo de mensaje y **en qué paso del guion cambia el código de estado**.
Con eso se asigna un significado a cada código.

### 4. Handshake en Linux

```bash
python3 linux/pico_dp.py handshake            # 72 Hz por defecto (PICO_DP_RATE o --rate 90)
python3 linux/pico_dp.py monitor              # pose HMD/mandos en vivo; Ctrl+C para salir
python3 linux/pico_dp.py dump sesion.tsv --seconds 30   # crudo, para seguir el RE
```

`handshake` hace lo siguiente:

1. Busca `2d40:0016` y espera hasta `--wait-hid` segundos.
2. Abre `/dev/hidrawN` y envía `AA 64 64 72 72 48`.
3. Escucha `--listen` segundos y decodifica estado, pose y mandos.
4. **Cierra el hidraw.**
5. Espera a que aparezca un conector DP con EDID y lo describe.

`hidraw` no reclama la interfaz (a diferencia de libusb), así que SteamVR o Monado pueden abrirla a la vez o después.

| Salida | Significado |
|---|---|
| 0 | HID activo + datos + enlace DP |
| 1 | No hay `2d40:0016` (cable USB, visor apagado, modo DP no activo) |
| 2 | Error de E/S o permisos (instala la regla udev) |
| 10 | El HID abre pero no manda nada: activa el modo DP **en el visor** |
| 11 | Hay datos pero ningún conector DP conectado |

Si la escritura fallara y `list` dijera que no hay Output ID 0xAA, prueba `--framing zero`.

### 5. Automático al conectar (udev + systemd --user)

```bash
cd linux && ./install.sh          # ~/.local/bin, ~/.config/systemd/user y /etc/udev/rules.d (sudo)
journalctl --user -u 'pico-dp-handshake@*' -e        # o ~/.local/state/pico-dp/handshake.log
nano ~/.config/pico-dp/pico-dp.conf                  # PICO_DP_RATE=72|90|0
```

Al aparecer el hidraw, udev le da acceso a tu usuario (`uaccess`) y arranca `pico-dp-handshake@hidrawN.service`
en tu sesión. Todo va en `/etc` y `$HOME`, así que **no hace falta `rpm-ostree`** y sobrevive a las actualizaciones de Bazzite.

### 6. Pantalla: que el kernel marque el visor como non-desktop

SteamVR y Monado solo pueden "arrendar" (DRM lease) una salida que el kernel marque como **non-desktop**.
Linux lo hace si el EDID trae el bloque Microsoft HMD VSDB o DisplayID "primary use = HMD",
o si el modelo está en su lista de quirks. El Pico no está en esa lista. Además, en Windows se ve el escritorio
en el visor antes de que PICO Link active el modo directo, así que es probable que su EDID no traiga nada.

```bash
python3 linux/pico_dp.py drm                         # "marcas HMD: ninguna" => hay que inyectarlo
python3 linux/pico_edid.py extract --connector card1-DP-1 pico-orig.edid
python3 linux/pico_edid.py make-hmd pico-orig.edid pico-hmd.edid
sudo python3 linux/pico_edid.py override --edid pico-hmd.edid      # prueba manual (debugfs)
sudo python3 linux/pico_edid.py override --reset
# automático solo mientras el visor esté conectado:
sudo install -Dm644 pico-hmd.edid /etc/pico-dp/pico-hmd.edid && ./install.sh --edid
```

- **Secure Boot:** si `cat /sys/kernel/security/lockdown` marca `[integrity]`, debugfs rechaza el override.
  Las alternativas son desactivar Secure Boot, o usar `rpm-ostree kargs --append=drm.edid_firmware=DP-1:edid/pico-hmd.bin`
  con `firmware_class.path=/etc/firmware`. Pero esa opción **fija el EDID en el único DP**, también cuando conectes un monitor.
- Como plan B, Monado puede dibujar en una ventana a pantalla completa en esa salida, con más latencia y sin lease.

### 7. SteamVR y Monado: la verdad

Respuestas directas:

- **¿Existe un driver OpenXR nativo de Pico para Linux?** No.
- **¿Monado lo soporta?** No. Monado no tiene driver para este HID. El runtime del propio visor usa componentes de Monado,
  pero eso es en modo standalone y no sirve en el PC.
- **¿SteamVR lo detecta como "generic DP display"?** No. SteamVR necesita un driver que aporte poses y la descripción del display.

Qué hay que construir. Recomiendo la opción A si lo tuyo es SteamVR:

- **A. Driver OpenVR para Linux** (`driver_picodp.so`, C++, unas 800–1000 líneas):
  - un hilo que lee `/dev/hidrawN` y llama a `TrackedDevicePoseUpdated` (tipos 0/1/2, PROTOCOL.md §3.1);
  - `IVRDisplayComponent` con la resolución del EDID, `ComputeDistortion` (modelo por extraer)
    y `Prop_EdidVendorID/ProductID` para que el compositor de SteamVR encuentre el panel y lo arriende;
  - mandos con `IVRDriverInput` (se puede reutilizar `resources/input/pico_controller_profile.json` de PICO Link);
  - hápticas con `write()` del informe `0xAA`.
  - Registro: `~/.local/share/Steam/steamapps/common/SteamVR/bin/vrpathreg.sh adddriver <carpeta>` y,
    una vez, `sudo setcap CAP_SYS_NICE=eip ~/.local/share/Steam/steamapps/common/SteamVR/bin/linux64/vrcompositor-launcher`.
- **B. Driver de Monado** (C, `src/xrt/drivers/pico_dp/`): lo mismo sobre `xrt_device`. Monado gestiona el
  modo directo y el lease. Para juegos de Steam se usa xrizer u OpenComposite (Envision lo monta todo).
  Es la vía más "Linux" y libre, pero añade una capa.

En los dos casos hacen falta los mismos tres ingredientes: el HID (resuelto), el EDID non-desktop (resuelto con `pico_edid.py`)
y **el modelo de distorsión (pendiente)**.

### 8. Alternativas mientras tanto

| Opción | Cómo en Bazzite | Con la BC-250 |
|---|---|---|
| **WiVRn** por cable USB | `flatpak install flathub io.github.wivrn.wivrn`; APK en el visor; `adb reverse tcp:9757 tcp:9757` y abrir `wivrn+tcp://` | Funciona con el Neo 3, pero **sin VCN** solo con x264 por CPU: baja la resolución y acepta más latencia. |
| **ALVR** | AppImage o Flatpak | Su encoder por software es solo H.264: misma limitación. |
| **Steam Link VR** | Pico Store | En Linux es experimental. No lo he probado con encoder por software. |
| **Driver DP propio** | Este paquete + driver A/B | Mejor imagen y latencia posible en tu hardware. |

### 9. Próximos pasos (en los que puedo seguir yo)

1. **Ejecuta y pásame:** `pico-identify.sh` y `pico_dp.py handshake` en Bazzite. En Windows, `capture_pico_usb.bat`
   (el zip incluye los EDID).
2. **Extraer el modelo de distorsión** de `driver_pico.dll`: sigo teniendo acceso de lectura a tu carpeta de PICO Link.
3. **Escribir el driver** (A o B) con el protocolo confirmado.

## Fuentes

- Análisis propio de PICO Link 1.2.9.1 (hashes en PROTOCOL.md).
- UploadVR: el Neo 3 Link y su PC VR sin compresión por DisplayPort — https://uploadvr.com/pico-neo-3-link-uncompressed-displayport/
- Guía de la comunidad BC-250: display (un solo DP 1.4) y RADV/VCN — https://elektricm.github.io/amd-bc250-docs/hardware/display/ · https://elektricm.github.io/amd-bc250-docs/drivers/radv
- Phoronix: Cyan Skillfish usa DCN 2.01 — https://www.phoronix.com/news/AMD-Cyan-Skillfish-DCN-2.01
- Parche del kernel: Microsoft HMD VSDB → non-desktop — https://lore.kernel.org/all/20211213184706.5776-1-philipp.zabel@gmail.com/
- WiVRn: cable USB y encoders — https://github.com/WiVRn/WiVRn · https://lvra.gitlab.io/docs/fossvr/wivrn
- Linux VR Adventures, compatibilidad — https://vronlinux.org/docs/hardware/
