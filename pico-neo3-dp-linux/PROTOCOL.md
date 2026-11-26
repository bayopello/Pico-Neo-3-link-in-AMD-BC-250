# Protocolo USB del Pico Neo 3 Link en modo DisplayPort

Fuente: análisis estático (desensamblado) de los binarios de **PICO Link 1.2.9.1** instalados
en tu PC Windows (`desktop-k9apn4n`). Las direcciones permiten volver a comprobar cada punto.

| Fichero | Tamaño | SHA-256 |
|---|---|---|
| `PICO Link.exe` (1.2.9.1, 2023-03-31) | 2 153 216 | `5fa3ce055ebffbfedf9711245a828a295fa17cab12afd7c93e80d13dd04f2694` |
| `driver\bin\win64\driver_pico.dll` | 667 904 | `b8a3e96d3be6fab080d6aeed28911913d2aa39daa60caaa6abe7a49eca2e9594` |
| `driver\bin\win64\hidapi.dll` | 28 416 | `f6db35d6014ff626a9387174b24ec03486cb64584963f7b42e66bd6e5a93882e` |

> **Aún no verificado con el visor conectado.** Lo marcado con (?) es hipótesis.
> `pico_dp.py monitor` y la captura USB lo confirman o lo corrigen.

## 1. Transporte

- **HID estándar mediante hidapi.** `PICO Link.exe` importa `hid_enumerate/hid_open/hid_write/hid_read/hid_read_timeout`
  y `driver_pico.dll` importa `hid_open/hid_write/hid_read_timeout`.
  **No** usa ADB (no hay `adb.exe`), ni Android Open Accessory, ni WinUSB/libusb, ni bulk vendor-specific.
- **VID 0x2D40, PID 0x0016**
  - App: `hid_enumerate(0x2D40, 0x0016)` en `0x14000ebbf`; `hid_open(0x2D40, 0x0016)` en `0x14000e08d`.
  - Driver: `hid_open(0x2D40, 0x0016, NULL)` en `0x18002672f`.
  - `driver.vrdrivermanifest`: `"hmd_presence": ["11584.*", "22.*"]` son 0x2D40 y 0x0016 en decimal.
- **Informes de 64 bytes** en ambos sentidos (`hid_write(..., 0x40)`; el lector exige `== 0x40`).
  - **Salida PC → visor:** `byte0 = 0xAA` (report ID) seguido de 63 bytes de payload.
  - **Entrada visor → PC:** `byte0` = report ID (el driver lo ignora). Aquí **P[0..62] = bytes 1..63**.
- En todo lo analizado **no hay cifrado, firma ni reto-respuesta**: la petición del PC es una
  estructura fija y las poses viajan en `float`/`int16` en claro. La OpenSSL de la carpeta la usa Qt Network (HTTP).

## 2. PC → visor (son todas las llamadas a `hid_write` que existen)

| Quién | Payload tras `0xAA` | Qué es |
|---|---|---|
| `PICO Link.exe` (constructor `0x14000fb40`, envío `0x14000e51e`) | `64 64 72 72 RR` + 58×`00` | Estructura `hrd`: `data_type='d'`, `request_type='d'`, `data[0..2]='r','r',RR`. **RR = 0x5A si la frecuencia DP es 90, si no 0x48 (72)** (`0x14000e1c1`). |
| `driver_pico.dll` `0x180010570(dl=0)`, al arrancar el hilo HID (`0x1800268d6`) | `00 00` + 61×`00` | Pedir los datos del chaperone (Guardian) |
| `driver_pico.dll` `0x180010570(dl=1)`, desde el dispatcher (`0x180025f3f`) | `00 01` + … | Confirmación (ack) del chaperone |
| `driver_pico.dll` `0x18003ddd2` | 16 bytes de floats (amplitud recortada a [0,1], mínimo 0,1) | Vibración de los mandos (`enableShake`) (?) |

**No existe un comando "entra en modo DP".** El modo DP lo activa el usuario en la app PICO Link
**del visor**. La propia app de PC lo indica: *"Open PICO Link app in your headset and turn on DP mode"*.

## 3. Visor → PC

`tipo = P[1] >> 5`, `sub = P[1] & 0x1F`. El dispatcher del driver está en `0x180025a90` y el de la app en `0x14000e8ac`.

| tipo | Manejador | Contenido |
|---|---|---|
| 0 | `0x180026e60` | Pose del HMD. Al primer paquete el driver registra **`add pico_dp_hmd`** (`0x18003d5a9`). |
| 1 / 2 | `0x1800274b0` | Mando izquierdo (1) / derecho (2) |
| 3 | `0x180027ef0` (driver), `0x14000e8ac` (app) | Estado (`sub` es el código que muestra PICO Link) + offsets ópticos por IPD |
| 4 | en línea | Chaperone, en varios paquetes ("get chaperone data" / "save chaperone") |

### 3.1 Pose (tipos 0, 1, 2)

Transcrito campo a campo hasta `DriverPose_t` (`0x180024913` … `0x180024a2f`):

| Bytes de P | Codificación | Campo | En `DriverPose_t` |
|---|---|---|---|
| 2–5 · 6–9 · 10–13 · 14–17 | float32 LE | **qx · qy · qz · qw** | `qRotation.x/y/z/w` |
| 18–21 · 22–25 · 26–29 | float32 LE | posición x · y · z (m) | `vecPosition` |
| 30–35 | 3 × int16 **BE** ÷ 1000 | velocidad lineal (m/s) | `vecVelocity` |
| 36–41 | 3 × int16 BE ÷ 100 | aceleración lineal (m/s²) | `vecAcceleration` |
| 42–47 | 3 × int16 BE ÷ 100 | velocidad angular (rad/s) | `vecAngularVelocity` |
| 48–53 | ? | mandos: botones, gatillo, grip, joystick (?) | va a `0x18003d610` (UpdateController) |
| 54–61 | uint64 BE | marca de tiempo del visor | log `hmd_time_stamp` |
| 0, 62 | ? | (secuencia / cola) | — |

Los mandos usan el mismo esquema: los mismos divisores 1000/100/100 y el mismo agrupamiento.
`sub` lleva un estado (?). El mapeo de botones se obtiene con la captura (pasos 9–10 del guion)
o con `pico_dp.py monitor` pulsando botones y mirando `extra=[…]`.

### 3.2 Estado / óptica (tipo 3)

- `sub`: código de estado (`"read status from hid:"`). El significado de cada valor está **pendiente**:
  `resumen.txt` de la captura, con `markers.csv`, asocia cada cambio de código al paso del guion en que ocurrió.
- `P[4..19]`, `P[20..35]`, `P[36..51]`: 4 float32 para cada IPD físico **0,058 / 0,063 / 0,069 m**
  (constantes en `0x18008d290…298`). Si el bloque de 63 mm vale ≈0, se usa el de 58 mm para los tres.
  Log asociado: `set offset ipd=%f,offset0..offset11`.

### 3.3 Chaperone (tipo 4)

Datos del límite Guardian en varios paquetes, con `P[2..3]` como contador big-endian.
Hace falta para el límite de SteamVR; para que funcione la imagen y el tracking no es necesario.

## 4. Pantalla (lado PC en Windows)

- El driver implementa `IVRDisplayComponent_002` + `IVRDriverDirectModeComponent_007` (`"redirectsDisplay": true`).
  Compone, **distorsiona con una malla de vértices** (shaders DXBC con `POSITION/TEXCOORD`) y presenta
  en *direct mode* de NVIDIA/AMD (`"nvidai dp mode and amd dp mode all enable unsucessfully"`).
  El único pixel shader corrige el color (`VSConstantBuffer { picturesize, cutxy, bright, saturation, contrast, gamma, function }`).
- **La malla de distorsión se genera en la CPU.** El modelo de lente está en código C++ de `driver_pico.dll`
  y es el siguiente objetivo de ingeniería inversa: sin él no hay imagen correcta en ningún driver de Linux.
- Según PICO Link, 90 Hz necesita DSC: *"A graphics card supporting DSC is required to display 90Hz"*.
- En streaming, `RVRPlugin.ini` usa 1920×1920 por ojo. Esto no es necesariamente el timing DP: hay que leerlo del EDID.

## 5. Implicaciones para Linux

| Windows | Linux |
|---|---|
| `PICO Link.exe` pide 72/90 Hz y muestra estados | `pico_dp.py handshake` (este paquete) |
| `driver_pico.dll` lee `hid_read_timeout` en bucle | Leer `/dev/hidrawN` en bucle: `read()` devuelve los mismos 64 bytes |
| `hid_write([0xAA]+63)` | `write()` de los mismos 64 bytes en `/dev/hidrawN` |
| Direct mode NVAPI/AMD | DRM lease de un conector *non-desktop* (`pico_edid.py`) |
| Distorsión por malla en el driver | Por hacer: extraer el modelo y ponerlo en `ComputeDistortion` (OpenVR) o en Monado |
