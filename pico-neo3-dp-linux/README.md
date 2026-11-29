# Pico Neo 3 Link en modo DisplayPort con Bazzite (BC-250)

Herramientas mínimas para usar el Neo 3 Link por cable DP en Linux sin PICO Link.
El protocolo está en [PROTOCOL.md](PROTOCOL.md), sacado de PICO Link 1.2.9.1 y verificado en tu BC-250.
Los logs de la sesión de Linux están en `resultados/`.

## Estado (2026-11-26)

| Pieza | Estado |
|---|---|
| HID `2d40:0016` (hidraw), handshake 72 Hz | ✅ verificado |
| Imagen 1920×3664 @ 72 Hz por DP, sin DSC | ✅ verificado. Hacía falta **hsync ≥ 8** en el EDID (DCN 2.0.1) |
| Visor como *non-desktop* (KDE/X11 lo ignora, listo para DRM lease) | ✅ verificado |
| Automático al enchufar (udev + systemd) | ✅ verificado |
| Audio del visor | ℹ️ va por **USB Audio** (2 canales 48 kHz + micrófono), no por DP |
| **Poses de cabeza y mandos** | ✅ **verificado 2026-11-27**: tras `AA 00 01` ("request sensor") llegan HMD + 2 mandos a ~250 Hz. Botones, gatillo, grip y joystick mapeados (PROTOCOL.md §3.1) |
| Modelo de distorsión de las lentes | ✅ extraído de `driver_pico.dll` y verificado (PROTOCOL.md §4.1) |
| Driver SteamVR `steamvr/` (`./install.sh`) | ✅ direct mode, cabeza + mandos + botones + vibración. Bug de SteamVR 2.18.x: el slider de audio del menú tumba el compositor |
| Captura en Windows | opcional: ya no es imprescindible |

### Por qué no llegaban las poses

En los dumps el visor solo mandaba el **chaperone**: 11 paquetes de 7 puntos, un círculo de 1,2 m, en bucle cada 5 ms.
Además mandaba un ESTADO por segundo. `driver_pico.dll` reúne esos 73 puntos, comprueba que no falta ninguno
(`CheckGetAllData`) y entonces envía **`AA 00 01`**. Su log lo llama *"get chaperone data end **request sensor**"*.
Hasta recibirlo, el visor no pasa a mandar poses. `pico_dp.py handshake` ya lo hace por defecto.
**Confirmado con el visor el 2026-11-27** (`linux/poses.tsv`).

## Pruébalo ahora (en el host, no en el toolbox)

```bash
cd ~/ruta/pico-neo3-dp-linux/linux
./install.sh --edid                      # reinstala las versiones nuevas (usuario + /usr/local/bin)
# visor encendido, PICO Link del visor en modo DP, cable a la BC-250; mejor con el visor PUESTO
python3 pico_dp.py handshake             # frecuencia -> chaperone -> request sensor -> poses
python3 pico_dp.py monitor --start --seconds 20     # mueve la cabeza y los mandos, pulsa botones
python3 pico_dp.py vibrate --hand right             # ¿vibra el mando derecho?
python3 pico_dp.py dump poses.tsv --seconds 20      # pásamelo: con esto se mapean los botones
```

| Código de salida de `handshake` | Significado |
|---|---|
| 0 | HID + poses + enlace DP |
| 12 | `request sensor` enviado pero sin poses: prueba con el visor puesto y dime qué códigos de ESTADO salen |
| 10 / 11 / 1 / 2 | HID mudo / sin DP / sin dispositivo / permisos |

## Jugar (verificado 2026-11-27 con SUPERHOT VR)

1. **Audio:** salida/entrada por defecto = audio USB del visor
   (`pactl set-default-sink alsa_output.usb-Pico_MTP_*`). Si SteamVR recuerda el sink del Acceso remoto de Steam
   (`steam-streaming-playback`) y este desaparece, `vrserver` se cae (hilo `steamvr-pw`) y SteamVR entra en modo seguro.
2. **OpenXR:** `ln -s ~/.local/share/Steam/steamapps/common/SteamVR/steamxr_linux64.json ~/.config/openxr/1/active_runtime.json`
   (antes lo ponía WiVRn; sin él, los juegos OpenXR fallan con `XR_ERROR_RUNTIME_UNAVAILABLE`).
3. **Sin monitor físico** (la única salida DP es el visor, X11 queda con 0 monitores): los juegos Proton/Unity
   se cierran al crear la ventana (`MonitorFromWindow failed`). Solución por juego: escritorio virtual de Wine
   (`protontricks <appid> vd=1920x1080`, o las claves `Software\Wine\Explorer` en `pfx/user.reg`).
4. Arrancar SteamVR desde Steam (`steam steam://rungameid/250820`), no con `vrstartup.sh` (el compositor necesita el lanzador de Steam).
5. **Cerrar SteamVR:** cerrar solo `vrmonitor` (`pkill -TERM -f SteamVR/bin/linux64/vrmonitor`). Matar `vrserver` provoca un
   volcado del watchdog y modo seguro. Si aparece `"blocked_by_safe_mode": true` en `steamvr.vrsettings`, borrarlo con SteamVR cerrado.
6. Bug de SteamVR 2.18.x: el slider de audio del menú tumba el compositor (`Vulkan transfer ring buffer overflow`). No tocarlo, o usar la rama 2.17.

## Contenido

| Fichero | Qué hace |
|---|---|
| `linux/pico_dp.py` | `handshake`, `monitor [--start]`, `chaperone`, `vibrate`, `dump`, `send`, `replay`, `drm`, `list`. Solo usa la biblioteca estándar de Python. |
| `linux/pico_edid.py` | `info` (incluye timings DisplayID y avisa si hsync < 8), `make-hmd` (hsync ≥ 8 + Microsoft HMD VSDB), `fix-timing`, `override` (debugfs + `trigger_hotplug`) |
| `linux/70-pico-neo3-dp.rules` + `pico-dp-handshake@.service` | `uaccess` + handshake en `systemd --user` al enchufar |
| `linux/71-pico-neo3-dp-edid.rules` + `pico-edid-override@.service` | EDID HMD como root mientras el visor esté conectado (espera hasta 300 s al enlace DP) |
| `linux/install.sh`, `linux/pico-identify.sh` | Instalación sin `rpm-ostree` / informe de identificación |
| `windows/capture_pico_usb.*`, `analysis/*` | Captura USBPcap guiada + análisis con tshark (opcional) |

## Detalles de tu hardware

- **GPU:** `amdgpu`, Cyan Skillfish `1002:13fe`, DCN 2.0.1, una sola salida DP 1.4.
  El parámetro `amdgpu.bc250_cc_write_mode=3` de tu cmdline no existe en ese kernel (`unknown parameter … ignored`).
- **EDID del visor:** `PIR 0x0008`, sin DTD en el bloque base. El único timing está en DisplayID (1920×3664 @ 72, hsync +60/4).
  **amdgpu lo poda en la BC-250** (`optc201_validate_timing`: hsync mínimo 8).
  `pico_edid.py make-hmd` lo deja en +56/8 sin cambiar el reloj ni la frecuencia, y añade la marca non-desktop.
- **Enlace:** 4 × HBR2. 72 Hz cabe sin DSC. El EDID no anuncia 90 Hz.
- **amdgpu ignora `echo detect > status` para releer el EDID:** hay que usar `trigger_hotplug` (ya integrado).
- **Escritorio:** el panel es vertical, con los ojos apilados. Si alguna vez lo activas como monitor con xrandr y lo apagas,
  el framebuffer se queda en 1920×3664. Se arregla con `xrandr --fb 1920x1080`.
- **Secure Boot:** en tu máquina, lockdown = `[none]`, así que el override por debugfs funciona.

## Manual: EDID (lo que hace el servicio)

```bash
python3 linux/pico_edid.py extract --connector card1-DP-1 pico-orig.edid
python3 linux/pico_edid.py make-hmd pico-orig.edid pico-hmd.edid     # hsync 8 + non-desktop
sudo install -Dm644 pico-hmd.edid /etc/pico-dp/pico-hmd.edid
sudo python3 linux/pico_edid.py override --edid /etc/pico-dp/pico-hmd.edid   # prueba manual
python3 linux/pico_dp.py drm        # modos 1920x3664, non-desktop=True
```

## SteamVR y Monado

- No existe ningún driver para Linux: ni de Pico, ni en Monado, ni OpenXR nativo. SteamVR no trata un monitor DP como visor.
- **Plan A, driver OpenVR `driver_picodp.so`:**
  - abre `/dev/hidrawN` y hace la secuencia de PROTOCOL.md §5;
  - publica poses de los tipos 0/1/2 y vibración (`01 …`);
  - `IVRDisplayComponent`: 1920×3664 portrait (2 × 1920×1832) a 72 Hz, con `Prop_EdidVendorID`/`ProductID` = PIR/0x0008 para que el compositor arriende el panel (en KDE/X11 por RandR);
  - `ComputeDistortion` con el modelo extraído.
- **Plan B:** un driver de Monado con lo mismo, y xrizer/OpenComposite para los juegos de Steam.
- En los dos casos falta **el modelo de distorsión**. Es el siguiente trabajo de ingeniería inversa, y los 12 floats del ESTADO probablemente forman parte de él.

## Alternativas mientras tanto

La BC-250 no tiene codificador de vídeo por hardware (el VCN está bloqueado). Por eso WiVRn (USB con `adb reverse`) o ALVR
irían con x264 por CPU, con resolución baja y más latencia. El cable DP sigue siendo la mejor vía.

## Fuentes

- Análisis propio de PICO Link 1.2.9.1 (hashes en PROTOCOL.md) y la sesión de Linux en `resultados/`.
- Guía de la comunidad BC-250 — https://elektricm.github.io/amd-bc250-docs/hardware/display/ · https://elektricm.github.io/amd-bc250-docs/drivers/radv
- Microsoft HMD VSDB en el kernel — https://lore.kernel.org/all/20211213184706.5776-1-philipp.zabel@gmail.com/
- WiVRn — https://github.com/WiVRn/WiVRn
