#!/usr/bin/env python3
"""Pico VR: ventana para usar el PICO Neo 3 Link por DP en la BC-250 de forma sencilla.

Muestra en que punto estas (escritorio / conectando / VR) y que tienes que hacer:
cambiar el cable del monitor al Pico para jugar, y del Pico al monitor para terminar.
El trabajo lo hace el servicio picovr-auto.service (picovr_auto.py); esta ventana solo
lo muestra y permite pausarlo, iniciar/cerrar el VR a mano y ver un diagnostico.
"""
import json
import os
import subprocess
import sys
import time

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QFont, QIcon
from PyQt6.QtWidgets import (QApplication, QCheckBox, QDialog, QFrame, QHBoxLayout, QLabel, QPlainTextEdit,
                             QPushButton, QVBoxLayout, QWidget)

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.expanduser("~/.local/state/pico-dp")
STATE_FILE = os.path.join(STATE_DIR, "auto.json")
PAUSE_FILE = os.path.join(STATE_DIR, "auto-paused")
REQUEST_FILE = os.path.join(STATE_DIR, "auto-request")
SERVICE = "picovr-auto.service"

# estado -> (icono, titulo, color, pasos)
VIEWS = {
    "escritorio": ("🖥️", "Modo escritorio", "#3b82f6", [
        "Para jugar en VR:",
        "1. Cierra lo que no uses (navegador, etc.): el juego y el visor comparten los 16 GB de la BC-250.",
        "2. Desenchufa el cable DP del monitor.",
        "3. Enchufa el cable del Pico: primero el DP y después el USB.",
        "4. Enciende el visor y en PICO Link elige el modo DP (cable).",
        "SteamVR se abrirá solo. Oirás un aviso cuando esté listo.",
    ]),
    "conectando": ("🔌", "Pico detectado: esperando su imagen", "#f59e0b", [
        "Ponte el visor y comprueba que PICO Link está en modo DP.",
        "Suele tardar entre 10 y 30 segundos.",
    ]),
    "arrancando": ("⏳", "Arrancando SteamVR", "#f59e0b", [
        "Ponte el visor: en unos segundos verás la sala de SteamVR.",
    ]),
    "vr": ("🥽", "VR en marcha", "#16a34a", [
        "Elige el juego desde la biblioteca de SteamVR, dentro del visor.",
        "Para terminar:",
        "1. Desenchufa el cable del Pico del PC (DP y USB).",
        "2. Vuelve a enchufar el monitor al DP.",
        "El juego y SteamVR se cierran solos y la imagen vuelve al monitor.",
    ]),
    "cerrando": ("⏳", "Cerrando la sesión VR", "#f59e0b", ["Cerrando el juego y SteamVR..."]),
    "vr_cerrado": ("⏸️", "VR cerrado", "#6b7280", [
        "Para volver a jugar, pulsa 'Iniciar VR' o desenchufa y vuelve a enchufar el Pico.",
        "Para volver al escritorio, desenchufa el Pico y enchufa el monitor.",
    ]),
    "error_enlace": ("⚠️", "El visor no da imagen", "#dc2626", [
        "1. Desenchufa el cable del Pico del PC (DP y USB).",
        "2. Espera 10 segundos.",
        "3. Enchufa primero el DP, bien apretado, y después el USB.",
        "Si sigue igual: apaga el visor del todo, enciéndelo y vuelve a elegir el modo DP.",
    ]),
    "error_vr": ("⚠️", "SteamVR no arranca", "#dc2626", [
        "Desenchufa y vuelve a enchufar el Pico, o pulsa 'Iniciar VR'.",
        "Si sigue fallando, pulsa 'Diagnóstico'.",
    ]),
    "pausado": ("⏸️", "Modo automático en pausa", "#6b7280", [
        "El VR no arrancará solo al enchufar el Pico.",
        "Activa 'Enchufar y jugar' para volver al modo automático, o usa 'Iniciar VR'.",
    ]),
    "sin_servicio": ("⛔", "El servicio automático no está en marcha", "#dc2626", [
        "Pulsa 'Activar servicio' para que el VR funcione al enchufar el Pico.",
    ]),
}


def service_active():
    return subprocess.run(["systemctl", "--user", "is-active", "--quiet", SERVICE]).returncode == 0


def read_state():
    try:
        d = json.load(open(STATE_FILE))
    except (OSError, ValueError):
        return None
    if time.time() - d.get("updated", 0) > 20:   # servicio parado o colgado
        return None
    return d


class Diag(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Diagnóstico Pico VR")
        self.resize(760, 460)
        lay = QVBoxLayout(self)
        txt = QPlainTextEdit(readOnly=True)
        txt.setFont(QFont("monospace", 10))
        lay.addWidget(txt)
        r = subprocess.run([sys.executable, os.path.join(HERE, "picovr.py"), "status"], capture_output=True,
                           text=True, timeout=60)
        out = r.stdout + r.stderr
        for code in ("\x1b[32m", "\x1b[33m", "\x1b[31m", "\x1b[0m"):
            out = out.replace(code, "")
        log = subprocess.run(["journalctl", "--user", "-u", SERVICE, "-n", "25", "--no-pager", "-o", "cat"],
                             capture_output=True, text=True).stdout
        txt.setPlainText(out + "\n--- últimos mensajes del servicio ---\n" + log)
        b = QPushButton("Cerrar")
        b.clicked.connect(self.accept)
        lay.addWidget(b)


class Win(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Pico Neo 3 VR")
        self.setWindowIcon(QIcon.fromTheme("audio-headset"))
        self.resize(560, 620)
        lay = QVBoxLayout(self)

        self.header = QFrame()
        hl = QHBoxLayout(self.header)
        self.icon = QLabel()
        self.icon.setFont(QFont("Noto Color Emoji", 40))
        self.title = QLabel()
        self.title.setFont(QFont("", 17, QFont.Weight.Bold))
        self.title.setWordWrap(True)
        hl.addWidget(self.icon)
        hl.addWidget(self.title, 1)
        lay.addWidget(self.header)

        self.msg = QLabel()
        self.msg.setWordWrap(True)
        self.msg.setFont(QFont("", 11))
        lay.addWidget(self.msg)

        self.steps = QLabel()
        self.steps.setWordWrap(True)
        self.steps.setFont(QFont("", 12))
        self.steps.setTextFormat(Qt.TextFormat.RichText)
        self.steps.setStyleSheet("QLabel{background:rgba(127,127,127,0.12);border-radius:8px;padding:12px}")
        lay.addWidget(self.steps)

        self.checks = QLabel()
        self.checks.setFont(QFont("", 11))
        self.checks.setTextFormat(Qt.TextFormat.RichText)
        lay.addWidget(self.checks)

        bl = QHBoxLayout()
        self.b_start = QPushButton("▶  Iniciar VR")
        self.b_stop = QPushButton("■  Cerrar VR")
        self.b_diag = QPushButton("🔧  Diagnóstico")
        for b in (self.b_start, self.b_stop, self.b_diag):
            b.setMinimumHeight(42)
            bl.addWidget(b)
        self.b_start.clicked.connect(lambda: self.send("start"))
        self.b_stop.clicked.connect(lambda: self.send("stop"))
        self.b_diag.clicked.connect(lambda: Diag(self).exec())
        lay.addLayout(bl)

        sl = QHBoxLayout()
        self.auto = QCheckBox("Enchufar y jugar (arranca y cierra el VR solo al conectar/desconectar el Pico)")
        self.auto.toggled.connect(self.toggle_auto)
        sl.addWidget(self.auto, 1)
        self.b_service = QPushButton("Activar servicio")
        self.b_service.clicked.connect(self.enable_service)
        sl.addWidget(self.b_service)
        lay.addLayout(sl)

        self.foot = QLabel()
        self.foot.setStyleSheet("color:gray")
        self.foot.setWordWrap(True)
        lay.addWidget(self.foot)
        lay.addStretch(1)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1000)
        self.refresh()

    def send(self, what):
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(REQUEST_FILE, "w") as f:
            f.write(what)
        self.msg.setText("Petición enviada: %s..." % ("iniciar VR" if what == "start" else "cerrar VR"))

    def toggle_auto(self, on):
        os.makedirs(STATE_DIR, exist_ok=True)
        if on and os.path.exists(PAUSE_FILE):
            os.unlink(PAUSE_FILE)
        elif not on and not os.path.exists(PAUSE_FILE):
            open(PAUSE_FILE, "w").close()

    def enable_service(self):
        subprocess.run(["systemctl", "--user", "enable", "--now", SERVICE])
        self.refresh()

    def refresh(self):
        d = read_state()
        running = service_active()
        self.b_service.setVisible(not running)
        key = d["state"] if (d and running) else "sin_servicio"
        icon, title, color, steps = VIEWS.get(key, VIEWS["sin_servicio"])
        self.icon.setText(icon)
        self.title.setText(title)
        self.header.setStyleSheet("QFrame{background:%s;border-radius:10px} QLabel{color:white}" % color)
        self.msg.setText(d.get("msg", "") if d else "")
        html = []
        for s in steps:
            bold = s.endswith(":")
            html.append("<p style='margin:4px'>%s%s%s</p>" % ("<b>" if bold else "", s, "</b>" if bold else ""))
        self.steps.setText("".join(html))

        self.auto.blockSignals(True)
        self.auto.setChecked(not os.path.exists(PAUSE_FILE))
        self.auto.blockSignals(False)
        self.auto.setEnabled(running)

        if d:
            def ok(v):
                return "<span style='color:#16a34a'>✔</span>" if v else "<span style='color:gray'>✘</span>"
            self.checks.setText("%s Monitor en el DP &nbsp;&nbsp; %s Pico por USB &nbsp;&nbsp; %s Imagen del visor"
                                " &nbsp;&nbsp; %s SteamVR" % (ok(d["monitor"]), ok(d["usb"]), ok(d["image"]),
                                                             ok(d["steamvr"])))
            vt, vu = d.get("vram") or (0, 0)
            self.foot.setText("RAM libre: %.1f GB · VRAM: %d/%d MB · Últimos eventos:\n%s" % (
                d.get("ram_mb", 0) / 1024, vu, vt, "\n".join(d.get("history", [])[-4:])))
            self.b_start.setEnabled(d["usb"] and not d["steamvr"])
            self.b_stop.setEnabled(d["steamvr"])
        else:
            self.checks.setText("")
            self.foot.setText("")
            self.b_start.setEnabled(False)
            self.b_stop.setEnabled(False)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("Pico VR")
    app.setDesktopFileName("pico-vr")
    w = Win()
    w.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
