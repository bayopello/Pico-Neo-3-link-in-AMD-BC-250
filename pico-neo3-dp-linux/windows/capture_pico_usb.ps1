<#
.SYNOPSIS
  Captura USB (USBPcap) del dialogo PICO Link <-> Pico Neo 3 Link en modo DisplayPort.

.DESCRIPTION
  Requisitos: Wireshark instalado CON el componente "USBPcap" (marcalo en el instalador,
  pide reiniciar). Ejecutar como Administrador: usa capture_pico_usb.bat.

  1. Exporta los EDID que Windows recuerda (incluido el del visor si ya lo usaste en DP).
  2. Arranca USBPcapCMD en TODOS los root hubs a la vez (no hace falta saber donde esta el visor).
  3. Te guia paso a paso y guarda marcas de tiempo (markers.csv) para alinear eventos.
  4. Para, copia logs de SteamVR / PICO Link, indica que .pcap contiene el VID 2D40 y lo comprime.

  Texto sin tildes a proposito (PowerShell 5.1 lee los .ps1 sin BOM como ANSI).

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File .\capture_pico_usb.ps1
#>
[CmdletBinding()]
param(
    [string]$OutDir = ("C:\pico_capture\" + (Get-Date -Format 'yyyyMMdd_HHmmss')),
    [int]$SnapLen = 65535,
    [int]$BufferLen = 8388608,
    [switch]$NoGuide
)
Set-StrictMode -Version 2
$ErrorActionPreference = 'Stop'
$inv = [Globalization.CultureInfo]::InvariantCulture

function Test-Admin {
    $p = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}
if (-not (Test-Admin)) {
    Write-Host 'Hace falta Administrador (USBPcap). Lanza capture_pico_usb.bat.' -ForegroundColor Red
    exit 1
}

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$markers = Join-Path $OutDir 'markers.csv'
'epoch_utc,step' | Set-Content -Encoding ASCII -Path $markers

# Windows PowerShell 5.1 + ErrorActionPreference=Stop: el stderr de un .exe aborta el script.
function Invoke-Native([scriptblock]$Block) {
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { & $Block 2>$null } finally { $ErrorActionPreference = $old }
}
function Mark([string]$step) {
    $t = ([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() / 1000.0).ToString('F3', $inv)
    ('{0},"{1}"' -f $t, ($step -replace '"', "'")) | Add-Content -Encoding ASCII -Path $markers
}
function Step([string]$text) {
    Write-Host ''
    Write-Host $text -ForegroundColor Cyan
    if ($NoGuide) { Start-Sleep -Seconds 2 } else { [void](Read-Host '   -> ENTER cuando este hecho') }
    Mark $text
}

# ------------------------------------------------------------------ 0. herramientas
$usbpcap = @(
    (Join-Path $env:ProgramFiles 'USBPcap\USBPcapCMD.exe'),
    (Join-Path ${env:ProgramFiles(x86)} 'USBPcap\USBPcapCMD.exe'),
    (Join-Path $env:ProgramFiles 'Wireshark\extcap\USBPcapCMD.exe'),
    (Join-Path $env:ProgramFiles 'Wireshark\extcap\wireshark\USBPcapCMD.exe')
) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if (-not $usbpcap) {
    Write-Host 'No encuentro USBPcapCMD.exe. Instala Wireshark marcando "USBPcap" y reinicia.' -ForegroundColor Red
    Write-Host 'https://www.wireshark.org/download.html'
    exit 1
}
$tshark = Join-Path $env:ProgramFiles 'Wireshark\tshark.exe'
if (-not (Test-Path $tshark)) { $tshark = $null }
Write-Host "USBPcapCMD: $usbpcap"
Write-Host "Salida:     $OutDir"

# ------------------------------------------------------------------ 1. EDID recordados por Windows
$edidDir = Join-Path $OutDir 'edid'
New-Item -ItemType Directory -Force -Path $edidDir | Out-Null
Write-Host ''
Write-Host 'EDID de pantallas conocidas por Windows:' -ForegroundColor Yellow
Get-ChildItem 'HKLM:\SYSTEM\CurrentControlSet\Enum\DISPLAY' -ErrorAction SilentlyContinue | ForEach-Object {
    $model = $_.PSChildName
    Get-ChildItem $_.PSPath -ErrorAction SilentlyContinue | ForEach-Object {
        $inst = $_.PSChildName -replace '[^\w\-]', '_'
        $dp = Join-Path $_.PSPath 'Device Parameters'
        $edid = $null
        try { $edid = (Get-ItemProperty -Path $dp -Name EDID -ErrorAction Stop).EDID } catch { }
        if ($edid) {
            $f = Join-Path $edidDir ('{0}_{1}.bin' -f $model, $inst)
            [IO.File]::WriteAllBytes($f, [byte[]]$edid)
            $name = ''
            for ($k = 54; $k -le 108; $k += 18) {
                if ($edid[$k] -eq 0 -and $edid[$k + 1] -eq 0 -and $edid[$k + 3] -eq 0xFC) {
                    $name = ([Text.Encoding]::ASCII.GetString([byte[]]$edid[($k + 5)..($k + 17)])).Split("`n")[0].Trim()
                }
            }
            Write-Host ('  {0,-10} {1,-18} {2}' -f $model, $name, $f)
        }
    }
}

# ------------------------------------------------------------------ 2. inventario PnP
function Save-Pnp([string]$file) {
    Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue |
        Where-Object { $_.InstanceId -match 'VID_2D40' } |
        Select-Object Status, Class, FriendlyName, InstanceId |
        Format-Table -AutoSize | Out-String -Width 300 | Set-Content -Encoding ASCII -Path (Join-Path $OutDir $file)
}
Save-Pnp 'pnp_2d40_inicio.txt'

# ------------------------------------------------------------------ 3. arrancar capturas
$ifaces = @(Invoke-Native { & $usbpcap --extcap-interfaces } | ForEach-Object {
        if ("$_" -match 'interface \{value=([^}]+)\}') { $Matches[1] } })
if ($ifaces.Count -eq 0) { $ifaces = 1..10 | ForEach-Object { "\\.\USBPcap$_" } }

$procs = @()
foreach ($i in $ifaces) {
    $n = $i -replace '^.*USBPcap', ''
    $pcap = Join-Path $OutDir ('usbpcap{0}.pcap' -f $n)
    $sets = @(
        @('-d', $i, '-o', "`"$pcap`"", '-s', $SnapLen, '-b', $BufferLen, '-A', '--capture-from-new-devices', '--inject-descriptors'),
        @('-d', $i, '-o', "`"$pcap`"", '-s', $SnapLen, '-b', $BufferLen, '-A')   # USBPcap antiguo
    )
    foreach ($argList in $sets) {
        $p = Start-Process -FilePath $usbpcap -ArgumentList $argList -PassThru -WindowStyle Hidden
        Start-Sleep -Milliseconds 800
        if (-not $p.HasExited) { break }
    }
    if (-not $p.HasExited) {
        $procs += $p
        Write-Host "  capturando $i -> $pcap" -ForegroundColor Green
    }
}
if ($procs.Count -eq 0) {
    Write-Host 'No arranco ninguna captura. Prueba: USBPcapCMD.exe -I  (y reinicia) para hubs USB 3.' -ForegroundColor Red
    exit 1
}
Mark 'captura iniciada'

# ------------------------------------------------------------------ 4. guion
Write-Host ''
Write-Host '=== Sigue los pasos. Cada ENTER guarda una marca de tiempo en markers.csv ===' -ForegroundColor Yellow
Write-Host 'AVISO: se captura TODO el USB, teclado incluido. No escribas contrasenas hasta el final.' -ForegroundColor Red
Step '1) Cierra SteamVR y PICO Link (PC) si estan abiertos.'
Step '2) Desenchufa del PC el USB del cable DP del visor. Espera 5 s.'
Step '3) Enchufa de nuevo USB + DP al PC (asi se capturan los descriptores). Enciende el visor.'
Step '4) Abre PICO Link en el PC y espera a "USB connected".'
Step '5) En el VISOR: abre la app PICO Link y activa el modo DP (pantalla negra).'
Step '6) En PICO Link (PC): boton DP azul abajo a la derecha; espera a "DP connected".'
Step '7) Si hay ajuste de frecuencia DP (72/90 Hz): cambialo una vez y vuelve al valor original.'
Step '8) Arranca SteamVR. Mueve la cabeza 10 s (giros lentos en los 3 ejes, luego quieto 3 s).'
Step '9) Mando IZQUIERDO: gatillo, grip, X, Y, menu, joystick (4 direcciones + click), uno a uno.'
Step '10) Mando DERECHO: gatillo, grip, A, B, home, joystick (4 direcciones + click), uno a uno.'
Step '11) SteamVR > Ajustes > Mandos > Probar vibracion (si existe) en cada mando.'
Step '12) Cambia el IPD fisico del visor (58/63/69 mm) y vuelve al tuyo.'
Step '13) Cierra SteamVR; luego desactiva el modo DP en el visor; luego cierra PICO Link.'

# ------------------------------------------------------------------ 5. parar y recoger
foreach ($p in $procs) { try { Stop-Process -Id $p.Id -Force -ErrorAction Stop } catch { } }
Start-Sleep -Seconds 1
Mark 'captura detenida'
Save-Pnp 'pnp_2d40_final.txt'

$steam = $null
try { $steam = (Get-ItemProperty 'HKCU:\Software\Valve\Steam' -ErrorAction Stop).SteamPath -replace '/', '\' } catch { }
if (-not $steam) { $steam = Join-Path ${env:ProgramFiles(x86)} 'Steam' }
$logDir = Join-Path $OutDir 'logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
foreach ($f in 'vrserver.txt', 'vrcompositor.txt', 'vrmonitor.txt', 'vrclient_vrcompositor.txt', 'vrclient_vrmonitor.txt') {
    $src = Join-Path (Join-Path $steam 'logs') $f
    if (Test-Path $src) { Copy-Item $src $logDir -Force }
}
$picoDir = Join-Path ${env:ProgramFiles(x86)} 'PICO Link'
foreach ($src in @((Join-Path $picoDir 'driver\bin\win64\debug.log'), (Join-Path $env:LOCALAPPDATA 'PICO Link\Logs\PICO Link.log'),
        (Join-Path $env:LOCALAPPDATA 'PICO Link\RVRPlugin.ini'), (Join-Path $env:LOCALAPPDATA 'PICO Link\assistant.ini'))) {
    if (Test-Path $src) { Copy-Item $src (Join-Path $logDir ('pico_' + (Split-Path $src -Leaf))) -Force }
}

Write-Host ''
Write-Host 'Ficheros de captura:' -ForegroundColor Yellow
$best = $null
Get-ChildItem $OutDir -Filter '*.pcap' | Sort-Object Length -Descending | ForEach-Object {
    $hit = ''
    if ($tshark) {
        $file = $_.FullName
        $addr = @(Invoke-Native { & $tshark -r $file -Y 'usb.idVendor == 0x2d40' -T fields -e usb.bus_id -e usb.device_address } |
            Where-Object { "$_".Trim() } | Select-Object -Unique)
        if ($addr.Count -gt 0) { $hit = ' <== contiene VID 2D40 (bus/addr: ' + (($addr | ForEach-Object { $_ -replace "`t", '/' }) -join ', ') + ')'; if (-not $best) { $best = $_.Name } }
    }
    Write-Host ('  {0,-18} {1,12:N0} bytes{2}' -f $_.Name, $_.Length, $hit)
}
if ($best) { Write-Host "Usa $best en Linux: analysis/analyze_pcap.sh $best" -ForegroundColor Green }
elseif (-not $tshark) { Write-Host '(sin tshark no puedo saber cual tiene el visor: copia todos; el analisis lo detecta)' }

$zip = "$OutDir.zip"
Compress-Archive -Path (Join-Path $OutDir '*') -DestinationPath $zip -Force
Write-Host ''
Write-Host "Todo comprimido en: $zip" -ForegroundColor Green
Write-Host 'Llevalo al Bazzite y ejecuta:  analysis/analyze_pcap.sh <usbpcapN.pcap> --markers markers.csv'
