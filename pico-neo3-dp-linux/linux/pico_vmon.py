#!/usr/bin/env python3
"""Monitor virtual para la BC-250 (amdgpu) usando el conector DP-2, que no tiene nada enchufado.

La BC-250 solo tiene una salida DP fisica, y la usa el visor (non-desktop). Sin monitor, X11 queda con
0 monitores: los juegos Proton/Unity no crean su ventana, el escritorio de SteamVR no tiene nada que mostrar
y el Acceso remoto de Steam captura a pocos FPS.

Solucion: forzar card1-DP-2 a "conectado" (status=on) con un EDID 1920x1080@60 cargado por debugfs.
amdgpu crea entonces un sink emulado y X11/KDE lo ven como un monitor normal.

  sudo pico_vmon.py on  [--connector card1-DP-2] [--mode 1920x1080]
  sudo pico_vmon.py off [--connector card1-DP-2]
       pico_vmon.py status
       pico_vmon.py edid salida.bin      (solo genera el EDID)
"""
import argparse
import glob
import os
import struct
import sys
import time

DEFAULT_CONN = "card1-DP-2"
MODES = {
    # nombre: (reloj kHz, ha, hfp, hsw, hbp, va, vfp, vsw, vbp)  -- CEA-861
    "1920x1080": (148500, 1920, 88, 44, 148, 1080, 4, 5, 36),
    "2560x1440": (241500, 2560, 48, 32, 80, 1440, 3, 5, 33),  # CVT-RB
    "1280x720": (74250, 1280, 110, 40, 220, 720, 5, 5, 20),
}


def pnp(code):
    a, b, c = (ord(ch) - 64 for ch in code)
    return struct.pack(">H", (a << 10) | (b << 5) | c)


def dtd(clk_khz, ha, hfp, hsw, hbp, va, vfp, vsw, vbp, mm=(527, 296)):
    hb, vb = hfp + hsw + hbp, vfp + vsw + vbp
    clk = clk_khz // 10
    d = bytearray(18)
    d[0], d[1] = clk & 0xFF, clk >> 8
    d[2], d[3], d[4] = ha & 0xFF, hb & 0xFF, ((ha >> 8) << 4) | (hb >> 8)
    d[5], d[6], d[7] = va & 0xFF, vb & 0xFF, ((va >> 8) << 4) | (vb >> 8)
    d[8], d[9] = hfp & 0xFF, hsw & 0xFF
    d[10] = ((vfp & 0xF) << 4) | (vsw & 0xF)
    d[11] = ((hfp >> 8) << 6) | ((hsw >> 8) << 4) | ((vfp >> 4) << 2) | (vsw >> 4)
    d[12], d[13], d[14] = mm[0] & 0xFF, mm[1] & 0xFF, ((mm[0] >> 8) << 4) | (mm[1] >> 8)
    d[17] = 0x1E  # digital separado, +hsync +vsync
    return bytes(d)


def text_desc(tag, s):
    b = s.encode()[:13]
    b = b + (b"\n" + b" " * 12)[: 13 - len(b)] if len(b) < 13 else b
    return bytes([0, 0, 0, tag, 0]) + b


def make_edid(mode="1920x1080"):
    m = MODES[mode]
    e = bytearray(128)
    e[0:8] = b"\x00\xff\xff\xff\xff\xff\xff\x00"
    e[8:10] = pnp("VRT")
    e[10:12] = struct.pack("<H", 0x1080)
    e[12:16] = struct.pack("<I", 1)
    e[16], e[17] = 1, 2026 - 1990
    e[18], e[19] = 1, 3  # EDID 1.3
    e[20] = 0x80  # digital
    e[21], e[22] = 53, 30  # cm
    e[23] = 0x78  # gamma 2.2
    e[24] = 0x0A  # RGB, timing preferido = DTD 1
    e[25:35] = bytes([0xEE, 0x91, 0xA3, 0x54, 0x4C, 0x99, 0x26, 0x0F, 0x50, 0x54])  # sRGB aprox.
    e[35:38] = b"\x00\x00\x00"
    e[38:54] = b"\x01\x01" * 8
    e[54:72] = dtd(*m)
    e[72:90] = bytes([0, 0, 0, 0xFD, 0, 48, 75, 30, 160, 30, 0, 0x0A]) + b" " * 6  # rango 48-75 Hz, <=300 MHz
    e[90:108] = text_desc(0xFC, "Virtual " + mode.split("x")[1] + "p")
    e[108:126] = bytes([0, 0, 0, 0x10, 0]) + b"\x00" * 13
    e[126] = 0
    e[127] = (-sum(e[:127])) & 0xFF
    return bytes(e)


def debugfs_dir(conn):
    card, _, name = conn.partition("-")
    cands = ["/sys/kernel/debug/dri/%s/%s" % (card[4:], name)] + sorted(glob.glob("/sys/kernel/debug/dri/*/%s" % name))
    return next((c for c in cands if os.path.isdir(c)), None)


def write(path, data, mode="w"):
    with open(path, mode) as f:
        f.write(data)


def need_root():
    if os.geteuid() != 0:
        sys.exit("necesita root: sudo %s" % " ".join(sys.argv))
    if not os.path.ismount("/sys/kernel/debug"):
        os.system("mount -t debugfs debugfs /sys/kernel/debug")


def status(conn):
    base = "/sys/class/drm/" + conn
    if not os.path.isdir(base):
        return "%s no existe" % conn
    st = open(base + "/status").read().strip()
    en = open(base + "/enabled").read().strip()
    modes = open(base + "/modes").read().split()
    edid = open(base + "/edid", "rb").read()
    virt = edid[8:10] == pnp("VRT")
    return "%s: %s, %s, modos=%s%s" % (conn, st, en, ",".join(modes[:4]) or "-", " (monitor virtual)" if virt else "")


def cmd_on(a):
    need_root()
    deadline = time.monotonic() + a.wait
    d = debugfs_dir(a.connector)
    while not d and time.monotonic() < deadline:  # al arrancar, amdgpu puede tardar en crear debugfs
        time.sleep(0.5)
        d = debugfs_dir(a.connector)
    if not d:
        sys.exit("no hay debugfs para %s" % a.connector)
    write(d + "/edid_override", make_edid(a.mode), "wb")
    write("/sys/class/drm/%s/status" % a.connector, "on")
    hp = d + "/trigger_hotplug"
    if os.path.exists(hp):
        try:
            write(hp, "1")
        except OSError:
            pass
    time.sleep(1.0)
    print(status(a.connector))
    return 0


def cmd_off(a):
    need_root()
    d = debugfs_dir(a.connector)
    write("/sys/class/drm/%s/status" % a.connector, "detect")
    if d:
        write(d + "/edid_override", "reset")
        hp = d + "/trigger_hotplug"
        if os.path.exists(hp):
            try:
                write(hp, "0")
            except OSError:
                pass
    time.sleep(1.0)
    print(status(a.connector))
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for n in ("on", "off", "status"):
        p = sub.add_parser(n)
        p.add_argument("--connector", default=DEFAULT_CONN)
        if n == "on":
            p.add_argument("--mode", default="1920x1080", choices=sorted(MODES))
            p.add_argument("--wait", type=float, default=0.0, help="segundos esperando a debugfs")
    p = sub.add_parser("edid")
    p.add_argument("out")
    p.add_argument("--mode", default="1920x1080", choices=sorted(MODES))
    a = ap.parse_args()
    if a.cmd == "edid":
        open(a.out, "wb").write(make_edid(a.mode))
        print("EDID %s -> %s" % (a.mode, a.out))
        return 0
    if a.cmd == "status":
        print(status(a.connector))
        return 0
    return cmd_on(a) if a.cmd == "on" else cmd_off(a)


if __name__ == "__main__":
    sys.exit(main())
