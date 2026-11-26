#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
pcap_to_replay.py - convierte la TSV de tshark (analyze_pcap.sh) en:
  timeline.tsv       cada transferencia con su decodificacion (pico_dp.decode)
  out_reports.json   informes PC->visor unicos, para:  pico_dp.py replay out_reports.json
  resumen.txt        conteos, frecuencias por tipo, cambios de codigo de estado y
                     (con --markers) que paso en cada paso del guion de captura
"""
import argparse
import collections
import csv
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "linux"))
try:
    import pico_dp
except ImportError:  # el analisis sigue funcionando, solo sin decodificar
    pico_dp = None

DATA_FIELDS = ("usbhid.data", "usb.capdata", "usb.data_fragment", "usb.control.Response")


def payload(row):
    for k in DATA_FIELDS:
        v = (row.get(k) or "").strip()
        if v:
            try:
                return bytes.fromhex(v.replace(":", ""))
            except ValueError:
                pass
    return b""


def label_out(b):
    if len(b) >= 6 and b[0] == 0xAA and b[1:5] == b"\x64\x64\x72\x72":
        return "frecuencia DP " + {0x48: "72 Hz", 0x5A: "90 Hz"}.get(b[5], "0x%02x" % b[5])
    if len(b) >= 3 and b[0] == 0xAA and b[1] == 0 and b[2] in (0, 1) and not any(b[3:]):
        return "chaperone " + ("ack" if b[2] else "peticion")
    if b[:1] == b"\xaa":
        return "0xAA desconocido (haptica?)"
    return ""


def short_in(b):
    if pico_dp and len(b) >= 3:
        d = pico_dp.decode(b)
        return d, pico_dp.format_msg(d)
    return None, ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("tsv")
    ap.add_argument("--out", default=".")
    ap.add_argument("--markers", help="markers.csv del script de Windows")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)

    rows = []
    with open(a.tsv, newline="", encoding="utf-8", errors="replace") as f:
        for row in csv.DictReader(f, delimiter="\t"):
            b = payload(row)
            if not b:
                continue
            try:
                t = float(row.get("frame.time_epoch") or 0)
            except ValueError:
                t = 0.0
            src = (row.get("usb.src") or "").strip()
            out_dir = src == "host" if src else (row.get("usb.irp_info.direction") or "").strip() in ("0", "0x00")
            rows.append({"t": t, "out": out_dir, "ep": row.get("usb.endpoint_address", ""),
                         "tt": row.get("usb.transfer_type", ""), "addr": row.get("usb.device_address", ""),
                         "req": row.get("usb.setup.bRequest", "") or row.get("usbhid.setup.bRequest", ""), "b": b})
    if not rows:
        print("no hay transferencias con datos en %s" % a.tsv)
        return 1
    rows.sort(key=lambda r: r["t"])

    # Heuristica (sin descriptores): quedarse con la direccion USB que recibe informes 0xAA
    addrs = collections.Counter(r["addr"] for r in rows if r["out"] and r["b"][:1] == b"\xaa")
    if addrs and len({r["addr"] for r in rows}) > 1:
        keep = addrs.most_common(1)[0][0]
        rows = [r for r in rows if r["addr"] == keep]
        print("  heuristica: dispositivo con informes 0xAA = direccion %s" % keep)

    t0 = rows[0]["t"]
    markers = []
    if a.markers and os.path.exists(a.markers):
        with open(a.markers, newline="", encoding="utf-8", errors="replace") as f:
            for m in csv.DictReader(f):
                try:
                    markers.append((float(m["epoch_utc"]) - t0, m["step"]))
                except (KeyError, ValueError):
                    pass

    outs = collections.OrderedDict()
    in_count, in_first, in_last, samples = collections.Counter(), {}, {}, collections.defaultdict(list)
    status_changes, last_status = [], None
    with open(os.path.join(a.out, "timeline.tsv"), "w", encoding="utf-8") as tl:
        tl.write("t_rel\tdir\tep\ttipo_xfer\tlen\thex16\tdecodificado\n")
        for r in rows:
            tr = r["t"] - t0
            b = r["b"]
            if r["out"]:
                key = b.hex()
                o = outs.setdefault(key, {"hex": key, "count": 0, "first_t": round(tr, 4), "ep": r["ep"],
                                          "xfer": r["tt"], "bRequest": r["req"], "label": label_out(b)})
                o["count"] += 1
                o["last_t"] = round(tr, 4)
                desc = o["label"]
            else:
                d, desc = short_in(b)
                k = d["name"] if d else "?"
                in_count[k] += 1
                in_first.setdefault(k, tr)
                in_last[k] = tr
                if d and len(samples[k]) < 5:
                    samples[k].append({"t": round(tr, 4), "hex": b.hex(), "dec": {x: y for x, y in d.items() if x != "raw"}})
                if d and d.get("type") == 3 and d.get("status") != last_status:
                    last_status = d["status"]
                    status_changes.append((tr, last_status))
            tl.write("%.4f\t%s\t%s\t%s\t%d\t%s\t%s\n" % (tr, "OUT" if r["out"] else "IN", r["ep"], r["tt"], len(b),
                                                         b[:16].hex(" "), desc))

    with open(os.path.join(a.out, "out_reports.json"), "w", encoding="utf-8") as f:
        json.dump(list(outs.values()), f, indent=1)
    with open(os.path.join(a.out, "muestras_in.json"), "w", encoding="utf-8") as f:
        json.dump(samples, f, indent=1, default=str)

    L = []
    dur = rows[-1]["t"] - t0
    L.append("captura: %d transferencias con datos en %.1f s" % (len(rows), dur))
    L.append("")
    L.append("PC -> visor (%d informes distintos):" % len(outs))
    for i, o in enumerate(outs.values()):
        L.append("  [%d] x%-5d t=%8.3f..%8.3f ep=%s %-24s %s" % (i, o["count"], o["first_t"], o["last_t"], o["ep"],
                                                                o["label"] or "-", o["hex"][:40] + "..."))
    L.append("")
    L.append("visor -> PC por tipo:")
    for k, n in in_count.most_common():
        span = in_last[k] - in_first[k]
        L.append("  %-10s %7d  ~%6.1f Hz" % (k, n, (n - 1) / span if n > 1 and span > 0 else 0))
    if status_changes:
        L.append("")
        L.append("codigo de estado (tipo 3) a lo largo del tiempo:")
        for tr, s in status_changes:
            near = [m for m in markers if m[0] <= tr]
            L.append("  t=%8.3f  codigo=%2d   (ultimo paso: %s)" % (tr, s, near[-1][1] if near else "-"))
    if markers:
        L.append("")
        L.append("pasos del guion (markers.csv) y lo que se envio entre cada uno:")
        bounds = markers + [(dur + 1, "fin")]
        for (ta, step), (tb, _) in zip(bounds, bounds[1:]):
            sent = collections.Counter(label_out(r["b"]) or r["b"][:6].hex() for r in rows
                                       if r["out"] and ta <= r["t"] - t0 < tb)
            got = collections.Counter((short_in(r["b"])[0] or {}).get("name", "?") for r in rows
                                      if not r["out"] and ta <= r["t"] - t0 < tb)
            L.append("  t=%8.3f %s" % (ta, step))
            if sent:
                L.append("      OUT: " + ", ".join("%s x%d" % kv for kv in sent.most_common()))
            if got:
                L.append("      IN : " + ", ".join("%s x%d" % kv for kv in got.most_common()))
    text = "\n".join(L)
    with open(os.path.join(a.out, "resumen.txt"), "w", encoding="utf-8") as f:
        f.write(text + "\n")
    print(text)
    print("\nficheros: timeline.tsv, out_reports.json, muestras_in.json, resumen.txt en %s" % a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
