#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
pico_edid.py - EDID del Pico Neo 3 Link para Linux (DRM "non-desktop" / DRM lease).

Por que: SteamVR y Monado solo pueden "arrendar" (DRM lease, modo directo) una
pantalla que el kernel marque como non-desktop. El kernel la marca si el EDID trae
el bloque Microsoft HMD VSDB, DisplayID "primary use = HMD" o esta en su lista de
quirks. Si el EDID del Pico no trae nada (probable: en Windows se ve el escritorio
en el visor antes de que PICO Link active el modo directo), se puede inyectar un EDID
modificado SOLO mientras el visor esta conectado (la BC-250 tiene un unico DP).

  info      <edid.bin | /sys/class/drm/cardX-DP-Y/edid ...>   resumen
  extract   --connector card1-DP-1 salida.bin                 copia el EDID actual
  make-hmd  entrada.bin salida.bin [--min-hsync 8]           hsync>=8 (BC-250) + Microsoft HMD VSDB
  fix-timing entrada.bin salida.bin [--min-hsync 8]          solo el arreglo de hsync
  override  (root) --edid hmd.bin [--connector card1-DP-1] [--wait 20]  |  --reset
            sin --connector elige el DP cuyo EDID real tiene el mismo fabricante/producto
"""

import argparse
import glob
import hashlib
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from pico_dp import edid_summary, drm_connectors, hexs, displayid_type1_offsets, MIN_HSYNC_DCN201  # noqa: E402

MS_OUI = b"\x5c\x12\xca"            # 0xCA125C en little-endian, como lo compara el kernel
STATE = "/run/pico-dp/edid-override"  # recuerda que conector se toco, para --reset


def checksum(block):
    block[127] = (-sum(block[:127])) & 0xFF


def ms_vsdb(seed, version=3):
    """Vendor-specific data block de 22 bytes (cabecera + 21): 0x75 = tag 3, len 21."""
    container_id = hashlib.sha1(seed).digest()[:16]
    flags = 0x00  # bit6 desktop_usage = 0  -> non-desktop (version 3)
    return bytes([0x75]) + MS_OUI + bytes([version, flags]) + container_id


def fix_timing(edid, min_hsw=MIN_HSYNC_DCN201):
    """Ensancha el hsync hasta min_hsw comiendo del front porch: total, back porch, reloj y
    frecuencia quedan identicos. Lo exige DCN 2.0.1 (BC-250): el Pico trae hsync 4 en su
    unico timing (DisplayID Type I 1920x3664@72) y amdgpu lo poda -> solo 640x480."""
    e = bytearray(edid)
    changes = []
    for x in range(1, min(e[126], len(e) // 128 - 1) + 1):
        b0 = 128 * x
        ext = e[b0:b0 + 128]
        if ext[0] == 0x70 and ext[1] < 0x20:
            for n, j in enumerate(displayid_type1_offsets(ext)):
                # El Pico no marca su unico timing como preferido (options bit 7) y el bloque
                # base no trae DTD: sin modo preferido, SteamVR (vrcompositor, RandR) no usa la salida.
                if n == 0 and not ext[j + 3] & 0x80:
                    ext[j + 3] |= 0x80
                    changes.append("DisplayID ext %d: timing 1 marcado como preferido" % x)
                hso =(ext[j + 8] | ((ext[j + 9] & 0x7F) << 8)) + 1
                hsw = (ext[j + 10] | (ext[j + 11] << 8)) + 1
                if hsw >= min_hsw or hso - (min_hsw - hsw) < 1:
                    continue
                nso, nsw = hso - (min_hsw - hsw), min_hsw
                ext[j + 8] = (nso - 1) & 0xFF
                ext[j + 9] = (ext[j + 9] & 0x80) | (((nso - 1) >> 8) & 0x7F)
                ext[j + 10] = (nsw - 1) & 0xFF
                ext[j + 11] = ((nsw - 1) >> 8) & 0xFF
                changes.append("DisplayID ext %d: hsync +%d/%d -> +%d/%d" % (x, hso, hsw, nso, nsw))
            end = 5 + ext[2]
            if end < 127:  # checksum de la seccion DisplayID (version..checksum suma 0)
                ext[end] = (-sum(ext[1:end])) & 0xFF
        dtd_ranges = []
        if ext[0] == 0x02 and ext[2] >= 4:
            dtd_ranges = range(ext[2], 127 - 17, 18)
        for j in dtd_ranges:
            if not (ext[j] or ext[j + 1]):
                break
            hso = ext[j + 8] | (((ext[j + 11] >> 6) & 3) << 8)
            hsw = ext[j + 9] | (((ext[j + 11] >> 4) & 3) << 8)
            if hsw < min_hsw and hso - (min_hsw - hsw) >= 0:
                nso = hso - (min_hsw - hsw)
                ext[j + 8], ext[j + 9] = nso & 0xFF, min_hsw & 0xFF
                ext[j + 11] = (ext[j + 11] & 0x0F) | ((nso >> 8) & 3) << 6 | ((min_hsw >> 8) & 3) << 4
                changes.append("DTD ext %d: hsync +%d/%d -> +%d/%d" % (x, hso, hsw, nso, min_hsw))
        checksum(ext)
        e[b0:b0 + 128] = ext
    base = e[:128]
    for j in range(54, 126 - 17, 18):
        if not (base[j] or base[j + 1]):
            continue
        hso = base[j + 8] | (((base[j + 11] >> 6) & 3) << 8)
        hsw = base[j + 9] | (((base[j + 11] >> 4) & 3) << 8)
        if hsw < min_hsw and hso - (min_hsw - hsw) >= 0:
            nso = hso - (min_hsw - hsw)
            base[j + 8], base[j + 9] = nso & 0xFF, min_hsw & 0xFF
            base[j + 11] = (base[j + 11] & 0x0F) | ((nso >> 8) & 3) << 6 | ((min_hsw >> 8) & 3) << 4
            changes.append("DTD base: hsync +%d/%d -> +%d/%d" % (hso, hsw, nso, min_hsw))
    checksum(base)
    e[:128] = base
    return bytes(e), changes


def make_hmd(edid):
    e = bytearray(edid)
    if len(e) < 128 or e[:8] != b"\x00\xff\xff\xff\xff\xff\xff\x00":
        raise ValueError("no parece un EDID")
    nblk = min(e[126], len(e) // 128 - 1)
    e = e[:128 * (nblk + 1)]
    vsdb = ms_vsdb(bytes(e[:128]))
    for x in range(1, nblk + 1):
        ext = e[128 * x:128 * (x + 1)]
        if ext[0] != 0x02:
            continue
        d = ext[2] if ext[2] >= 4 else 4
        blocks, i = [], 4
        while i < d:
            ln = ext[i] & 0x1F
            blocks.append(bytes(ext[i:i + 1 + ln]))
            i += 1 + ln
        if any(b[0] >> 5 == 3 and len(b) == 22 and b[1:4] == MS_OUI for b in blocks):
            blocks = [b if not (b[0] >> 5 == 3 and len(b) == 22 and b[1:4] == MS_OUI)
                      else b[:4] + bytes([3, b[5] & ~0x40 & 0xFF]) + b[6:] for b in blocks]
            how = "VSDB Microsoft existente forzado a v3/desktop_usage=0 (ext %d)" % x
        else:
            blocks.append(vsdb)
            how = "VSDB Microsoft insertado en la extension CTA %d" % x
        dtds, j = [], ext[2] if ext[2] >= 4 else 127
        while j + 18 <= 127 and (ext[j] or ext[j + 1]):
            dtds.append(bytes(ext[j:j + 18]))
            j += 18
        dbc = b"".join(blocks)
        if 4 + len(dbc) + 18 * len(dtds) <= 127:
            new = bytearray(128)
            new[0:4] = ext[0:4]
            new[2] = 4 + len(dbc)
            new[4:4 + len(dbc)] = dbc
            pos = 4 + len(dbc)
            for t in dtds:
                new[pos:pos + 18] = t
                pos += 18
            checksum(new)
            e[128 * x:128 * (x + 1)] = new
            checksum(e)  # bloque base intacto, pero recalcular no cuesta
            return bytes(e), how
        break  # no cabe: anadir una extension CTA nueva
    new = bytearray(128)
    new[0], new[1], new[2], new[3] = 0x02, 0x03, 4 + len(vsdb), 0x00
    new[4:4 + len(vsdb)] = vsdb
    checksum(new)
    e[126] = nblk + 1
    base = e[:128]
    checksum(base)
    e[:128] = base
    return bytes(e) + bytes(new), "extension CTA nueva con VSDB Microsoft (extensiones: %d -> %d)" % (nblk, nblk + 1)


def print_info(label, data):
    s = edid_summary(data)
    print("== %s (%d bytes)" % (label, len(data)))
    if not s:
        print("   no es un EDID valido")
        return
    print("   fabricante %s  producto %s  nombre '%s'  extensiones %d" % (s["pnp"], s["product"], s["name"], s["ext"]))
    for m in s["modes"]:
        print("   timing %s" % m)
    print("   marcas HMD: %s" % ("; ".join(s["hmd"]) or "NINGUNA -> monitor de escritorio para el kernel"))
    print("   hex: %s" % hexs(data[:32]) + " ...")


def debugfs_override_path(conn_sysname):
    """card1-DP-1 -> /sys/kernel/debug/dri/<n>/DP-1/edid_override"""
    card, _, conn = conn_sysname.partition("-")
    num = card[4:]
    cands = ["/sys/kernel/debug/dri/%s/%s/edid_override" % (num, conn)]
    cands += sorted(glob.glob("/sys/kernel/debug/dri/*/%s/edid_override" % conn))
    return next((c for c in cands if os.path.exists(c)), None)


def lockdown():
    try:
        with open("/sys/kernel/security/lockdown") as f:
            txt = f.read()
        return txt[txt.index("[") + 1:txt.index("]")]
    except (OSError, ValueError):
        return "none"


def reprobe(conn_sysname):
    # amdgpu: 'detect' en status NO relee el EDID (reutiliza el sink de la ultima deteccion);
    # su debugfs trigger_hotplug fuerza dc_link_detect y aplica edid_override.
    # (arreglo encontrado en la sesion de Bazzite/BC-250)
    p = debugfs_override_path(conn_sysname)
    if p:
        hp = os.path.join(os.path.dirname(p), "trigger_hotplug")
        if os.path.exists(hp):
            try:
                with open(hp, "w") as f:
                    f.write("1")
            except OSError:
                pass
    try:
        with open("/sys/class/drm/%s/status" % conn_sysname, "w") as f:
            f.write("detect")
    except OSError:
        pass


def read_link(conn_sysname):
    """debugfs link_settings -> {'Current': (lanes, rate), 'Verified': ..., 'Reported': ..., 'Preferred': ...}"""
    p = debugfs_override_path(conn_sysname)
    if not p:
        return None
    try:
        tok = open(os.path.join(os.path.dirname(p), "link_settings")).read().split()
    except OSError:
        return None
    out = {}
    for i, t in enumerate(tok):
        if t.endswith(":") and i + 2 < len(tok):
            try:
                out[t[:-1]] = (int(tok[i + 1]), int(tok[i + 2], 16))
            except ValueError:
                pass
    return out


def write_link(conn_sysname, value):
    p = debugfs_override_path(conn_sysname)
    if p:
        try:
            with open(os.path.join(os.path.dirname(p), "link_settings"), "w") as f:
                f.write(value)
        except OSError as e:
            print("link_settings: %s" % e)


def fix_link(conn_sysname, wait):
    # Si al enchufar el visor la GPU entrena el enlace DP antes de que el visor este listo, amdgpu
    # se queda con el minimo (Verified 1 lane x 1.62 Gbps), poda 1920x3664 por "No DP link bandwidth"
    # y deja solo 640x480. Como el EDID no cambia, no vuelve a verificar. Arreglo: fijar como
    # preferido el enlace que anuncia el visor (Reported) y releer los modos.
    deadline = time.monotonic() + wait
    forced = False
    while True:
        try:
            modes = open("/sys/class/drm/%s/modes" % conn_sysname).read().split()
        except OSError:
            modes = []
        if any(m != "640x480" for m in modes):
            print("modos en %s: %s%s" % (conn_sysname, " ".join(sorted(set(modes))),
                                         " (enlace fijado a mano)" if forced else ""))
            return True
        ln = read_link(conn_sysname) or {}
        ver, rep, pref = ln.get("Verified"), ln.get("Reported"), ln.get("Preferred")
        if rep and rep[0] > 0 and ver != rep and pref != rep:
            print("enlace DP degradado (verificado %s, el visor anuncia %s): fijando %d 0x%x"
                  % (ver, rep, rep[0], rep[1]))
            write_link(conn_sysname, "%d 0x%x" % rep)
            forced = True
            time.sleep(1)
        if time.monotonic() >= deadline:
            print("AVISO: %s sigue solo con %s; enlace %s" % (conn_sysname, " ".join(modes) or "-", ln))
            return False
        reprobe(conn_sysname)
        time.sleep(3)


def cmd_override(a):
    if os.geteuid() != 0:
        sys.exit("override necesita root (sudo)")
    lk = lockdown()
    if lk != "none":
        sys.exit("kernel lockdown '%s' (Secure Boot): debugfs no acepta edid_override. Ver README, seccion EDID." % lk)
    if not os.path.ismount("/sys/kernel/debug"):
        os.system("mount -t debugfs debugfs /sys/kernel/debug")
    if a.reset:
        names = [a.connector] if a.connector else []
        if not names and os.path.exists(STATE):
            names = open(STATE).read().split()
        for n in names:
            p = debugfs_override_path(n)
            if p:
                with open(p, "w") as f:
                    f.write("reset")
                write_link(n, "0 0")  # valor no valido = amdgpu borra el enlace preferido
                reprobe(n)
                print("override quitado en %s" % n)
        if os.path.exists(STATE):
            os.unlink(STATE)
        return 0
    data = open(a.edid, "rb").read()
    target = None
    deadline = time.monotonic() + a.wait
    want = edid_summary(data) or {}
    while target is None:
        for c in drm_connectors():
            if "-DP-" not in c["name"] or c["status"] != "connected":
                continue
            if a.connector and not c["name"].endswith("-" + a.connector) and c["name"] != a.connector:
                continue
            s = edid_summary(c["edid"]) or {}
            if c["edid"] == data:
                print("%s ya tiene el EDID HMD" % c["name"])
                return 0 if fix_link(c["name"], 30) else 1
            # --auto: solo el conector cuyo EDID real coincide en fabricante/producto con el del visor
            if a.connector or (s.get("pnp"), s.get("product")) == (want.get("pnp"), want.get("product")):
                target = c["name"]
                break
        if target is None:
            if time.monotonic() >= deadline:
                sys.exit("no aparece ningun DP con el EDID del visor (%s %s)" % (want.get("pnp"), want.get("product")))
            time.sleep(0.5)
    p = debugfs_override_path(target)
    if not p:
        sys.exit("no existe edid_override en debugfs para %s" % target)
    with open(p, "wb") as f:
        f.write(data)
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "a") as f:
        f.write(target + "\n")
    reprobe(target)
    print("EDID HMD cargado en %s (%s)" % (target, p))
    return 0 if fix_link(target, 30) else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("info")
    p.add_argument("files", nargs="*", help="ficheros EDID; sin argumentos: todos los conectores DRM")
    p = sub.add_parser("extract")
    p.add_argument("--connector", required=True, help="p.ej. card1-DP-1")
    p.add_argument("out")
    p = sub.add_parser("make-hmd")
    p.add_argument("inp")
    p.add_argument("out")
    p.add_argument("--min-hsync", type=int, default=MIN_HSYNC_DCN201,
                   help="hsync minimo en px (8 = BC-250/DCN 2.0.1; 0 = no tocar timings)")
    p = sub.add_parser("fix-timing")
    p.add_argument("inp")
    p.add_argument("out")
    p.add_argument("--min-hsync", type=int, default=MIN_HSYNC_DCN201)
    p = sub.add_parser("override")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--edid", help="EDID modificado (de make-hmd)")
    g.add_argument("--reset", action="store_true")
    p.add_argument("--connector", help="card1-DP-1 o DP-1 (defecto: auto por fabricante/producto)")
    p.add_argument("--wait", type=float, default=0.0, help="segundos esperando al conector")
    a = ap.parse_args()

    if a.cmd == "info":
        if a.files:
            for f in a.files:
                print_info(f, open(f, "rb").read())
        else:
            for c in drm_connectors():
                if c["edid"]:
                    print_info("%s [%s]" % (c["name"], c["status"]), c["edid"])
        return 0
    if a.cmd == "extract":
        data = open("/sys/class/drm/%s/edid" % a.connector, "rb").read()
        if not data:
            sys.exit("%s no tiene EDID (¿desconectado?)" % a.connector)
        open(a.out, "wb").write(data)
        print_info(a.out, data)
        return 0
    if a.cmd in ("make-hmd", "fix-timing"):
        data = open(a.inp, "rb").read()
        if a.min_hsync > 0:
            data, changes = fix_timing(data, a.min_hsync)
            print("\n".join(changes) or "timings: nada que corregir (hsync >= %d)" % a.min_hsync)
        if a.cmd == "make-hmd":
            data, how = make_hmd(data)
            print(how)
        open(a.out, "wb").write(data)
        print_info(a.out, data)
        return 0
    return cmd_override(a)


if __name__ == "__main__":
    sys.exit(main())
