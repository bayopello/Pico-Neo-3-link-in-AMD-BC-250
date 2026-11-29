# Protocolo USB/DP del Pico Neo 3 Link en modo DisplayPort

Fuentes:

- **(E)** análisis estático de **PICO Link 1.2.9.1**, instalado en el PC Windows.
- **(V)** verificado en vivo en **Bazzite / BC-250** el 2026-11-26 (`resultados/`, sesión de Linux).

| Fichero | Tamaño | SHA-256 |
|---|---|---|
| `PICO Link.exe` (1.2.9.1, 2023-03-31) | 2 153 216 | `5fa3ce055ebffbfedf9711245a828a295fa17cab12afd7c93e80d13dd04f2694` |
| `driver\bin\win64\driver_pico.dll` | 667 904 | `b8a3e96d3be6fab080d6aeed28911913d2aa39daa60caaa6abe7a49eca2e9594` |
| `driver\bin\win64\hidapi.dll` | 28 416 | `f6db35d6014ff626a9387174b24ec03486cb64584963f7b42e66bd6e5a93882e` |

## 1. Dispositivo USB (V)

```
2d40:0016  "Pico" / "MTP _SN:…"   USB 2.10 High Speed, bcdDevice 4.19, 4 interfaces:
  if0 Audio Control          (altavoz + micrófono)
  if1 Audio Streaming  EP 0x01 OUT isoc 200 B   PCM 2 ch 16 bit 48 kHz   -> altavoces del visor
  if2 Audio Streaming  EP 0x81 IN  isoc 200 B   PCM 2 ch 16 bit 48 kHz   -> micrófono
  if3 HID 3/0/0        EP 0x82 IN interrupt 64 B, EP 0x02 OUT interrupt 64 B, bInterval 4 (1 ms)
report descriptor (29 B): 05 01 09 00 a1 01 85 aa 15 00 25 ff 19 01 29 08 95 3f 75 08 81 02 19 01 29 08 91 02 c0
  -> Input ID 0xAA 63 B y Output ID 0xAA 63 B   (hidraw: 64 bytes con el ID delante, en ambos sentidos)
```

- El sonido del modo DP va por **USB Audio**, no por el DP: el EDID declara `SAD count 0`.
- **No** hay ADB, AOA ni bulk vendor-specific (E). PICO Link usa hidapi (`hid_open(0x2D40, 0x0016)` en `0x14000e08d`, y en el driver en `0x18002672f`).
- `driver.vrdrivermanifest` `"hmd_presence": ["11584.*","22.*"]` es 0x2D40/0x0016 en decimal.
- En todo lo analizado no hay cifrado, firma ni reto-respuesta.

Notación: en un informe de entrada, `byte0 = 0xAA` y **P[0..62] = bytes 1..63**. `tipo = P[1] >> 5`, `sub = P[1] & 0x1F`.

## 2. PC → visor: los únicos 4 comandos que existen (E)

| Payload tras `0xAA` | Quién | Qué es |
|---|---|---|
| `64 64 72 72 RR` | `PICO Link.exe` (`0x14000fb40`, `0x14000e51e`) | Frecuencia DP: `RR = 0x48` (72 Hz) / `0x5A` (90 Hz). (V) aceptado. |
| `00 00` | driver, al arrancar el hilo HID (`0x1800268d6`) | Pedir el chaperone |
| **`00 01`** | driver, `0x180025f3f`, **al completar el chaperone** | **"request sensor"**: log *"get chaperone data end request sensor"*. Desde aquí el visor manda poses. |
| `01 00 00 00` + f32 duración (≥0,1 s) + f32 frecuencia (≤1,0) + f32 amplitud (0..1) + `P[16]` mano (0 izq., 1 der.) | driver, `0x18003ddd2`, evento `VREvent_Input_HapticVibration` (0x6A4) | Vibración |

`P[0]` funciona como código de comando: `0x00` chaperone/sensor, `0x01` háptica, `0x64` frecuencia.
**No hay ningún comando "entra en modo DP"**: se activa en la app PICO Link del visor.

## 3. Visor → PC

| tipo (`P[1]>>5`) | Manejador (E) | Visto en Bazzite (V) |
|---|---|---|
| 0 | `0x180026e60` | Pose del HMD. **No llega sin "request sensor".** |
| 1 / 2 | `0x1800274b0` | Mando izquierdo / derecho (ídem) |
| 3 | `0x180027ef0` | **Estado**, ~1 Hz: `codigo=1` justo tras enumerar el USB, `codigo=2` con el enlace DP arriba |
| 4 | en línea en `0x180025a90` | **Chaperone en bucle continuo**, ~200 Hz |

### 3.1 Pose (tipos 0, 1, 2) (E + V 2026-11-27)

Transcrita campo a campo hasta `DriverPose_t` (`0x180024913…0x180024a2f`):

| Bytes de P | Codificación | Campo |
|---|---|---|
| 2–17 | 4 × float32 LE | quaternion **x, y, z, w** |
| 18–29 | 3 × float32 LE | posición x, y, z (m) |
| 30–35 | 3 × int16 **BE** ÷ 1000 | velocidad lineal (m/s) |
| 36–41 | 3 × int16 BE ÷ 100 | aceleración (m/s²) |
| 42–47 | 3 × int16 BE ÷ 100 | velocidad angular (rad/s) |
| 48–53 | ver tabla de botones | mandos: botones, gatillo, grip, joystick (van a `0x18003d610`) |
| 54–61 | uint64 BE | marca de tiempo del visor |

**Verificado (V):** tras `AA 00 01` llegan HMD, MANDO_I y MANDO_D a **~250 Hz cada uno**, |q| = 1,000.
Con el visor puesto: y ≈ 1,66 m y velocidad angular viva. En los mandos `sub` = `0x02` y P[62] = `0x3c` todo el rato
(probablemente conectado / batería; sin confirmar).

Botones de los mandos, `E[i]` = P[48+i] (dumps `linux/poses.tsv` … `poses4.tsv`, 2026-11-27). Iguales en los dos mandos:

| Byte | Bit / valor | Mando derecho | Mando izquierdo |
|---|---|---|---|
| E0 | `0x01` | grip pulsado a fondo (aparece cuando E5 ≈ `0xff`) | igual |
| E0 | `0x10` | **home** (botón Pico) | igual |
| E0 | `0x20` | **menú** (por descarte: el otro botón del frontal) | igual |
| E1 | `0x01` | **A** | **X** |
| E1 | `0x04` | **B** | **Y** |
| E1 | `0x10` | **clic del joystick** | igual |
| E1 | `0x40` | gatillo pulsado (va con E4 > 0) | igual |
| E2 | uint8, centro `0x80` | **joystick Y**: arriba = `0xff` | igual |
| E3 | uint8, centro `0x80` | **joystick X**: derecha = `0xff` | igual |
| E4 | `0x00`–`0xff` | **gatillo analógico** | igual |
| E5 | `0x00`–`0xff` | **grip analógico** | igual |

Vibración `aa 01 …` (`pico_dp.py vibrate`): **verificada en los dos mandos**. P[16] (byte 17 del informe) = `01` derecho, `00` izquierdo.

Ejes del joystick confirmados en `poses3.tsv` y `poses4.tsv` (derecha → E3 = 255, arriba → E2 = 255).
Ojo: Y va **antes** que X en el paquete. Para OpenVR: x = (E3 − 128)/127, y = (E2 − 128)/127.
No apareció ningún bit capacitivo ("tocado").

### 3.2 Estado (tipo 3)

- `sub` es el código de estado. Por ahora solo hay hipótesis basadas en lo observado:
  **1** = USB listo, enlace DP aún no; **2** = DP listo, esperando "request sensor".
- `P[4..51]`: 12 float32 que el driver trata como "offsets" para los IPD 0,058 / 0,063 / 0,069 m
  (`0x180027ef0` → `0x180022540`, log `set offset ipd=…offset0..11`). En tu visor son **constantes**:
  `(-0.0553,-0.5864,0.1679,-0.6633) (0.1638,-0.5399,-0.0230,-0.9153) (0.3972,-0.4073,-0.1307,-0.6366)`.
  No son quaternions (|q| ≠ 1). Probablemente son parámetros ópticos por IPD y entran en el modelo de distorsión/proyección (pendiente).
- `P[52..62]` repite bytes anteriores: es basura del búfer.

### 3.3 Chaperone (tipo 4): formato y sincronización (V + E)

```
P[1]    = 0x80 (tipo 4, sub 0)
P[2..3] = total de puntos, BE16            (tu visor: 73 = 72 + cierre)
P[4..5] = índice del primer punto, BE16    (0, 7, 14 … 70)
P[6..]  = hasta 7 puntos × (x, z) float32 LE, metros     P[62] = 0
```

- **(V)** Sin respuesta, el visor repite los 11 paquetes en bucle (`70 → 0 → 7 …`), uno cada 5 ms, sin fin y sin mandar nada más.
  Tu polígono es un círculo de radio 1,18–1,22 m y 4,52 m²: el límite estacionario.
- **(E)** El driver hace lo siguiente:
  1. Copia los puntos en `buffer[start]` y marca un flag por punto (`chaperone alllen=%d, this_len=%d, bufindex=%d`).
  2. `CheckGetAllData` (`0x18000ff30`) exige los `total` flags (`CheckGetAllData false index %d`).
  3. Con todos, marca hecho (`+0x13a4`, ignora más tipo 4), avisa a su hilo (`PostThreadMessageW 0x4C9`)
     y **envía `AA 00 01`** ("request sensor").
- **(V, emulado)** Con los paquetes reales de tu dump, `pico_dp.py handshake` completa el chaperone en 11 paquetes (~55 ms) y envía `AA 00 01`.
  **Falta confirmarlo con el visor real.**

## 4. Pantalla (V)

- EDID: PNP **`PIR`**, producto **`0x0008`**, "Pico Neo3 Pr", EDID 1.4.
  - El bloque base no tiene DTD. Lleva una extensión **DisplayID 1.2** (primary use 0) con un único timing Type I:
    `1920x3664 @ 72,00 Hz, 566,01 MHz, H 1920/1980/1984/2024, V 3664/3824/3826/3884`.
  - Solo anuncia 72 Hz.
- **Panel portrait 1920×3664**: los dos ojos apilados, probablemente 1920×1832 cada uno.
- **BC-250 (DCN 2.0.1):** `optc201_validate_timing()` exige `min_h_sync_width = 8`. Con hsync = 4, amdgpu poda el modo
  ("Controller validation failure") y deja 640×480.
  - Arreglo en el EDID: hsync +60/4 → **+56/8**; el total, el back porch, el reloj y los 72 Hz no cambian.
  - `pico_edid.py make-hmd` lo hace solo (`--min-hsync 8`), y produce byte a byte el EDID que ya funciona.
- Enlace: **4 lanes HBR2**. 72 Hz pide ~13,6 Gbps a 24 bpp, así que **no hace falta DSC**.
- **amdgpu:** `echo detect > status` no relee el EDID. Para aplicar `edid_override` hay que hacer `trigger_hotplug` en debugfs o volver a enchufar.
- **(E)** En Windows, el driver compone y distorsiona con una **malla de vértices generada en la CPU** y presenta en direct mode NVIDIA/AMD.
  El modelo de lente está en `DpHmdDriver::ComputeDistortion` (§4.1); los 12 floats del ESTADO (§3.2) son sus offsets por IPD.

### 4.1 Modelo de lente (E, `driver_pico.dll` 0x180022600 + 0x180021b50; V en SteamVR Linux 2026-11-27)

- `GetProjectionRaw`: **±1,07** en los cuatro lados (≈ 93,9° por ojo, simétrico).
- `GetEyeOutputViewport`: 1920×1832 por ojo. Con SteamVR ≥ 1.21.8 (lee `lastVersionNotice`): **ojo derecho arriba** (y = 0), izquierdo abajo.
- `GetRecommendedRenderTargetSize`: 1920 × 1832 × 1,5.
- Panel 120,3624 × 63,07 mm; focal 0,040326 m. ESTADO → offsets `(a,b,c,d)` por IPD: `f[0..3]` 58 mm, `f[4..7]` 63, `f[8..11]` 69
  (si `f[4..7]` ≈ 0, todos usan `f[0..3]`). Desplazamiento extra: +0,04154 (IPD ≤ 0,06), −0,04985 (IPD > 0,065), 0 si no.

```
xu = 1 − fU ;  yv = 0,5 + (1832/1920)·(0,5 − fV)
izq: xu −= b/63,07·0,969858 ;  yv += (2a/120,3624 − shift)·0,969858
der: xu −= d/63,07·0,969858 ;  yv += (2c/120,3624 + shift)·0,969858
k = 960 · 0,1203624/3664 / 0,040326 ;  X = (2yv − 1)·k ;  Y = (1 − 2xu)·k ;  t = X² + Y²
G(t) = 1 + 0,346444t + 0,548571t² + 0,012183t³ + 0,321964t⁴ + 0,80845t⁵ + 1,781837t⁶ + 2,5e-5t⁷ + 0,725699t⁸ + 0,739226t⁹ + 0,752608t¹⁰
R = G·(0,997106 − 0,007057t − 0,007586√t) ;  B = G·(1,006197 + 0,01459t + 0,01529√t)
uv_c = (0,5·(1 + X·s_c/1,07), 0,5·(1 + Y·s_c/1,07))
```
Implementado en `steamvr/src/driver_picodp.cpp` (`PicoDistortion`). **(V)** imagen correcta y alineada en el visor.

## 5. Secuencia completa de arranque en Linux

1. **En el visor:** app PICO Link → modo DP. El USB enumera `2d40:0016` (ESTADO 1).
2. **PC:** EDID override non-desktop + hsync 8, con `pico-edid-override@` y `trigger_hotplug`.
3. **PC → visor:** `AA 64 64 72 72 48` (72 Hz).
4. Cuando sube el enlace DP (ESTADO 2), el visor empieza el bucle del chaperone. El PC reúne los 73 puntos.
5. **PC → visor:** `AA 00 01` ("request sensor") → poses tipo 0/1/2.
   El futuro driver (OpenVR `.so` o Monado) debe hacer los pasos 3–5 **él mismo**, con el hidraw abierto,
   o abrir el hidraw cuando `pico_dp.py handshake` ya lo haya hecho.
