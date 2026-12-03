# Pico Neo 3 VR por DisplayPort en Linux (Bazzite · AMD BC-250)

Este proyecto sirve para jugar con las gafas **PICO Neo 3 Link** conectadas **por cable DisplayPort** a una **AMD BC-250** con **Bazzite**, usando **SteamVR**.
No necesitas Windows ni el programa PICO Link del PC.

Incluye:

- **Un driver de SteamVR (`picodp`)**: modo directo a 1920×3664 a 72 Hz, seguimiento de cabeza y mandos, botones, gatillos, joystick, vibración y corrección de las lentes.
- **La aplicación "Pico VR", con modo *enchufar y jugar*:**
  - cambias el cable DP del monitor al visor y SteamVR se abre solo;
  - desenchufas el visor y el juego y SteamVR se cierran solos;
  - vuelves a enchufar el monitor y la imagen vuelve al escritorio.

  La ventana te indica en cada momento qué cable tienes que cambiar.
- **Las herramientas de bajo nivel**: el *handshake* USB del modo DP y el EDID corregido para la BC-250. También el protocolo documentado en [`docs/PROTOCOL.md`](docs/PROTOCOL.md).

> La BC-250 tiene **una sola salida DisplayPort**, así que no puede tener monitor y visor a la vez.
> Para jugar, el cable DP pasa del monitor al visor, y al terminar vuelve al monitor. La aplicación te guía en cada paso.

---

## 1. Requisitos

### Hardware

| Qué | Detalle |
|---|---|
| PC | AMD BC-250 (GPU Cyan Skillfish `1002:13fe`). Es la única máquina probada. |
| Visor | PICO Neo 3 **Link**: la versión con modo DisplayPort, que es la que trae la app *PICO Link* dentro del visor. |
| Cable | El cable del Neo 3 Link: **DisplayPort 1.4 y USB-A** a USB-C. El USB lleva los sensores, los mandos y el audio. |
| Monitor | Cualquier monitor por DP, para usar el escritorio cuando no juegas. |

### Sistema

| Requisito | Cómo comprobarlo o conseguirlo |
|---|---|
| **Bazzite** (Fedora Atomic) con **KDE Plasma** | Probado en Bazzite 44 con el kernel 7.2. |
| **Sesión Plasma (X11)**: SteamVR arrienda el visor por RandR | `rpm-ostree install plasma-workspace-x11`, reinicia y elige **Plasma (X11)** en la pantalla de inicio de sesión. |
| **Steam nativo** (el de Bazzite, no el Flatpak) | Debe estar en `~/.local/share/Steam`. |
| **SteamVR** instalado y **abierto al menos una vez** | Instálalo desde la biblioteca de Steam. Probado con SteamVR 2.19.6. |
| **Secure Boot desactivado** (kernel sin *lockdown*) | `cat /sys/kernel/security/lockdown` debe mostrar `[none]`. El EDID del visor se carga por debugfs, y el *lockdown* lo bloquea. |
| Contraseña de `sudo` | Solo durante la instalación: reglas udev, servicio del EDID y `/usr/local/bin`. |

### Paquetes

En Bazzite casi todo viene de serie. Lo que falte se añade con `rpm-ostree install …` y un reinicio.
El instalador lo comprueba solo con `./install.sh --comprobar`.

| Paquete | ¿Obligatorio? | Para qué |
|---|---|---|
| `python3` | sí (viene de serie) | Todas las herramientas. Solo usan la biblioteca estándar. |
| `gcc-c++` (`g++`) | sí | Compilar el driver de SteamVR. |
| `python3-pyqt6` | sí | La ventana "Pico VR". |
| `xrandr` | sí | Encender el monitor al volver del VR y detectar monitores. |
| `plasma-workspace-x11` | sí | Sesión X11, ver arriba. |
| `wmctrl` | recomendado | Cerrar la ventana de Steam al entrar en VR, para ahorrar memoria. |
| `libnotify` (`notify-send`) | recomendado | Avisos en el escritorio. |
| `pulseaudio-utils` (`paplay`, `pactl`) | recomendado | Sonidos de aviso mientras no hay pantalla, y poner el audio del visor por defecto. |
| `protontricks` | opcional | Solo para configurar a mano juegos Proton. `picovr.py setup` ya lo hace sin él. |

Ejemplo, para instalar todo lo que pueda faltar de una vez:

```bash
rpm-ostree install gcc-c++ python3-pyqt6 xrandr wmctrl plasma-workspace-x11
systemctl reboot
```

### Recomendado: parámetro del kernel

Con juegos pesados, como Half-Life: Alyx, la GPU de la BC-250 puede tardar más de lo que el kernel espera, y este reinicia la GPU (`ring gfx timeout`).
Este parámetro le da más margen:

```bash
rpm-ostree kargs --append=amdgpu.lockup_timeout=30000
systemctl reboot
```

---

## 2. Instalación

```bash
git clone https://github.com/bayopello/Pico-Neo-3-link-in-AMD-BC-250.git
cd Pico-Neo-3-link-in-AMD-BC-250
./install.sh --comprobar      # 1) comprueba dependencias; todo debe salir OK o !!
./install.sh                  # 2) instala (te pedirá la contraseña de sudo)
```

`install.sh` hace estos cuatro pasos, que también puedes lanzar por separado:

| Paso | Script | Qué instala |
|---|---|---|
| 1 | `linux/install.sh --edid` | `pico_dp.py` y `pico_edid.py` (en `~/.local/bin` y `/usr/local/bin`) y las reglas udev `70-…` y `71-…` en `/etc/udev/rules.d`. También el servicio de usuario `pico-dp-handshake@`, que activa el modo DP del visor por USB, y el servicio de sistema `pico-edid-override@`, que carga el EDID corregido mientras el visor está conectado. |
| 2 | (dentro de `install.sh`) | `edid/pico-hmd.edid` → `/etc/pico-dp/pico-hmd.edid`. Es el EDID del visor con *hsync* ≥ 8, que exige la GPU de la BC-250, y marcado como visor (*non-desktop*). |
| 3 | `steamvr/install.sh` | Compila `driver_picodp.so`, lo copia a `~/.local/share/pico-dp/steamvr/picodp` y lo registra en SteamVR con `vrpathreg`. |
| 4 | `linux/instalar-pico-vr.sh` | La app y el servicio automático (ver la tabla siguiente). Este paso no necesita sudo. |

Lo que instala el paso 4:

- la aplicación, en `~/.local/share/pico-dp/app`;
- el servicio de usuario `picovr-auto.service`, que se activa en cada inicio de sesión;
- el lanzador **Pico VR**, en el menú y en el escritorio.

**No hace falta reiniciar** para usarlo, salvo si has instalado paquetes con `rpm-ostree`.
Si el visor estaba enchufado durante la instalación, desenchúfalo y vuelve a enchufarlo.

### Primera vez con el visor

1. Enciende el visor y abre la app **PICO Link** que trae dentro. Elige el modo **DP (DisplayPort)**.
2. Enchufa el cable: **primero el DP, después el USB**.
3. Al cabo de 10 a 30 segundos, el PC detecta el visor y la ventana "Pico VR" pasa a **VR en marcha**.

---

## 3. Uso diario

Abre **Pico VR** desde el menú o el escritorio. La ventana es opcional: el modo automático funciona aunque esté cerrada.
Te muestra:

- en qué estado estás;
- qué tienes que hacer a continuación;
- si hay monitor, visor por USB, imagen en el visor y SteamVR.

| Haces | Pasa solo |
|---|---|
| Desenchufas el DP del monitor y enchufas el visor (DP y luego USB) | Suena un aviso. Cuando el visor da imagen, prepara el audio, OpenXR y la memoria, y abre **SteamVR**. Suena "VR listo". |
| Juegas | Eliges el juego desde la biblioteca de SteamVR, dentro del visor. |
| Desenchufas el visor | Cierra el juego y SteamVR sin dejar SteamVR en modo seguro, y suena un aviso. |
| Enchufas el monitor | Vuelve el escritorio. Si el monitor no se enciende solo, el servicio lo enciende. |

Botones de la ventana:

- **Iniciar VR** y **Cerrar VR**: arrancan o cierran el VR a mano.
- **Diagnóstico**: muestra el estado completo y los últimos mensajes del servicio.
- **Enchufar y jugar**: si lo desmarcas, el modo automático queda en pausa y el visor no abre SteamVR al enchufarlo.

> Consejo: la BC-250 comparte sus 16 GB entre la CPU y la GPU, así que antes de jugar cierra el navegador y otros programas pesados.
> La ventana muestra la RAM libre.

### Herramienta de línea de comandos

```bash
P=~/.local/share/pico-dp/app/picovr.py
$P status            # diagnóstico: visor, DP, SteamVR, OpenXR, audio, RAM y VRAM
$P start [juego]     # prepara y abre SteamVR (y un juego: appid o parte del nombre)
$P stop              # cierra SteamVR sin provocar el modo seguro
$P games             # juegos VR instalados
$P setup JUEGO       # escritorio virtual de Wine para un juego Proton (ver abajo)
```

### Juegos de Windows (Proton)

Mientras juegas, el visor es la única pantalla, así que X11 se queda con 0 monitores. Muchos juegos Proton o Unity se cierran al arrancar con `MonitorFromWindow failed`.
El modo automático activa solo el **escritorio virtual de Wine** en los juegos VR Proton instalados. Para hacerlo a mano en un juego concreto:

```bash
~/.local/share/pico-dp/app/picovr.py setup "superhot" --vd 1920x1080
```

---

## 4. Problemas conocidos y soluciones

| Síntoma | Causa / solución |
|---|---|
| El visor no da imagen, o el PC solo ve 640×480 | Casi siempre es **el cable**: el enlace DP se queda en 1 carril (`Verified: 1 0x6`). Desenchufa DP y USB, espera 10 s, aprieta bien el DP y enchúfalo primero, luego el USB. Si sigue igual, apaga el visor del todo. `pico_edid.py` intenta forzar el enlace completo, pero no puede arreglar un cable flojo. |
| SteamVR se cierra al pulsar el botón *Escritorio* del menú, o al mover el control de volumen | Bug de SteamVR en Linux (`Vulkan transfer ring buffer overflow`). No uses esos botones dentro del VR. |
| SteamVR arranca en "modo seguro" | `picovr.py` lo limpia solo al arrancar. Para cerrar SteamVR a mano usa `picovr.py stop`: si matas `vrserver`, SteamVR vuelve a entrar en modo seguro. |
| El juego va a tirones | En la configuración de SteamVR, baja la resolución por ojo (por ejemplo al 70 %). En esta GPU la reproyección asíncrona no está disponible. |
| La GPU se cuelga en juegos pesados | Añade el parámetro `amdgpu.lockup_timeout=30000` (ver la sección 1). |
| Half-Life: Alyx se congela al cargar ciertas zonas | Problema abierto: también pasa con WiVRn. |
| Sin sonido en el visor | El audio va por USB. `picovr.py prepare` pone por defecto la tarjeta `Pico MTP`. |
| El juego OpenXR da `XR_ERROR_RUNTIME_UNAVAILABLE` | `picovr.py prepare` apunta `~/.config/openxr/1/active_runtime.json` a SteamVR. |

Para ver los registros:

```bash
journalctl --user -u picovr-auto.service -e          # modo automático
journalctl --user -u 'pico-dp-handshake@*' -e        # handshake USB del visor
journalctl -u 'pico-edid-override@*' -e              # EDID (servicio de sistema)
~/.local/share/pico-dp/app/picovr.py status
```

Variables por si tu sistema es distinto:

- `PICO_DP_CARD=cardN`: fuerza la tarjeta DRM. Por defecto se detecta la GPU amdgpu con salida DP.
- `STEAMVR=/ruta/a/SteamVR`: para el instalador.

---

## 5. Desinstalar

```bash
./install.sh --desinstalar
```

Esto quita la app y el servicio automático, el registro del driver en SteamVR, las reglas udev y los servicios.
Al final te pregunta si quieres borrar también el EDID de `/etc/pico-dp`.

---

## 6. Estructura del repositorio

```
install.sh                     instalador completo (comprobar / instalar / desinstalar)
edid/pico-hmd.edid             EDID del Neo 3 corregido (hsync 8, non-desktop, timing preferido)
linux/
  install.sh                   herramientas + udev + servicios (sudo)
  instalar-pico-vr.sh          app "Pico VR" + servicio automático (sin sudo)
  picovr.py                    CLI: status / prepare / start / stop / games / setup
  picovr_auto.py               servicio "enchufar y jugar" (máquina de estados, cada 2 s)
  picovr_app.py                ventana PyQt6 "Pico VR"
  pico-vr.sh                   lanzador de la ventana
  picovr-auto.service          unidad systemd --user
  pico_dp.py                   protocolo HID del visor: handshake, poses, vibración, dumps
  pico_edid.py                 EDID: extraer, corregir, cargar por debugfs, forzar el enlace DP
  pico-identify.sh             informe para identificar el visor
  70-…rules, 71-…rules, *.service   reglas udev y servicios del handshake y del EDID
steamvr/
  src/driver_picodp.cpp        driver OpenVR
  picodp/                      manifiesto, perfil de entrada y ajustes por defecto
  build.sh, install.sh         compilar / instalar y registrar
  third_party/openvr/          cabecera openvr_driver.h (Valve, licencia BSD-3)
docs/PROTOCOL.md               protocolo USB/HID y DP del Neo 3 Link, distorsión de las lentes
```

### Ajustes del driver

`steamvr/picodp/resources/settings/default.vrsettings`, una vez instalado en `~/.local/share/pico-dp/steamvr/picodp/…`, tiene:

- frecuencia (72 Hz);
- campo de visión (`tan_*`);
- distorsión (`k1`, `k2`, `chroma_*`);
- IPD;
- desplazamientos de los mandos.

Después de cambiarlos, reinicia SteamVR.

---

## 7. Cómo funciona (resumen)

1. **USB**: al enchufar el visor aparece el HID `2d40:0016`.
   - La regla udev arranca `pico-dp-handshake@`, que pide 72 Hz, espera los datos del *chaperone* y envía *request sensor*. A partir de ahí el visor manda las poses.
   - Otra regla arranca `pico-edid-override@`.
2. **EDID**: el EDID original del visor tiene un *hsync* de 4 píxeles. La GPU de la BC-250 (DCN 2.0.1) exige al menos 8 y descarta el modo.
   El servicio carga por debugfs un EDID corregido y marcado como visor, para que KDE no lo use como monitor. Al desconectar el visor lo retira.
3. **SteamVR**: el driver `picodp` lee las poses del HID y presenta el panel como visor en modo directo. El compositor de SteamVR arrienda la salida DP por RandR.
4. **Enchufar y jugar**: `picovr_auto.py` vigila el conector DP y el USB cada 2 s, y abre o cierra SteamVR y los juegos según lo que esté conectado.

Detalles en [`docs/PROTOCOL.md`](docs/PROTOCOL.md). El driver no usa ningún fichero de PICO.
El protocolo se ha documentado analizando el comportamiento del visor para hacerlo compatible con Linux.

---
> *Documentación, scripts y configuraciones generados con la asistencia de **Claude Code Opus 5.5**.*

## Licencia y créditos

- Cabecera `openvr_driver.h`: © Valve Corporation, licencia BSD-3 (`steamvr/third_party/openvr/LICENSE`).
- Proyecto no oficial y sin relación con PICO ni con Valve. Úsalo bajo tu responsabilidad.
- Documentación de la comunidad BC-250: https://elektricm.github.io/amd-bc250-docs/
