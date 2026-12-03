#!/usr/bin/env python3
"""picovr_auto: modo "enchufar y jugar" del PICO Neo 3 Link (DP) en la BC-250.

Corre en segundo plano (servicio de usuario picovr-auto.service) y vigila el cable:

  monitor en el DP           -> modo escritorio, no hace nada
  enchufas el Pico (DP+USB)  -> espera la imagen del visor, prepara todo y arranca SteamVR
  desenchufas el Pico        -> cierra el juego VR y SteamVR
  vuelves a enchufar monitor -> se asegura de que el escritorio vuelve a la pantalla

Avisa con notificaciones y sonidos (sin monitor no se ve la pantalla, pero se oye).
Escribe su estado en ~/.local/state/pico-dp/auto.json para la ventana picovr_app.py.

  picovr_auto.py            bucle (lo usa el servicio)
  picovr_auto.py --once     una sola comprobacion e imprime el estado (diagnostico)
"""
import json
import os
import signal
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import picovr as pv  # noqa: E402

CONN = pv.HMD_CONN
HMD_MODE = "1920x3664"
STATE_DIR = os.path.join(pv.HOME, ".local/state/pico-dp")
STATE_FILE = os.path.join(STATE_DIR, "auto.json")
PAUSE_FILE = os.path.join(STATE_DIR, "auto-paused")      # la ventana lo crea para pausar el automatico
REQUEST_FILE = os.path.join(STATE_DIR, "auto-request")   # la ventana escribe "start" o "stop"
SOUNDS = "/usr/share/sounds/freedesktop/stereo/"

POLL = 2.0
LINK_TIMEOUT = 90     # s esperando la imagen del visor tras enchufar el USB
UNPLUG_DEBOUNCE = 6   # s sin visor antes de cerrar la sesion (el enlace parpadea al encender la imagen)

# Estados (los textos los muestra la ventana)
ESCRITORIO = "escritorio"
CONECTANDO = "conectando"
ARRANCANDO = "arrancando"
VR = "vr"
VR_CERRADO = "vr_cerrado"
ERROR_ENLACE = "error_enlace"
ERROR_VR = "error_vr"
CERRANDO = "cerrando"
PAUSADO = "pausado"


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def notify(title, body, urgency="normal", sound=None):
    log("NOTIFICACION:", title, "-", body)
    subprocess.Popen(["notify-send", "-a", "Pico Neo 3 VR", "-i", "audio-headset", "-u", urgency, title, body],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if sound:
        subprocess.Popen(["paplay", SOUNDS + sound + ".oga"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def headset_state():
    """(usb, dp_connected, imagen_ok, modos)"""
    usb = pv.headset_usb()
    d = pv.drm(CONN) or {"status": "", "modes": [], "edid": b""}
    connected = d["status"] == "connected"
    return usb, connected, connected and HMD_MODE in d["modes"], d["modes"]


def monitor_attached():
    """Un monitor normal (no el visor) en el DP."""
    d = pv.drm(CONN)
    return bool(d and d["status"] == "connected" and not pv.headset_usb() and HMD_MODE not in d["modes"])


def restore_desktop():
    """Si hay monitor en el DP pero X11 no lo usa, encenderlo."""
    if monitor_attached() and pv.x_monitors() == 0:
        out = "DP-1"
        pv.run(["xrandr", "--output", out, "--auto", "--primary"])
        log("escritorio devuelto al monitor (xrandr --output %s --auto)" % out)
        return True
    return False


def game_pids():
    """Procesos de juegos lanzados por Steam (no SteamVR), por su entorno SteamAppId."""
    me = os.getpid()
    out = {}
    for p in os.listdir("/proc"):
        if not p.isdigit() or int(p) == me:
            continue
        try:
            env = open("/proc/%s/environ" % p, "rb").read().split(b"\0")
        except OSError:
            continue
        for e in env:
            if e.startswith(b"SteamAppId=") or e.startswith(b"STEAM_COMPAT_APP_ID="):
                appid = e.split(b"=", 1)[1].decode(errors="ignore")
                if appid and appid not in ("0", pv.STEAMVR_APPID):
                    out[int(p)] = appid
                break
    return out


def close_games(timeout=8):
    pids = game_pids()
    if not pids:
        return []
    apps = sorted(set(pids.values()))
    for p in pids:
        try:
            os.kill(p, signal.SIGTERM)
        except OSError:
            pass
    deadline = time.time() + timeout
    while time.time() < deadline and any(os.path.exists("/proc/%d" % p) for p in pids):
        time.sleep(0.5)
    for p in pids:
        try:
            os.kill(p, signal.SIGKILL)
        except OSError:
            pass
    return apps


def prepare_proton_games():
    """Sin monitor en X11 los juegos Proton necesitan escritorio virtual de Wine: activarlo en todos."""
    done = []
    if pv.x_monitors() >= 1:
        return done
    for g in pv.vr_games():
        try:
            if pv.is_proton(g) and os.path.exists(os.path.join(pv.prefix(g), "user.reg")) and not pv.get_vd(g):
                pv.set_vd(g, "1920x1080")
                done.append(g["name"])
        except Exception as e:  # noqa: BLE001 - un juego raro no debe tumbar el servicio
            log("escritorio virtual %s: %s" % (g.get("name"), e))
    return done


class Auto:
    def __init__(self):
        self.state = ESCRITORIO
        self.msg = ""
        self.since = time.time()
        self.usb_since = None
        self.gone_since = None
        self.history = []
        self.desktop_check_at = 0

    def set(self, state, msg=""):
        if state != self.state or msg != self.msg:
            log("estado:", state, "-", msg)
            self.history = (self.history + ["%s  %s  %s" % (time.strftime("%H:%M:%S"), state, msg)])[-12:]
        if state != self.state:
            self.since = time.time()
        self.state, self.msg = state, msg
        self.write()

    def write(self):
        usb, conn, img, modes = headset_state()
        data = {"state": self.state, "msg": self.msg, "since": self.since, "updated": time.time(),
                "usb": usb, "dp": conn, "image": img, "modes": modes[:3],
                "steamvr": pv.steamvr_running(), "monitor": monitor_attached(),
                "ram_mb": pv.ram_avail_mb(), "vram": pv.vram_mb(), "history": self.history,
                "paused": os.path.exists(PAUSE_FILE)}
        os.makedirs(STATE_DIR, exist_ok=True)
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, STATE_FILE)

    def request(self):
        try:
            r = open(REQUEST_FILE).read().strip()
            os.unlink(REQUEST_FILE)
            return r
        except OSError:
            return ""

    # ------------------------------------------------------------ acciones
    def start_vr(self):
        self.set(ARRANCANDO, "Preparando SteamVR...")
        pv.QUIET = True
        msgs = pv.prepare()
        vd = prepare_proton_games()
        if vd:
            log("escritorio virtual activado para:", ", ".join(vd))
        log("preparado:", "; ".join(m for m in msgs if m))
        if pv.start_steamvr():
            ram = pv.ram_avail_mb()
            extra = "" if ram >= pv.RAM_WANTED_MB else \
                " Ojo: solo %.1f GB de RAM libres, los juegos grandes pueden congelarse." % (ram / 1024)
            self.set(VR, "SteamVR en marcha. Elige un juego desde el visor." + extra)
            notify("VR listo", "Ponte el visor: SteamVR está en marcha." + extra, sound="complete")
        else:
            self.set(ERROR_VR, "SteamVR no ha arrancado. Desenchufa y vuelve a enchufar el Pico, "
                               "o abre la app Pico VR > Diagnóstico.")
            notify("SteamVR no arranca", "Desenchufa y vuelve a enchufar el Pico. Si sigue, abre Pico VR > "
                   "Diagnóstico.", urgency="critical", sound="dialog-error")

    def stop_vr(self, reason):
        self.set(CERRANDO, reason)
        apps = close_games()
        if apps:
            log("juegos cerrados:", ", ".join(apps))
        pv.QUIET = True
        pv.stop_steamvr()

    # ------------------------------------------------------------ bucle
    def step(self):
        req = self.request()
        usb, conn, img, modes = headset_state()
        now = time.time()

        if os.path.exists(PAUSE_FILE) and req != "start":
            if req == "stop" and pv.steamvr_running():
                self.stop_vr("Cerrando VR (pedido desde la app)...")
            if self.state != PAUSADO:
                self.set(PAUSADO, "Modo automático en pausa. Actívalo en la app Pico VR.")
            return

        if req == "stop" and pv.steamvr_running():
            self.stop_vr("Cerrando VR (pedido desde la app)...")
            self.set(VR_CERRADO, "VR cerrado. Para volver a jugar desenchufa y enchufa el Pico, "
                                 "o pulsa 'Iniciar VR' en la app.")
            return

        # ---- sin visor
        if not usb:
            self.usb_since = None
            if self.state in (VR, ARRANCANDO) or pv.steamvr_running() and self.state != ESCRITORIO:
                if self.gone_since is None:
                    self.gone_since = now
                if now - self.gone_since >= UNPLUG_DEBOUNCE:
                    self.stop_vr("Pico desconectado: cerrando el juego y SteamVR...")
                    self.gone_since = None
                    notify("Sesión VR cerrada", "Pico desconectado. Ya puedes enchufar el monitor.",
                           sound="device-removed")
                    self.set(ESCRITORIO, "Pico desconectado. Enchufa el monitor al DP.")
                return
            self.gone_since = None
            if now >= self.desktop_check_at:
                self.desktop_check_at = now + 4
                restore_desktop()
            if self.state != ESCRITORIO:
                self.set(ESCRITORIO, "")
            else:
                self.write()
            return

        # ---- visor enchufado
        if self.usb_since is None:
            self.usb_since = now
            if self.state in (ESCRITORIO, PAUSADO):
                notify("Pico detectado", "Esperando la imagen del visor... (en PICO Link elige el modo DP)",
                       sound="device-added")
        if self.state in (VR, ARRANCANDO):
            if not conn:
                if self.gone_since is None:
                    self.gone_since = now
                if now - self.gone_since >= UNPLUG_DEBOUNCE:
                    self.stop_vr("Cable DP del Pico desconectado: cerrando SteamVR...")
                    self.gone_since = None
                    notify("Sesión VR cerrada", "Se ha perdido el DP del Pico.", sound="device-removed")
                    self.set(VR_CERRADO, "Se perdió el DP del Pico. Desenchufa también el USB y vuelve a "
                                         "enchufarlo todo para jugar.")
                return
            self.gone_since = None
            if self.state == VR and not pv.steamvr_running():
                self.set(VR_CERRADO, "Has cerrado SteamVR. Para volver a jugar desenchufa y enchufa el Pico, "
                                     "o pulsa 'Iniciar VR' en la app.")
                return
            self.write()
            return

        if self.state in (VR_CERRADO, ERROR_VR, ERROR_ENLACE) and req != "start":
            self.write()   # no relanzar solo hasta que se reconecte el visor
            return

        if img:
            self.start_vr()
            return
        waited = now - self.usb_since
        if waited > LINK_TIMEOUT and req != "start":
            self.set(ERROR_ENLACE, "El visor no da imagen (modos: %s). Desenchufa el cable del PC, espera 10 s y "
                                   "enchufa primero el DP y luego el USB." % (" ".join(modes[:2]) or "ninguno"))
            notify("El Pico no da imagen", "Desenchufa el cable del PC, espera 10 s y enchufa primero el DP y luego "
                   "el USB.", urgency="critical", sound="dialog-warning")
            return
        self.set(CONECTANDO, "Esperando la imagen del visor (%d s)... En PICO Link elige el modo DP." % waited)

    def run(self):
        log("picovr_auto en marcha")
        # Si ya habia una sesion abierta al arrancar el servicio, adoptarla.
        if pv.steamvr_running() and headset_state()[2]:
            self.state = VR
            self.usb_since = time.time()
        while True:
            try:
                self.step()
            except Exception as e:  # noqa: BLE001 - el servicio no debe morir por un fallo puntual
                log("ERROR:", repr(e))
            time.sleep(POLL)


def main():
    if "--once" in sys.argv:
        a = Auto()
        a.write()
        print(open(STATE_FILE).read())
        return 0
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    Auto().run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
