#!/usr/bin/env python3
"""picovr: arranca y configura el PICO Neo 3 Link (modo DP) con SteamVR en Bazzite/BC-250.

  picovr.py status                     diagnostico: visor, DP, monitor virtual, SteamVR, OpenXR, audio
  picovr.py prepare                    deja todo listo (audio, OpenXR, modo seguro, monitor virtual)
  picovr.py start [JUEGO]              prepare + SteamVR (+ juego: appid o parte del nombre)
  picovr.py stop                       cierra SteamVR sin provocar el modo seguro
  picovr.py games                      juegos VR instalados y su configuracion
  picovr.py setup JUEGO [--vd 1920x1080 | --no-vd]   escritorio virtual de Wine para un juego Proton

Todo lo aprendido en la sesion del 2026-11-27 (ver README.md, seccion "Jugar"). Sin dependencias.
"""
import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
STEAM = os.path.join(HOME, ".local/share/Steam")
STEAMAPPS = os.path.join(STEAM, "steamapps")
STEAMVR = os.path.join(STEAMAPPS, "common/SteamVR")
VRSETTINGS = os.path.join(STEAM, "config/steamvr.vrsettings")
LOGS = os.path.join(STEAM, "logs")
OPENXR_ACTIVE = os.path.join(HOME, ".config/openxr/1/active_runtime.json")
OPENXR_STEAMVR = os.path.join(STEAMVR, "steamxr_linux64.json")
DRIVER_DIR = os.path.join(HOME, ".local/share/pico-dp/steamvr/picodp")
STEAMVR_APPID = "250820"


def find_card():
    """Tarjeta amdgpu con salida DP (card1 en Bazzite; PICO_DP_CARD=cardN para forzarla)."""
    if os.environ.get("PICO_DP_CARD"):
        return os.environ["PICO_DP_CARD"]
    for c in sorted(glob.glob("/sys/class/drm/card[0-9]")):
        drv = os.path.basename(os.path.realpath(c + "/device/driver"))
        if drv == "amdgpu" and glob.glob(c + "-DP-*"):
            return os.path.basename(c)
    return "card1"


CARD = find_card()
HMD_CONN, VMON_CONN = CARD + "-DP-1", CARD + "-DP-2"
VR_MARKERS = ("openvr_api.dll", "openvr_api.so", "libopenvr_api.so", "openxr_loader.dll", "libopenxr_loader.so",
              "UnityOpenXR.dll", "OVRPlugin.dll", "vrclient", "XRSDKOpenVR.dll")
NOT_GAMES = {"228980", "250820", "1070560", "1391110", "1628350", "1493710", "2180100", "961940", "3658110"}

OK, WARN, BAD = "\033[32mOK\033[0m", "\033[33m!!\033[0m", "\033[31mXX\033[0m"
QUIET = False


def say(*a):
    if not QUIET:
        print(*a, flush=True)


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def read(path, default=""):
    try:
        with open(path, errors="replace") as f:
            return f.read()
    except OSError:
        return default


# ------------------------------------------------------------------ estado del sistema
def headset_usb():
    for d in glob.glob("/sys/bus/usb/devices/*"):
        if read(d + "/idVendor").strip() == "2d40" and read(d + "/idProduct").strip() == "0016":
            return True
    return False


def drm(conn):
    base = "/sys/class/drm/" + conn
    if not os.path.isdir(base):
        return None
    try:
        edid = open(base + "/edid", "rb").read()
    except OSError:
        edid = b""
    return {"status": read(base + "/status").strip(), "enabled": read(base + "/enabled").strip(),
            "modes": read(base + "/modes").split(), "edid": edid}


def pgrep(pattern):
    r = run(["pgrep", "-f", pattern])
    return [int(p) for p in r.stdout.split()] if r.returncode == 0 else []


def steamvr_running():
    return bool(pgrep("SteamVR/bin/linux64/vrserver"))


def compositor_running():
    return bool(pgrep("SteamVR/bin/linux64/vrcompositor"))


def vram_mb():
    d = "/sys/class/drm/%s/device/" % CARD
    try:
        tot = int(read(d + "mem_info_vram_total")) // 1048576
        used = int(read(d + "mem_info_vram_used")) // 1048576
        return tot, used
    except ValueError:
        return 0, 0


VRAM_NEEDED_MB = 160  # 3 buferes del visor (1920x3664x4 = 28 MB) + compositor + margen

# La BC-250 comparte 16 GB entre CPU y GPU. Half-Life: Alyx llego a usar ~6.5 GB de GTT + 2.8 GB de
# proceso y se congelo al cargar zona nueva con 258 MB libres (2026-12-03). Por debajo de esto, avisar.
RAM_WANTED_MB = 9000


def ram_avail_mb():
    for line in read("/proc/meminfo").splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) // 1024
    return 0


# Ventanas de Steam que se pueden cerrar sin cerrar Steam (sigue en la bandeja y lanza por steam://).
STEAM_WINDOWS = ("Steam", "Amigos y chat", "Friends List", "Lista de amigos")


def close_steam_windows():
    r = run(["wmctrl", "-l"])
    if r.returncode != 0:
        return "wmctrl no disponible: ventanas de Steam sin tocar"
    closed = []
    for line in r.stdout.splitlines():
        parts = line.split(None, 3)
        if len(parts) == 4 and parts[3].strip() in STEAM_WINDOWS:
            run(["wmctrl", "-ic", parts[0]])
            closed.append(parts[3].strip())
    if not closed:
        return "ventanas de Steam: ninguna abierta"
    return "ventanas de Steam cerradas (Steam sigue en la bandeja): %s" % ", ".join(closed)


def leftover_games():
    """Juegos lanzados por Steam que siguen vivos (p. ej. colgados) y ocupan VRAM."""
    out = []
    for line in run(["pgrep", "-af", "reaper SteamLaunch AppId="]).stdout.splitlines():
        m = re.search(r"AppId=(\d+)", line)
        if m and m.group(1) != STEAMVR_APPID:
            out.append(m.group(1))
    return sorted(set(out))


def x_monitors():
    r = run(["xrandr", "--listmonitors"])
    m = re.search(r"Monitors:\s*(\d+)", r.stdout)
    return int(m.group(1)) if m else -1


def default_sink():
    return run(["pactl", "get-default-sink"]).stdout.strip()


def pico_audio():
    sinks = run(["pactl", "list", "short", "sinks"]).stdout
    srcs = run(["pactl", "list", "short", "sources"]).stdout
    sink = next((l.split()[1] for l in sinks.splitlines() if "Pico" in l), None)
    src = next((l.split()[1] for l in srcs.splitlines() if "Pico" in l and "monitor" not in l), None)
    return sink, src


def vrsettings():
    try:
        return json.load(open(VRSETTINGS))
    except (OSError, ValueError):
        return {}


def safe_mode_blocks():
    return [k for k, v in vrsettings().items() if isinstance(v, dict) and v.get("blocked_by_safe_mode")]


def driver_registered():
    p = os.path.join(HOME, ".config/openvr/openvrpaths.vrpath")
    try:
        return DRIVER_DIR in json.load(open(p)).get("external_drivers", [])
    except (OSError, ValueError):
        return False


def openxr_is_steamvr():
    return os.path.realpath(OPENXR_ACTIVE) == os.path.realpath(OPENXR_STEAMVR)


# ------------------------------------------------------------------ juegos
def manifests():
    libs = [STEAMAPPS]
    vdf = read(os.path.join(STEAMAPPS, "libraryfolders.vdf"))
    for p in re.findall(r'"path"\s+"([^"]+)"', vdf):
        sa = os.path.join(p, "steamapps")
        if os.path.isdir(sa) and os.path.realpath(sa) not in map(os.path.realpath, libs):
            libs.append(sa)
    out = []
    for lib in libs:
        for m in glob.glob(os.path.join(lib, "appmanifest_*.acf")):
            t = read(m)
            g = lambda k: (re.search(r'"%s"\s+"([^"]*)"' % k, t) or [None, ""])[1]
            out.append({"appid": g("appid"), "name": g("name"), "dir": os.path.join(lib, "common", g("installdir")),
                        "lib": lib})
    return out


def is_vr(game, cache={}):
    if game["appid"] in cache:
        return cache[game["appid"]]
    found = False
    for root, dirs, files in os.walk(game["dir"]):
        if root[len(game["dir"]):].count(os.sep) > 5:
            dirs[:] = []
            continue
        if any(f in VR_MARKERS for f in files):
            found = True
            break
    cache[game["appid"]] = found
    return found


def is_tool(g):
    return g["appid"] in NOT_GAMES or re.match(r"(Proton|Steam Linux Runtime|Steamworks|SteamVR)", g["name"]) is not None


def vr_games():
    return sorted((g for g in manifests() if not is_tool(g) and is_vr(g)), key=lambda g: g["name"].lower())


def find_game(q):
    gs = manifests()
    for g in gs:
        if g["appid"] == q:
            return g
    m = [g for g in gs if q.lower() in g["name"].lower() and not is_tool(g)]
    if len(m) == 1:
        return m[0]
    if not m:
        sys.exit("no encuentro el juego '%s' (prueba: picovr.py games)" % q)
    sys.exit("'%s' es ambiguo: %s" % (q, ", ".join("%s (%s)" % (g["name"], g["appid"]) for g in m)))


def prefix(game):
    return os.path.join(game["lib"], "compatdata", game["appid"], "pfx")


def is_proton(game):
    return os.path.isdir(prefix(game)) or any(f.lower().endswith(".exe") for f in os.listdir(game["dir"])) \
        if os.path.isdir(game["dir"]) else False


def game_running(game):
    return bool(pgrep("AppId=%s( |$)" % game["appid"]))


REG_EXPLORER = "[Software\\\\Wine\\\\Explorer]"
REG_DESKTOPS = "[Software\\\\Wine\\\\Explorer\\\\Desktops]"


def reg_sections(text):
    """Devuelve lista de (cabecera, lineas) del user.reg de Wine."""
    secs, cur, lines = [], None, []
    for line in text.splitlines():
        if line.startswith("["):
            secs.append((cur, lines))
            cur, lines = line, []
        else:
            lines.append(line)
    secs.append((cur, lines))
    return secs


def get_vd(game):
    t = read(os.path.join(prefix(game), "user.reg"))
    on = res = None
    for head, lines in reg_sections(t):
        if head and head.split("]")[0] + "]" == REG_EXPLORER:
            on = any(l.startswith('"Desktop"=') for l in lines)
        if head and head.split("]")[0] + "]" == REG_DESKTOPS:
            for l in lines:
                if l.startswith('"Default"='):
                    res = l.split("=", 1)[1].strip('"')
    return res if on else None


def set_vd(game, res):
    reg = os.path.join(prefix(game), "user.reg")
    if not os.path.exists(reg):
        sys.exit("%s no tiene prefijo Proton todavia: lanzalo una vez desde Steam y vuelve a probar" % game["name"])
    if game_running(game):
        sys.exit("%s esta en marcha: cierralo antes (Wine sobrescribe user.reg al salir)" % game["name"])
    t = read(reg)
    bak = reg + ".bak-picovr"
    if not os.path.exists(bak):
        shutil.copy2(reg, bak)
    out = []
    for head, lines in reg_sections(t):
        key = head.split("]")[0] + "]" if head else None
        if key in (REG_EXPLORER, REG_DESKTOPS):
            lines = [l for l in lines if not l.startswith('"Desktop"=') and not l.startswith('"Default"=')]
            if not [l for l in lines if l.strip() and not l.startswith("#")]:
                continue  # seccion vacia: fuera
        if head:
            out.append(head)
        out.extend(lines)
    text = "\n".join(out).rstrip("\n") + "\n"
    if res:
        stamp = int(time.time())
        text += '\n%s %d\n#time=1dc5f8e00000000\n"Desktop"="Default"\n' % (REG_EXPLORER, stamp)
        text += '\n%s %d\n#time=1dc5f8e00000000\n"Default"="%s"\n' % (REG_DESKTOPS, stamp, res)
    with open(reg, "w") as f:
        f.write(text)


def launch_options(game):
    """Opciones de lanzamiento del juego (localconfig.vdf de Steam), solo lectura."""
    for lc in glob.glob(os.path.join(STEAM, "userdata/*/config/localconfig.vdf")):
        t = read(lc)
        i = t.find('"%s"\n' % game["appid"])
        while i >= 0:
            blk = t[i:i + 4000]
            m = re.search(r'"LaunchOptions"\s+"((?:[^"\\]|\\.)*)"', blk.split("\n\t\t\t\t\t}")[0])
            if m:
                return m.group(1).replace('\\"', '"')
            i = t.find('"%s"\n' % game["appid"], i + 1)
    return ""


# ------------------------------------------------------------------ acciones
def ensure_audio():
    sink, src = pico_audio()
    if not sink:
        return "sin audio USB del visor (¿visor desconectado?)"
    run(["pactl", "set-default-sink", sink])
    if src:
        run(["pactl", "set-default-source", src])
    return "salida/entrada por defecto = visor"


def ensure_openxr():
    if openxr_is_steamvr():
        return "OpenXR -> SteamVR"
    os.makedirs(os.path.dirname(OPENXR_ACTIVE), exist_ok=True)
    if os.path.lexists(OPENXR_ACTIVE):
        bak = OPENXR_ACTIVE + ".bak-picovr"
        if not os.path.lexists(bak):
            os.rename(OPENXR_ACTIVE, bak)
        else:
            os.unlink(OPENXR_ACTIVE)
    os.symlink(OPENXR_STEAMVR, OPENXR_ACTIVE)
    return "OpenXR -> SteamVR (activado)"


def clear_safe_mode():
    if steamvr_running():
        return "SteamVR abierto: no toco el modo seguro"
    d = vrsettings()
    cleared = [k for k, v in d.items() if isinstance(v, dict) and v.pop("blocked_by_safe_mode", None) is not None]
    if cleared:
        with open(VRSETTINGS, "w") as f:
            json.dump(d, f, indent=3)
        return "modo seguro quitado: " + ", ".join(cleared)
    return "sin bloqueos de modo seguro"


def ensure_vmon():
    d = drm(VMON_CONN)
    if not d or d["status"] != "connected":
        return "monitor virtual no activo (sudo pico_vmon.py on, o instala pico-virtual-monitor.service)"
    if x_monitors() < 1 or d["enabled"] != "enabled":
        r = run(["xrandr", "--output", "DP-2", "--mode", "1920x1080", "--pos", "0x0", "--primary"])
        if r.returncode:
            return "no pude encender DP-2 en X11: " + r.stderr.strip()
        return "monitor virtual encendido en X11"
    return "monitor virtual activo"


KDE_MODULES = ("kscreen", "colord")  # reconfiguran RandR cuando SteamVR toma el visor -> visor en negro
KDE_STATE = os.path.join(HOME, ".local/state/pico-dp/kded-unloaded")


def qdbus(*args):
    q = shutil.which("qdbus6") or shutil.which("qdbus") or shutil.which("qdbus-qt6")
    if not q:
        return None
    return run([q, "org.kde.kded6", "/kded"] + list(args)).stdout


def kde_pause():
    """Descarga kscreen/colord de kded6 durante la sesion VR (se recuerdan para reactivarlos)."""
    loaded = (qdbus("org.kde.kded6.loadedModules") or "").split()
    stopped = [m for m in KDE_MODULES if m in loaded]
    for m in stopped:
        qdbus("org.kde.kded6.unloadModule", m)
    if stopped:
        os.makedirs(os.path.dirname(KDE_STATE), exist_ok=True)
        prev = read(KDE_STATE).split()
        with open(KDE_STATE, "w") as f:
            f.write(" ".join(sorted(set(prev + stopped))))
        return "KDE: pausados %s mientras dura el VR" % ", ".join(stopped)
    return "KDE: kscreen/colord ya pausados" if read(KDE_STATE).strip() else "KDE: nada que pausar"


def kde_resume():
    mods = read(KDE_STATE).split()
    for m in mods:
        qdbus("org.kde.kded6.loadModule", m)
    if os.path.exists(KDE_STATE):
        os.unlink(KDE_STATE)
    return "KDE: reactivados %s" % ", ".join(mods) if mods else ""


VMON_BIN = "/usr/local/bin/pico_vmon.py"


def vmon_set(on):
    """Enciende/apaga el monitor virtual DP-2 a nivel de kernel (sudo sin contrasena, ver sudoers)."""
    r = run(["sudo", "-n", VMON_BIN, "on" if on else "off"])
    if r.returncode:
        return False, (r.stderr.strip() or r.stdout.strip()).splitlines()[-1:] or ["?"]
    if on:
        time.sleep(1.5)
        run(["xrandr", "--output", "DP-2", "--mode", "1920x1080", "--pos", "0x0", "--primary"])
    return True, []


def vmon_off_for_vr():
    """La BC-250 deja el visor en negro si DP-2 esta activo a la vez: se apaga durante el VR."""
    d = drm(VMON_CONN)
    if not d or d["status"] != "connected":
        return "monitor virtual apagado (bien para el VR)"
    ok, err = vmon_set(False)
    if ok:
        os.makedirs(os.path.dirname(VMON_STATE), exist_ok=True)
        open(VMON_STATE, "w").write("1")
        return "monitor virtual apagado durante el VR (se reenciende al cerrar)"
    # sin sudo -n: al menos apagarlo en X11 y pausar KDE para que no lo reencienda
    run(["xrandr", "--output", "DP-2", "--off"])
    return "AVISO: sin permiso sudo para pico_vmon (%s); DP-2 solo apagado en X11: %s" % (err[0], kde_pause())


def vmon_restore():
    if not os.path.exists(VMON_STATE):
        return ""
    os.unlink(VMON_STATE)
    ok, err = vmon_set(True)
    return "monitor virtual reencendido" if ok else "no pude reencender el monitor virtual: %s" % err[0]


VMON_STATE = os.path.join(HOME, ".local/state/pico-dp/vmon-was-on")


def prepare(for_vr=True):
    msgs = [ensure_audio(), ensure_openxr(), clear_safe_mode()]
    msgs.append(vmon_off_for_vr() if for_vr else ensure_vmon())
    if for_vr:
        msgs.append(close_steam_windows())
    if not driver_registered():
        msgs.append("AVISO: el driver picodp no esta registrado (steamvr/install.sh)")
    for m in msgs:
        say("  -", m)
    return msgs


def log_since(path, t0, pattern):
    """Lineas del log de SteamVR posteriores a t0 que casan con pattern."""
    out = []
    for line in read(path).splitlines()[-3000:]:
        m = re.match(r"\w{3} (\w{3} \d+ \d{4} \d\d:\d\d:\d\d)", line)
        if not m:
            continue
        try:
            ts = time.mktime(time.strptime(m.group(1), "%b %d %Y %H:%M:%S"))
        except ValueError:
            continue
        if ts >= t0 - 1 and re.search(pattern, line):
            out.append(line)
    return out


def steam_url(url):
    subprocess.Popen(["steam", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                     start_new_session=True)


def start_steamvr(timeout=60):
    """Lanza SteamVR por Steam y espera al direct mode. Recupera el modo seguro una vez."""
    for attempt in (1, 2):
        if compositor_running():
            say("  - SteamVR ya esta en marcha")
            return True
        t0 = time.time()
        say("  - lanzando SteamVR..." + (" (segundo intento)" if attempt == 2 else ""))
        steam_url("steam://rungameid/" + STEAMVR_APPID)
        deadline = t0 + timeout
        while time.time() < deadline:
            time.sleep(2)
            if log_since(os.path.join(LOGS, "vrserver.txt"), t0, r"Not loading driver picodp because it was blocked"):
                say("  - SteamVR entro en modo seguro: lo cierro, desbloqueo y reintento")
                stop_steamvr(resume_kde=False)
                say("  -", clear_safe_mode())
                break
            if log_since(os.path.join(LOGS, "vrcompositor.txt"), t0, r"Headset is using direct mode"):
                say("  - SteamVR listo (direct mode en el visor)")
                return True
            if log_since(os.path.join(LOGS, "vrcompositor.txt"), t0, r"CannotDRMLeaseDisplay|VR requires direct mode"):
                say("  - el compositor no encuentra la pantalla del visor (¿EDID? picovr.py status)")
                return False
        else:
            say("  - SteamVR no ha arrancado en %d s" % timeout)
            return False
    return False


def stop_steamvr(timeout=30, resume_kde=True):
    if not pgrep("SteamVR/bin/linux64/vr"):
        if resume_kde:
            for m in (kde_resume(), vmon_restore()):
                if m:
                    say("  -", m)
        return True
    for p in pgrep("SteamVR/bin/linux64/vrmonitor"):
        try:
            os.kill(p, 15)
        except OSError:
            pass
    deadline = time.time() + timeout
    while time.time() < deadline and pgrep("SteamVR/bin/linux64/vrserver"):
        time.sleep(1)
    ok = not pgrep("SteamVR/bin/linux64/vrserver")
    say("  - SteamVR cerrado" if ok else "  - SteamVR no se cierra (sigue vrserver)")
    if ok and resume_kde:
        for m in (kde_resume(), vmon_restore()):
            if m:
                say("  -", m)
    return ok


# ------------------------------------------------------------------ comandos
def cmd_status(a):
    hm, vm = drm(HMD_CONN), drm(VMON_CONN)
    rows = [
        (headset_usb(), "visor USB (2d40:0016)", "conectado" if headset_usb() else "no aparece: ¿encendido y en modo DP?"),
        (bool(hm and hm["status"] == "connected"), "enlace DP del visor",
         "%s, modos %s" % (hm["status"], ",".join(hm["modes"]) or "-") if hm else "sin conector"),
        (bool(hm and len(hm["edid"]) >= 384), "EDID HMD (non-desktop + preferido)",
         "%d bytes" % len(hm["edid"]) if hm else "-"),
        (bool(vm and vm["status"] == "connected" and x_monitors() >= 1), "monitor virtual (DP-2)",
         "%s, X11 monitores=%d" % (vm["status"] if vm else "-", x_monitors())),
        (driver_registered(), "driver SteamVR picodp", "registrado" if driver_registered() else "steamvr/install.sh"),
        (not safe_mode_blocks(), "modo seguro de SteamVR", ", ".join(safe_mode_blocks()) or "sin bloqueos"),
        (openxr_is_steamvr(), "runtime OpenXR", os.path.realpath(OPENXR_ACTIVE) if os.path.lexists(OPENXR_ACTIVE) else "ninguno"),
        ("Pico" in default_sink(), "audio por defecto", default_sink() or "-"),
        (vram_mb()[0] - vram_mb()[1] >= VRAM_NEEDED_MB or steamvr_running(), "VRAM libre (512 MB en la BC-250)",
         "%d/%d MB usados" % (vram_mb()[1], vram_mb()[0])),
        (ram_avail_mb() >= RAM_WANTED_MB, "RAM disponible (16 GB compartidos)",
         "%d MB (recomendado >= %d para juegos grandes)" % (ram_avail_mb(), RAM_WANTED_MB)),
        (not leftover_games() or steamvr_running(), "juegos abiertos", ", ".join(leftover_games()) or "ninguno"),
        (True, "SteamVR", "en marcha" + (" (compositor activo)" if compositor_running() else "") if steamvr_running() else "cerrado"),
    ]
    for good, what, detail in rows:
        print("[%s] %-36s %s" % (OK if good else WARN, what, detail))
    return 0


def cmd_prepare(a):
    print("Preparando:")
    prepare()
    return 0


def cmd_start(a):
    game = find_game(a.game) if a.game else None
    if not headset_usb():
        print("[%s] el visor no aparece por USB: enciendelo, abre PICO Link en el visor y elige modo DP" % BAD)
        return 2
    left = [a_ for a_ in leftover_games() if not game or a_ != game["appid"]]
    if left:
        print("[%s] hay juegos abiertos (appid %s): cierralos en Steam (Detener) antes del VR;" % (WARN, ", ".join(left)))
        print("     ocupan VRAM y el visor puede quedarse en negro")
    print("Preparando:")
    prepare()
    tot, used = vram_mb()
    if tot and tot - used < VRAM_NEEDED_MB:
        print("[%s] VRAM libre %d MB (< %d): el visor puede quedarse en negro. Cierra juegos/apps o reinicia." %
              (WARN, tot - used, VRAM_NEEDED_MB))
    time.sleep(2)  # que se libere la memoria de las ventanas cerradas
    ram = ram_avail_mb()
    if ram < RAM_WANTED_MB:
        print("[%s] RAM disponible %d MB (< %d): juegos grandes como Half-Life: Alyx pueden congelarse al"
              " cargar zonas. Cierra navegador, gestor de archivos, etc., o baja la fidelidad del juego." %
              (WARN, ram, RAM_WANTED_MB))
    else:
        print("  - RAM disponible %d MB" % ram)
    if game and is_proton(game) and os.path.exists(os.path.join(prefix(game), "user.reg")) \
            and x_monitors() < 1 and not get_vd(game):
        print("  - sin monitor en X11: activo escritorio virtual para %s" % game["name"])
        set_vd(game, "1920x1080")
    print("SteamVR:")
    if not start_steamvr():
        return 3
    if game:
        print("Juego: %s (%s)" % (game["name"], game["appid"]))
        steam_url("steam://rungameid/" + game["appid"])
        print("  - lanzado. Si Steam pregunta por otra sesion de juego abierta, acepta cerrarla.")
    return 0


def cmd_stop(a):
    print("Cerrando SteamVR:")
    return 0 if stop_steamvr() else 1


def cmd_games(a):
    gs = vr_games()
    if not gs:
        print("no encuentro juegos VR instalados")
        return 0
    print("%-8s %-34s %-7s %-12s %s" % ("appid", "juego", "proton", "escritorio", "opciones de lanzamiento"))
    for g in gs:
        prot = is_proton(g)
        vd = get_vd(g) if prot else None
        lo = launch_options(g)
        print("%-8s %-34s %-7s %-12s %s" % (g["appid"], g["name"][:34], "si" if prot else "no",
                                            vd or ("-" if prot else ""), lo[:60]))
    return 0


def cmd_setup(a):
    g = find_game(a.game)
    if not is_proton(g):
        print("%s es nativo de Linux: no necesita escritorio virtual" % g["name"])
        return 0
    res = None if a.no_vd else a.vd
    set_vd(g, res)
    print("%s: escritorio virtual %s" % (g["name"], res or "desactivado"))
    lo = launch_options(g)
    if "wivrn" in lo.lower():
        print("nota: sus opciones de lanzamiento son de WiVRn (%s). Con SteamVR no hacen falta;" % lo)
        print("      puedes dejarlas o cambiarlas a %command% en Steam > Propiedades > General.")
    return 0


def main():
    global QUIET
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("prepare")
    p = sub.add_parser("start")
    p.add_argument("game", nargs="?")
    sub.add_parser("stop")
    sub.add_parser("games")
    p = sub.add_parser("setup")
    p.add_argument("game")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--vd", default="1920x1080", help="resolucion del escritorio virtual (defecto 1920x1080)")
    g.add_argument("--no-vd", action="store_true", help="quitar el escritorio virtual")
    a = ap.parse_args()
    return {"status": cmd_status, "prepare": cmd_prepare, "start": cmd_start, "stop": cmd_stop,
            "games": cmd_games, "setup": cmd_setup}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
