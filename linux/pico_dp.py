#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
pico_dp.py - PICO Neo 3 Link en modo DisplayPort, lado Linux.

Habla con el visor por /dev/hidrawN usando SOLO la biblioteca estandar de Python
(nada que instalar en Bazzite / sistemas inmutables).

Subcomandos
  list       interfaces HID de PICO (VID 2d40) + resumen del report descriptor
  handshake  peticion de frecuencia DP + sincronizacion del chaperone + "request sensor"
             (lo que hacen PICO Link.exe y driver_pico.dll), verifica poses y enlace DP
             y CIERRA el hidraw
  monitor    decodifica en vivo pose del HMD, mandos y estado (--start: arranca el stream)
  chaperone  reune el limite Guardian (73 puntos en paquetes de 7) y lo guarda en JSON
  vibrate    vibracion de un mando (experimental)
  dump       guarda los informes crudos con marca de tiempo (para seguir el RE)
  send       envia un informe arbitrario (experimentacion)
  replay     reenvia informes OUT extraidos de una captura (out_reports.json)
  drm        conectores DRM + resumen EDID (¿ve la GPU el panel del visor?)

Protocolo (deducido por analisis estatico de PICO Link 1.2.9.1 para Windows;
detalles y direcciones en PROTOCOL.md):
  HID 2d40:0016, informes de 64 bytes.
  PC -> HMD:  [0xAA] + 63 bytes
      64 64 72 72 RR    frecuencia DP, RR = 0x48 (72 Hz) | 0x5A (90 Hz)   (PICO Link.exe)
      00 00             pedir el chaperone                                (driver_pico.dll)
      00 01             "request sensor": chaperone completo, empieza a mandar poses
      01 .. f32 f32 f32 vibracion: duracion s, frecuencia (<=1), amplitud, mano
  HMD -> PC:  [0xAA] + P[0..62];  tipo = P[1] >> 5
      0 pose HMD | 1 mando izq. | 2 mando der. | 3 estado + 12 floats | 4 chaperone
  Verificado en Bazzite/BC-250: sin "request sensor" el visor solo repite el chaperone
  (11 paquetes en bucle, ~200 Hz) y un ESTADO por segundo; nunca manda poses.
"""

import argparse
import glob
import json
import math
import os
import re
import select
import struct
import sys
import time

PICO_VID = 0x2D40
DP_PID = 0x0016
REPORT_LEN = 64
OUT_REPORT_ID = 0xAA
RATE_CODES = {72: 0x48, 90: 0x5A}
TYPE_NAMES = {0: "HMD", 1: "MANDO_I", 2: "MANDO_D", 3: "ESTADO", 4: "CHAPERONE"}
IPD_STEPS = ("0.058", "0.063", "0.069")  # metros: las 3 posiciones fisicas del Neo 3

# Codigos de salida de 'handshake'
EXIT_OK, EXIT_NODEV, EXIT_IOERR, EXIT_NODATA, EXIT_NODP, EXIT_NOPOSE = 0, 1, 2, 10, 11, 12
# Codigos de ESTADO (tipo 3, P[1] & 0x1f) observados en Bazzite; significado por confirmar
STATUS_HINTS = {1: "USB listo, enlace DP aun no", 2: "DP listo, esperando 'request sensor'"}
CHAP_POINTS_PER_PACKET = 7


# --------------------------------------------------------------------------- utilidades
class Log:
    def __init__(self, path=None, quiet=False):
        self.t0 = time.monotonic()
        self.quiet = quiet
        self.fh = None
        if path:
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            self.fh = open(path, "a", encoding="utf-8")
            self.fh.write("\n=== %s ===\n" % time.strftime("%Y-%m-%d %H:%M:%S"))

    def __call__(self, msg=""):
        line = "[%7.3fs] %s" % (time.monotonic() - self.t0, msg)
        if not self.quiet:
            print(line, flush=True)
        if self.fh:
            self.fh.write(line + "\n")
            self.fh.flush()


def _read_text(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def _read_bytes(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return b""


def hexs(b, sep=" "):
    return sep.join("%02x" % x for x in b)


def parse_hex(text):
    text = re.sub(r"(0x|[\s:,])", "", text.strip(), flags=re.I)
    if len(text) % 2:
        raise ValueError("numero impar de digitos hex")
    return bytes.fromhex(text)


# --------------------------------------------------------------------------- hidraw
def hidraw_devices():
    """Todas las interfaces hidraw con su VID/PID, nombre e interfaz USB."""
    out = []
    for node in sorted(glob.glob("/sys/class/hidraw/hidraw*"), key=lambda p: int(re.sub(r"\D", "", p) or 0)):
        props = {}
        for line in _read_text(os.path.join(node, "device", "uevent")).splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                props[k] = v
        try:
            bus, vid, pid = (int(x, 16) for x in props.get("HID_ID", "").split(":"))
        except ValueError:
            continue
        real = os.path.realpath(os.path.join(node, "device"))
        iface = next((c for c in real.split("/") if re.match(r"^\d+-[\d.]+:\d+\.\d+$", c)), "")
        out.append({
            "node": "/dev/" + os.path.basename(node), "sys": node, "bus": bus, "vid": vid, "pid": pid,
            "name": props.get("HID_NAME", ""), "phys": props.get("HID_PHYS", ""),
            "uniq": props.get("HID_UNIQ", ""), "iface": iface,
            "rdesc": _read_bytes(os.path.join(node, "device", "report_descriptor")),
        })
    return out


def find_pico(pid=DP_PID):
    return [d for d in hidraw_devices() if d["vid"] == PICO_VID and (pid is None or d["pid"] == pid)]


def wait_for_device(path, timeout, log):
    """Devuelve la ruta /dev/hidrawN del visor (espera hasta 'timeout' s)."""
    deadline = time.monotonic() + max(0.0, timeout)
    announced = False
    while True:
        if path:
            if os.path.exists(path):
                return path
        else:
            devs = find_pico()
            if devs:
                if len(devs) > 1:
                    log("aviso: %d interfaces 2d40:0016, uso %s" % (len(devs), devs[0]["node"]))
                return devs[0]["node"]
        if time.monotonic() >= deadline:
            return None
        if not announced:
            log("esperando a que aparezca el HID 2d40:0016 (hasta %.0f s)..." % timeout)
            announced = True
        time.sleep(0.25)


def parse_report_descriptor(data):
    """Suma de bits por (tipo, report_id) para Input/Output/Feature + si usa report IDs."""
    sizes, stack = {}, []
    rsize = rcount = rid = 0
    uses_ids = False
    i = 0
    while i < len(data):
        b = data[i]
        if b == 0xFE:  # long item
            if i + 1 >= len(data):
                break
            i += 3 + data[i + 1]
            continue
        size = (0, 1, 2, 4)[b & 3]
        typ, tag = (b >> 2) & 3, b >> 4
        val = int.from_bytes(data[i + 1:i + 1 + size], "little") if size else 0
        i += 1 + size
        if typ == 1:  # global
            if tag == 7:
                rsize = val
            elif tag == 8:
                rid, uses_ids = val, True
            elif tag == 9:
                rcount = val
            elif tag == 10:
                stack.append((rsize, rcount, rid))
            elif tag == 11 and stack:
                rsize, rcount, rid = stack.pop()
        elif typ == 0:  # main
            kind = {8: "Input", 9: "Output", 11: "Feature"}.get(tag)
            if kind:
                sizes[(kind, rid)] = sizes.get((kind, rid), 0) + rsize * rcount
    return sizes, uses_ids


def describe_rdesc(rdesc):
    if not rdesc:
        return ["(report descriptor no disponible)"]
    sizes, uses_ids = parse_report_descriptor(rdesc)
    lines = ["report descriptor: %d bytes, report IDs: %s" % (len(rdesc), "si" if uses_ids else "no")]
    for (kind, rid), bits in sorted(sizes.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        nbytes = (bits + 7) // 8
        lines.append("  %-7s ID 0x%02x: %3d bytes de datos (+%d de ID) = %d" % (
            kind, rid, nbytes, 1 if uses_ids else 0, nbytes + (1 if uses_ids else 0)))
    out_ids = {rid for (kind, rid) in sizes if kind == "Output"}
    if out_ids and OUT_REPORT_ID not in out_ids:
        lines.append("  ¡ojo! no hay Output con ID 0xAA: prueba --framing zero (o revisa la captura)")
    return lines


def build_report(payload, framing="id"):
    """Informe de 64 bytes. framing='id': [0xAA]+63 (como PICO Link en Windows)."""
    payload = bytes(payload)
    if framing == "zero":
        # Plan B por si el visor NO usa report IDs: informe sin numerar de 64 bytes cuyo
        # primer byte de datos es 0xAA; hidraw exige 0x00 delante -> 65 bytes en total.
        body = (bytes([OUT_REPORT_ID]) + payload)[:REPORT_LEN]
        return bytes([0]) + body + bytes(REPORT_LEN - len(body))
    if framing == "raw":
        return payload[:REPORT_LEN] + bytes(max(0, REPORT_LEN - len(payload)))
    body = payload[:REPORT_LEN - 1]
    return bytes([OUT_REPORT_ID]) + body + bytes(REPORT_LEN - 1 - len(body))


def rate_request(hz, framing="id"):
    return build_report(bytes([0x64, 0x64, 0x72, 0x72, RATE_CODES[hz]]), framing)


def chaperone_request(ack=False, framing="id"):
    """aa 00 00 = pedir chaperone;  aa 00 01 = 'request sensor' (ver sensor_request)."""
    return build_report(bytes([0x00, 0x01 if ack else 0x00]), framing)


def sensor_request(framing="id"):
    """aa 00 01: lo que driver_pico.dll envia al completar el chaperone
    ("get chaperone data end request sensor"); a partir de ahi el visor manda poses."""
    return chaperone_request(True, framing)


def vibrate_request(hand, amplitude, seconds, frequency=1.0, framing="id"):
    """Vibracion (driver_pico.dll 0x18003ddd2): P[0]=1, f32 duracion, f32 frecuencia
    (el driver la limita a 1.0), f32 amplitud (0..1), P[16]=mano (0 izq., 1 der.)."""
    body = bytearray(20)
    body[0] = 0x01
    struct.pack_into("<3f", body, 4, max(0.1, seconds), min(1.0, max(0.0, frequency)),
                     min(1.0, max(0.0, amplitude)))
    body[16] = 0 if hand == "left" else 1
    return build_report(bytes(body), framing)


def hid_write(fd, report):
    n = os.write(fd, report)
    if n != len(report):
        raise OSError("escritura corta: %d/%d bytes" % (n, len(report)))
    return n


def hid_read(fd, timeout):
    r, _, _ = select.select([fd], [], [], max(0.0, timeout))
    if not r:
        return None
    try:
        return os.read(fd, 256)
    except BlockingIOError:
        return None


# --------------------------------------------------------------------------- decodificador
def _be16(p, i):
    v = (p[i] << 8) | p[i + 1]
    return v - 0x10000 if v & 0x8000 else v


def decode(report):
    """Decodifica un informe de entrada tal como lo devuelve read() (64 bytes).

    P = report[1:64]; el driver de Windows ignora report[0] (report ID).
    """
    p = bytes(report[1:REPORT_LEN])
    if len(p) < 2:
        return {"type": None, "name": "corto", "raw": hexs(report)}
    t, sub = p[1] >> 5, p[1] & 0x1F
    d = {"type": t, "name": TYPE_NAMES.get(t, "TIPO_%d" % t), "sub": sub, "rid": report[0], "p0": p[0]}
    if t in (0, 1, 2) and len(p) >= 62:
        qx, qy, qz, qw = struct.unpack_from("<4f", p, 2)
        d["q"] = (qx, qy, qz, qw)  # orden x,y,z,w (driver: P[14..17] -> qRotation.w)
        d["qnorm"] = math.sqrt(qx * qx + qy * qy + qz * qz + qw * qw)
        d["pos"] = struct.unpack_from("<3f", p, 18)
        d["vel"] = tuple(_be16(p, 30 + 2 * k) / 1000.0 for k in range(3))
        d["acc"] = tuple(_be16(p, 36 + 2 * k) / 100.0 for k in range(3))
        d["angvel"] = tuple(_be16(p, 42 + 2 * k) / 100.0 for k in range(3))
        d["extra"] = hexs(p[48:54])  # mandos: botones/gatillo/joystick (por mapear)
        d["ts"] = int.from_bytes(p[54:62], "big")
        d["tail"] = p[62] if len(p) > 62 else None
    elif t == 3 and len(p) >= 52:
        d["status"] = sub
        d["hdr"] = hexs(p[2:4])
        offs = struct.unpack_from("<12f", p, 4)
        d["ipd_offsets"] = {IPD_STEPS[k]: offs[4 * k:4 * k + 4] for k in range(3)}
        d["raw"] = hexs(p)
    elif t == 4 and len(p) >= 6:
        d["count"] = total = (p[2] << 8) | p[3]
        d["start"] = start = (p[4] << 8) | p[5]
        n = max(0, min(CHAP_POINTS_PER_PACKET, total - start))
        d["points"] = [struct.unpack_from("<2f", p, 6 + 8 * k) for k in range(n)]
        d["raw"] = hexs(p)
    else:
        d["raw"] = hexs(p)
    return d


def _v(t, fmt="%+.3f"):
    return "(" + ",".join(fmt % x for x in t) + ")"


def format_msg(d):
    n = d.get("name")
    if "q" in d:
        s = "%-9s q=%s |q|=%.3f p=%s m" % (n, _v(d["q"]), d["qnorm"], _v(d["pos"]))
        s += " v=%s w=%s" % (_v(d["vel"], "%+.2f"), _v(d["angvel"], "%+.2f"))
        if d["type"] != 0:
            s += " st=0x%02x extra=[%s] tail=%02x" % (d["sub"], d["extra"], d["tail"] or 0)
        return s + " ts=%d" % d["ts"]
    if d.get("type") == 3:
        o = d["ipd_offsets"]
        hint = STATUS_HINTS.get(d["status"])
        return "%-9s codigo=%d%s hdr=[%s] ipd58=%s ipd63=%s ipd69=%s" % (
            n, d["status"], " (%s?)" % hint if hint else "", d["hdr"], _v(o["0.058"]), _v(o["0.063"]), _v(o["0.069"]))
    if d.get("type") == 4:
        pts = d.get("points") or []
        return "%-9s puntos %d..%d de %d  primero=%s" % (
            n, d["start"], d["start"] + len(pts) - 1, d["count"], _v(pts[0], "%+.3f") if pts else "-")
    return "%-9s sub=0x%02x raw=%s" % (n, d.get("sub", 0), d.get("raw", "")[:95])


class Stats:
    def __init__(self):
        self.count = {}
        self.first = {}
        self.last = {}
        self.status_codes = {}
        self.qnorm_bad = 0
        self.samples = {}

    def add(self, d, now):
        t = d.get("type")
        self.count[t] = self.count.get(t, 0) + 1
        self.first.setdefault(t, now)
        self.last[t] = now
        self.samples.setdefault(t, d)
        if t == 3:
            self.status_codes[d["status"]] = self.status_codes.get(d["status"], 0) + 1
        if "qnorm" in d and abs(d["qnorm"] - 1.0) > 0.05:
            self.qnorm_bad += 1

    def rate(self, t):
        n = self.count.get(t, 0)
        dt = self.last.get(t, 0) - self.first.get(t, 0)
        return (n - 1) / dt if n > 1 and dt > 0 else 0.0

    def lines(self):
        out = []
        for t in sorted(self.count, key=lambda x: (x is None, x)):
            out.append("  %-10s %6d mensajes  ~%6.1f Hz" % (TYPE_NAMES.get(t, "TIPO_%s" % t), self.count[t], self.rate(t)))
        if self.status_codes:
            out.append("  codigos de estado vistos: %s" % ", ".join("%d(x%d)" % kv for kv in sorted(self.status_codes.items())))
        if self.qnorm_bad:
            out.append("  aviso: %d poses con |q| != 1 -> revisar el formato" % self.qnorm_bad)
        return out


class Chaperone:
    """Reune el limite Guardian que el visor repite en bucle (como CheckGetAllData)."""

    def __init__(self):
        self.total = None
        self.points = {}

    def feed(self, d):
        if d.get("type") != 4 or "points" not in d:
            return False
        if self.total != d["count"]:
            self.total, self.points = d["count"], {}
        for k, pt in enumerate(d["points"]):
            self.points[d["start"] + k] = pt
        return self.complete()

    def complete(self):
        return self.total is not None and self.total > 0 and all(i in self.points for i in range(self.total))

    def polygon(self):
        return [self.points[i] for i in range(self.total or 0) if i in self.points]

    def summary(self):
        poly = self.polygon()
        if len(poly) < 3:
            return "chaperone incompleto (%d/%s)" % (len(self.points), self.total)
        area = 0.5 * abs(sum(x1 * z2 - x2 * z1 for (x1, z1), (x2, z2) in zip(poly, poly[1:] + poly[:1])))
        cx = sum(p[0] for p in poly) / len(poly)
        cz = sum(p[1] for p in poly) / len(poly)
        r = [math.hypot(x - cx, z - cz) for x, z in poly]
        return "chaperone %d puntos, area %.2f m2, radio %.2f..%.2f m" % (len(poly), area, min(r), max(r))


def start_stream(fd, log, stats, timeout, framing="id", request=True, show=1):
    """Secuencia de driver_pico.dll: [aa 00 00] -> reunir chaperone -> aa 00 01.

    Devuelve (chaperone, motivo). Si ya llegan poses (otro proceso arranco el stream),
    no hace nada. Si el chaperone no aparece en 'timeout' s (DP aun sin enlace = ESTADO 1),
    envia igualmente 'request sensor' al final.
    """
    chap = Chaperone()
    if request:
        hid_write(fd, chaperone_request(False, framing))
        log("-> peticion chaperone: aa 00 00 ...")
    deadline = time.monotonic() + max(0.0, timeout)
    shown, last_status = 0, None
    while time.monotonic() < deadline:
        rep = hid_read(fd, 0.1)
        if not rep:
            continue
        d = decode(rep)
        stats.add(d, time.monotonic())
        t = d.get("type")
        if t in (0, 1, 2):
            log("ya llegan poses (%s): el stream estaba arrancado" % d["name"])
            return chap, "ya activo"
        if t == 3 and d["status"] != last_status:
            last_status = d["status"]
            log("<- " + format_msg(d))
        if t == 4:
            if shown < show:
                shown += 1
                log("<- " + format_msg(d))
            if chap.feed(d):
                log("<- " + chap.summary())
                hid_write(fd, sensor_request(framing))
                log("-> request sensor: aa 00 01 ...  (chaperone completo)")
                return chap, "chaperone completo"
    hid_write(fd, sensor_request(framing))
    log("-> request sensor: aa 00 01 ...  (sin chaperone completo tras %.0f s: %d/%s puntos)" % (
        timeout, len(chap.points), chap.total))
    return chap, "timeout"


def save_chaperone(chap, path, log):
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"total": chap.total, "points_xz_m": chap.polygon()}, f, indent=1)
        log("chaperone guardado en %s" % path)
    except OSError as e:
        log("no se pudo guardar el chaperone: %s" % e)


# --------------------------------------------------------------------------- DRM / EDID
MIN_HSYNC_DCN201 = 8  # optc201_validate_timing(): BC-250 (DCN 2.0.1) rechaza hsync < 8 px


def _fmt_mode(ha, va, clk_hz, hb, vb, hso, hsw, src):
    hz = clk_hz / float((ha + hb) * (va + vb)) if (ha + hb) and (va + vb) else 0.0
    warn = "  <-- hsync %d < %d: la BC-250 (DCN 2.0.1) lo rechaza; usa make-hmd/fix-timing" % (
        hsw, MIN_HSYNC_DCN201) if hsw < MIN_HSYNC_DCN201 else ""
    return "%dx%d@%.2fHz (%.2f MHz, hsync +%d/%d, %s)%s" % (ha, va, hz, clk_hz / 1e6, hso, hsw, src, warn)


def _dtd(b):
    clk = (b[0] | (b[1] << 8)) * 10_000
    if not clk:
        return None
    ha = b[2] | ((b[4] & 0xF0) << 4)
    hb = b[3] | ((b[4] & 0x0F) << 8)
    va = b[5] | ((b[7] & 0xF0) << 4)
    vb = b[6] | ((b[7] & 0x0F) << 8)
    hso = b[8] | (((b[11] >> 6) & 3) << 8)
    hsw = b[9] | (((b[11] >> 4) & 3) << 8)
    return _fmt_mode(ha, va, clk, hb, vb, hso, hsw, "DTD")


def _did_type1(t):
    """DisplayID 1.x Type I detailed timing (20 bytes, valores almacenados -1)."""
    v = lambda lo, hi, mask=0xFF: (t[lo] | ((t[hi] & mask) << 8)) + 1
    clk = ((t[0] | (t[1] << 8) | (t[2] << 16)) + 1) * 10_000
    return _fmt_mode(v(4, 5), v(12, 13), clk, v(6, 7), v(14, 15), v(8, 9, 0x7F), v(10, 11), "DisplayID")


def displayid_type1_offsets(ext):
    """Offsets (dentro del bloque de extension 0x70) de cada descriptor Type I."""
    out, seclen, i = [], ext[2], 5
    while i + 3 <= min(5 + seclen, 126):
        tag, ln = ext[i], ext[i + 2]
        if tag == 0 and ln == 0:
            break
        if tag == 0x03:
            out += list(range(i + 3, i + 3 + ln - 19, 20))
        i += 3 + ln
    return out


def _cta_blocks(ext):
    d = ext[2]
    i = 4
    while 4 <= i < min(d, 127):
        hdr = ext[i]
        ln = hdr & 0x1F
        yield hdr >> 5, ext[i + 1:i + 1 + ln]
        i += 1 + ln


def edid_summary(e):
    if len(e) < 128 or e[:8] != b"\x00\xff\xff\xff\xff\xff\xff\x00":
        return None
    m = (e[8] << 8) | e[9]
    pnp = "".join(chr(((m >> s) & 0x1F) + 64) for s in (10, 5, 0))
    s = {"pnp": pnp, "product": "0x%04x" % (e[10] | (e[11] << 8)), "name": None, "modes": [], "hmd": [], "ext": e[126]}
    for k in range(4):
        blk = e[54 + 18 * k:72 + 18 * k]
        if blk[0] == 0 and blk[1] == 0:
            if blk[3] == 0xFC:
                s["name"] = blk[5:18].split(b"\n")[0].decode("ascii", "replace").strip()
        else:
            m_ = _dtd(blk)
            if m_:
                s["modes"].append(m_)
    for x in range(1, min(e[126], len(e) // 128 - 1) + 1):
        ext = e[128 * x:128 * (x + 1)]
        if ext[0] == 0x02:
            for tag, pl in _cta_blocks(ext):
                if tag == 3 and len(pl) == 21 and pl[0:3] == b"\x5c\x12\xca":
                    ver, desk = pl[3], bool(pl[4] & 0x40)
                    nd = ver in (1, 2) or (ver == 3 and not desk)
                    s["hmd"].append("Microsoft HMD VSDB v%d desktop_usage=%d -> non-desktop=%s" % (ver, desk, nd))
            d = ext[2]
            j = d
            while d >= 4 and j + 18 <= 127:
                m_ = _dtd(ext[j:j + 18])
                if not m_:
                    break
                s["modes"].append(m_)
                j += 18
        elif ext[0] == 0x70:
            ver, use = ext[1], ext[3]
            s["hmd"].append("DisplayID v%d.%d primary_use=%d%s" % (
                ver >> 4, ver & 0xF, use, " -> non-desktop" if ver >= 0x20 and use in (7, 8) else ""))
            if ver < 0x20:
                for j in displayid_type1_offsets(ext):
                    s["modes"].append(_did_type1(ext[j:j + 20]))
    return s


def drm_connectors():
    res = []
    for c in sorted(glob.glob("/sys/class/drm/card*-*")):
        status = _read_text(os.path.join(c, "status")).strip()
        if not status:
            continue
        edid = _read_bytes(os.path.join(c, "edid"))
        res.append({"name": os.path.basename(c), "status": status, "edid": edid,
                    "modes": _read_text(os.path.join(c, "modes")).split(),
                    "enabled": _read_text(os.path.join(c, "enabled")).strip()})
    return res


def describe_connector(c):
    lines = ["%s: %s%s" % (c["name"], c["status"], " (enabled=%s)" % c["enabled"] if c["enabled"] else "")]
    s = edid_summary(c["edid"]) if c["edid"] else None
    if s:
        lines.append("  EDID %s %s '%s', %d ext." % (s["pnp"], s["product"], s["name"] or "?", s["ext"]))
        for m in s["modes"][:4] or ["(sin timings detallados)"]:
            lines.append("    timing: " + m)
        lines.append("  marcas HMD: %s" % ("; ".join(s["hmd"]) if s["hmd"] else
                                           "ninguna -> el kernel lo tratara como monitor normal "
                                           "(salvo quirk); ver pico_edid.py make-hmd"))
    if c["modes"]:
        lines.append("  modos validados por el driver (%d): %s" % (len(c["modes"]), " ".join(c["modes"][:8])))
    return lines


def wait_for_dp(before, timeout, log):
    """Espera a un conector DP conectado nuevo (o con EDID nuevo). Devuelve lista."""
    old = {c["name"]: c["edid"] for c in before if c["status"] == "connected"}
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        now = [c for c in drm_connectors() if c["status"] == "connected" and "-DP-" in c["name"]]
        new = [c for c in now if c["name"] not in old or old[c["name"]] != c["edid"]]
        if new:
            return new, True
        if time.monotonic() >= deadline:
            return now, False
        time.sleep(0.5)


# --------------------------------------------------------------------------- subcomandos
def cmd_list(a):
    devs = [d for d in hidraw_devices() if d["vid"] == PICO_VID]
    usb = []
    for dev in sorted(glob.glob("/sys/bus/usb/devices/*")):
        if _read_text(os.path.join(dev, "idVendor")).strip().lower() == "%04x" % PICO_VID:
            usb.append("%s %s:%s '%s' '%s' speed=%sMb/s" % (
                os.path.basename(dev), "2d40", _read_text(os.path.join(dev, "idProduct")).strip(),
                _read_text(os.path.join(dev, "manufacturer")).strip(), _read_text(os.path.join(dev, "product")).strip(),
                _read_text(os.path.join(dev, "speed")).strip()))
    print("Dispositivos USB con VID 2d40:" + ("" if usb else " ninguno"))
    for u in usb:
        print("  " + u)
    print("Interfaces hidraw de PICO:" + ("" if devs else " ninguna (¿modo DP activo en el visor? ¿cable USB conectado?)"))
    for d in devs:
        print("  %s  %04x:%04x iface=%s '%s'%s" % (d["node"], d["vid"], d["pid"], d["iface"], d["name"],
                                                    "  <- interfaz DP/tracking" if d["pid"] == DP_PID else ""))
        for line in describe_rdesc(d["rdesc"]):
            print("    " + line)
        if a.verbose and d["rdesc"]:
            print("    rdesc: " + hexs(d["rdesc"]))
        print("    acceso: %s" % ("lectura/escritura OK" if os.access(d["node"], os.R_OK | os.W_OK)
                                  else "SIN PERMISO (instala la regla udev o usa sudo)"))
    return EXIT_OK if any(d["pid"] == DP_PID for d in devs) else EXIT_NODEV


def listen(fd, seconds, log, stats, show=3, resend=None, resend_every=0.0):
    deadline = time.monotonic() + seconds
    next_resend = time.monotonic() + resend_every if resend and resend_every > 0 else None
    shown = {}
    while True:
        now = time.monotonic()
        if now >= deadline:
            break
        if next_resend and now >= next_resend:
            try:
                hid_write(fd, resend)
                next_resend = now + resend_every
            except OSError as e:
                log("reenvio fallido (%s); dejo de reenviar" % e)
                next_resend = None
        rep = hid_read(fd, min(0.1, deadline - now))
        if not rep:
            continue
        d = decode(rep)
        stats.add(d, time.monotonic())
        k = d.get("type")
        if shown.get(k, 0) < show:
            shown[k] = shown.get(k, 0) + 1
            log("<- " + format_msg(d))


def cmd_handshake(a):
    log = Log(a.log, a.quiet)
    rate = a.rate if a.rate is not None else int(os.environ.get("PICO_DP_RATE", "72"))
    if rate not in (0, 72, 90):
        log("frecuencia no valida: %s (usa 72, 90 o 0 = no enviar)" % rate)
        return EXIT_IOERR
    before = drm_connectors()
    dev = wait_for_device(a.device, a.wait_hid, log)
    if not dev:
        log("no hay HID 2d40:0016. Comprueba: cable USB del cable DP conectado, visor encendido,")
        log("app PICO Link del visor en modo DP. 'lsusb -d 2d40:' debe listarlo.")
        return EXIT_NODEV
    info = next((d for d in hidraw_devices() if d["node"] == dev), None)
    if info:
        log("dispositivo %s  %04x:%04x  iface=%s  '%s'" % (dev, info["vid"], info["pid"], info["iface"], info["name"]))
        for line in describe_rdesc(info["rdesc"]):
            log("  " + line)
    stats = Stats()
    try:
        fd = os.open(dev, os.O_RDWR | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
    except PermissionError:
        log("sin permiso para %s: instala 70-pico-neo3-dp.rules (install.sh) o prueba con sudo" % dev)
        return EXIT_IOERR
    except OSError as e:
        log("no se pudo abrir %s: %s" % (dev, e))
        return EXIT_IOERR
    try:
        req = None
        if rate:
            req = rate_request(rate, a.framing)
            try:
                hid_write(fd, req)
            except OSError as e:
                log("fallo al escribir la peticion de frecuencia: %s" % e)
                log("(si el descriptor no tiene Output ID 0xAA, prueba --framing zero)")
                return EXIT_IOERR
            log("-> peticion frecuencia DP %d Hz: %s" % (rate, hexs(req[:8]) + " 00..."))
        chap = None
        if a.sensor:
            try:
                chap, why = start_stream(fd, log, stats, a.wait_chaperone, a.framing, request=a.chaperone)
            except OSError as e:
                log("fallo al escribir chaperone/sensor: %s" % e)
                return EXIT_IOERR
            if chap and chap.complete() and a.save_chaperone:
                save_chaperone(chap, a.save_chaperone, log)
        before_listen = dict(stats.count)
        listen(fd, a.listen, log, stats, show=a.show, resend=req, resend_every=a.resend)
        poses_after = sum(stats.count.get(t, 0) - before_listen.get(t, 0) for t in (0, 1, 2))
    finally:
        os.close(fd)  # clave: no retener el hidraw; el driver de SteamVR/Monado lo abrira despues
    log("hidraw cerrado. Resumen de %.1f s de escucha:" % a.listen)
    for line in stats.lines() or ["  (ningun informe recibido)"]:
        log(line)

    tracking = stats.rate(0) > 20 and stats.qnorm_bad == 0
    if stats.count:
        if tracking:
            log("HID: tracking del HMD fluyendo (~%.0f Hz)" % stats.rate(0))
        elif poses_after:
            log("HID: llegan poses (%d) pero el HMD no a ritmo estable" % poses_after)
        elif a.sensor:
            log("HID: 'request sensor' enviado pero sin poses. ¿Visor puesto (sensor de proximidad)?")
        else:
            log("HID: hay datos pero no poses (usa --sensor, por defecto activado)")
    else:
        log("HID: abierto pero mudo. ¿Modo DP activado en la app PICO Link DEL VISOR?")

    dp_ok = None
    if a.wait_dp is not None:
        conns, changed = wait_for_dp(before, a.wait_dp, log)
        dp_ok = bool(conns)
        if not conns:
            log("DP: ningun conector DisplayPort conectado. Cable DP a la salida de la BC-250,")
            log("    y el visor debe estar en modo DP (pantalla negra en el visor).")
        for c in conns:
            for line in describe_connector(c):
                log("DP: " + line)
        if conns and not changed:
            log("DP: (conector ya estaba conectado antes del handshake)")
    if a.json:
        print(json.dumps({"device": dev, "rate": rate, "counts": {str(k): v for k, v in stats.count.items()},
                          "hmd_hz": round(stats.rate(0), 1), "status_codes": stats.status_codes,
                          "poses_after_sensor": poses_after, "dp_connected": dp_ok}, ensure_ascii=False))
    if not stats.count:
        return EXIT_NODATA
    if dp_ok is False:
        return EXIT_NODP
    if a.sensor and not poses_after:
        log("PARCIAL: el visor responde por HID%s, pero no manda poses (codigo de salida 12)." % (
            " y hay enlace DP" if dp_ok else ""))
        return EXIT_NOPOSE
    log("OK: visor en modo DP (HID activo%s%s)." % (" + tracking" if tracking else "",
                                                    " + enlace DP" if dp_ok else ""))
    return EXIT_OK


def _open(a):
    dev = wait_for_device(a.device, a.wait_hid, Log(quiet=True))
    if not dev:
        sys.exit("no hay HID 2d40:0016 (prueba: pico_dp.py list)")
    return dev, os.open(dev, os.O_RDWR | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))


def cmd_monitor(a):
    dev, fd = _open(a)
    print("monitor en %s (Ctrl+C para salir)" % dev, flush=True)
    stats, last_print, last_rates = Stats(), {}, time.monotonic()
    end = time.monotonic() + a.seconds if a.seconds else None
    try:
        if a.rate:
            hid_write(fd, rate_request(a.rate, a.framing))
        if a.start:
            start_stream(fd, Log(), stats, a.wait_chaperone, a.framing)
        while end is None or time.monotonic() < end:
            rep = hid_read(fd, 0.2)
            now = time.monotonic()
            if rep:
                d = decode(rep)
                stats.add(d, now)
                k = d.get("type")
                if a.raw:
                    print("%.4f %s" % (now, hexs(rep)), flush=True)
                elif now - last_print.get(k, 0) >= a.interval:
                    last_print[k] = now
                    print(format_msg(d), flush=True)
            if now - last_rates >= 2.0 and not a.raw:
                last_rates = now
                print("-- " + " | ".join(l.strip() for l in stats.lines()), flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        os.close(fd)
    return EXIT_OK


def cmd_dump(a):
    dev, fd = _open(a)
    n = 0
    end = time.monotonic() + a.seconds if a.seconds else None
    with open(a.file, "a", encoding="ascii") as out:
        out.write("# pico_dp dump %s dev=%s  formato: monotonic_ns<TAB>hex(64)\n" % (time.strftime("%F %T"), dev))
        try:
            if a.rate:
                hid_write(fd, rate_request(a.rate, a.framing))
            while end is None or time.monotonic() < end:
                rep = hid_read(fd, 0.2)
                if rep:
                    out.write("%d\t%s\n" % (time.monotonic_ns(), rep.hex()))
                    n += 1
                    if n % 1000 == 0:
                        out.flush()
                        print("\r%d informes" % n, end="", flush=True)
        except KeyboardInterrupt:
            pass
        finally:
            os.close(fd)
    print("\n%d informes guardados en %s" % (n, a.file))
    return EXIT_OK


def cmd_send(a):
    dev, fd = _open(a)
    try:
        rep = build_report(parse_hex(a.payload), a.framing)
        hid_write(fd, rep)
        print("-> %s" % hexs(rep))
        stats = Stats()
        listen(fd, a.listen, Log(), stats, show=a.show)
        for line in stats.lines():
            print(line)
    finally:
        os.close(fd)
    return EXIT_OK


def cmd_replay(a):
    with open(a.file, encoding="utf-8") as f:
        items = json.load(f)
    pick = set(int(x) for x in a.only.split(",")) if a.only else None
    dev, fd = _open(a)
    try:
        for i, it in enumerate(items):
            if pick is not None and i not in pick:
                continue
            rep = bytes.fromhex(it["hex"])
            if len(rep) < REPORT_LEN:
                rep += bytes(REPORT_LEN - len(rep))
            hid_write(fd, rep[:REPORT_LEN] if a.framing == "id" else build_report(rep[1:], a.framing))
            print("-> [%d] %s" % (i, hexs(rep[:16]) + " ..."))
            time.sleep(a.delay)
        stats = Stats()
        listen(fd, a.listen, Log(), stats, show=a.show)
        for line in stats.lines():
            print(line)
    finally:
        os.close(fd)
    return EXIT_OK


def cmd_chaperone(a):
    dev, fd = _open(a)
    log, stats = Log(), Stats()
    chap = Chaperone()
    try:
        if a.request:
            hid_write(fd, chaperone_request(False, a.framing))
        end = time.monotonic() + a.wait
        while time.monotonic() < end and not chap.complete():
            rep = hid_read(fd, 0.1)
            if rep:
                d = decode(rep)
                stats.add(d, time.monotonic())
                chap.feed(d)
        if chap.complete() and a.sensor:
            hid_write(fd, sensor_request(a.framing))
            log("-> request sensor: aa 00 01 ...")
    finally:
        os.close(fd)
    log(chap.summary())
    if chap.complete():
        save_chaperone(chap, a.out, log)
        return EXIT_OK
    for line in stats.lines():
        log(line)
    return EXIT_NODATA


def cmd_vibrate(a):
    dev, fd = _open(a)
    try:
        rep = vibrate_request(a.hand, a.amp, a.seconds, a.freq, a.framing)
        hid_write(fd, rep)
        print("-> %s" % hexs(rep[:24]) + " ...")
    finally:
        os.close(fd)
    return EXIT_OK


def cmd_drm(a):
    conns = drm_connectors()
    if not conns:
        print("no hay conectores DRM en /sys/class/drm")
    for c in conns:
        if a.all or c["status"] == "connected":
            for line in describe_connector(c):
                print(line)
    return EXIT_OK


# --------------------------------------------------------------------------- main
def main(argv=None):
    ap = argparse.ArgumentParser(description="PICO Neo 3 Link (modo DP) por hidraw, sin dependencias.")
    ap.add_argument("--device", help="/dev/hidrawN (por defecto: autodetectar 2d40:0016)")
    ap.add_argument("--wait-hid", type=float, default=0.0, help="segundos a esperar al HID")
    ap.add_argument("--framing", choices=("id", "zero", "raw"), default="id",
                    help="id: [0xAA]+63 como Windows (defecto); zero: [00][AA]+62; raw: tal cual")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("list", help="interfaces HID de PICO")
    p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(fn=cmd_list)

    p = sub.add_parser("handshake", help="peticion DP + verificacion + cierre")
    p.add_argument("--rate", type=int, choices=(0, 72, 90), default=None,
                   help="72/90 Hz; 0 = no enviar (defecto: $PICO_DP_RATE o 72)")
    p.add_argument("--listen", type=float, default=3.0, help="segundos escuchando informes")
    p.add_argument("--resend", type=float, default=0.0, help="reenviar la peticion cada N s (0 = no)")
    p.add_argument("--wait-dp", type=float, default=10.0, help="segundos esperando enlace DP (-1 = no mirar)")
    p.add_argument("--no-sensor", dest="sensor", action="store_false",
                   help="NO reunir chaperone ni enviar 'request sensor' (defecto: si; o $PICO_DP_SENSOR=0)")
    p.add_argument("--wait-chaperone", type=float, default=45.0,
                   help="s esperando el chaperone (llega cuando el enlace DP esta arriba)")
    p.add_argument("--chaperone", action="store_true", help="pedirlo antes con aa 00 00 (como el driver)")
    p.add_argument("--save-chaperone", default=os.path.expanduser("~/.local/state/pico-dp/chaperone.json"),
                   help="JSON con el poligono (vacio = no guardar)")
    p.add_argument("--show", type=int, default=2, help="mensajes decodificados a mostrar por tipo")
    p.add_argument("--log", help="fichero de log adicional")
    p.add_argument("--json", action="store_true", help="resumen JSON al final")
    p.add_argument("-q", "--quiet", action="store_true")
    p.set_defaults(fn=cmd_handshake)

    p = sub.add_parser("monitor", help="decodificacion en vivo")
    p.add_argument("--rate", type=int, choices=(72, 90), help="enviar antes la peticion de frecuencia")
    p.add_argument("--interval", type=float, default=0.25, help="s entre lineas por tipo")
    p.add_argument("--seconds", type=float, default=0.0, help="0 = hasta Ctrl+C")
    p.add_argument("--raw", action="store_true", help="hex de todos los informes")
    p.add_argument("--start", action="store_true", help="antes: chaperone + 'request sensor' (arranca las poses)")
    p.add_argument("--wait-chaperone", type=float, default=45.0)
    p.set_defaults(fn=cmd_monitor)

    p = sub.add_parser("dump", help="volcado crudo a fichero")
    p.add_argument("file")
    p.add_argument("--rate", type=int, choices=(72, 90))
    p.add_argument("--seconds", type=float, default=0.0)
    p.set_defaults(fn=cmd_dump)

    p = sub.add_parser("send", help="enviar payload hex (se antepone 0xAA)")
    p.add_argument("payload", help="p.ej. '00 00' (chaperone) o '64 64 72 72 48'")
    p.add_argument("--listen", type=float, default=2.0)
    p.add_argument("--show", type=int, default=3)
    p.set_defaults(fn=cmd_send)

    p = sub.add_parser("replay", help="reenviar informes OUT de out_reports.json")
    p.add_argument("file")
    p.add_argument("--only", help="indices separados por comas")
    p.add_argument("--delay", type=float, default=0.05)
    p.add_argument("--listen", type=float, default=2.0)
    p.add_argument("--show", type=int, default=3)
    p.set_defaults(fn=cmd_replay)

    p = sub.add_parser("chaperone", help="reunir el limite Guardian y guardarlo en JSON")
    p.add_argument("--out", default="chaperone.json")
    p.add_argument("--wait", type=float, default=10.0)
    p.add_argument("--request", action="store_true", help="enviar antes aa 00 00")
    p.add_argument("--sensor", action="store_true", help="al completarlo, enviar 'request sensor'")
    p.set_defaults(fn=cmd_chaperone)

    p = sub.add_parser("vibrate", help="vibracion de un mando (experimental)")
    p.add_argument("--hand", choices=("left", "right"), default="right")
    p.add_argument("--amp", type=float, default=0.6)
    p.add_argument("--seconds", type=float, default=0.3)
    p.add_argument("--freq", type=float, default=1.0)
    p.set_defaults(fn=cmd_vibrate)

    p = sub.add_parser("drm", help="conectores DRM y EDID")
    p.add_argument("--all", action="store_true", help="incluir desconectados")
    p.set_defaults(fn=cmd_drm)

    a = ap.parse_args(argv)
    if a.cmd == "handshake":
        if a.wait_dp < 0:
            a.wait_dp = None
        if os.environ.get("PICO_DP_SENSOR", "1") == "0":
            a.sensor = False
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
