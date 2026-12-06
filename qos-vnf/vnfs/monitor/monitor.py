#!/usr/bin/env python3
"""Monitoring VNF: passive sniffer probe per DSCP class.

Per interval (1 s) and per class: pps, bps, one-way delay (OWD), and RFC 3550 jitter
for RTP-like flows, plus packet loss (sequence number gaps). CORE nodes share the
kernel clock, so OWD = t_capture - t_send (timestamp in payload) is exact.
Output: CSV (+ Prometheus metrics on :PORT if prometheus_client is available).
"""
import argparse, collections, csv, struct, threading, time
from scapy.all import sniff
from scapy.layers.inet import IP, UDP

NAMES = {46: "EF", 34: "AF41", 0: "BE"}
lock = threading.Lock()
acc = collections.defaultdict(lambda: {"pkts": 0, "bytes": 0, "owd": []})
flows = {}          # (src, sport) -> RFC3550 state
args = None


def on_packet(p):
    if IP not in p:
        return
    ip = p[IP]
    if not ip.dst.startswith(args.dst_prefix):          # ignore return traffic
        return
    name = NAMES.get(ip.tos >> 2, f"DSCP{ip.tos >> 2}")
    with lock:
        a = acc[name]; a["pkts"] += 1; a["bytes"] += ip.len
        if UDP in p and args.rtp_range[0] <= p[UDP].dport <= args.rtp_range[1]:
            d = bytes(p[UDP].payload)
            if len(d) >= 24 and d[0] >> 6 == 2:
                ts, idx = struct.unpack("!dI", d[12:24])
                owd = float(p.time) - ts
                f = flows.setdefault((ip.src, p[UDP].sport),
                                     {"transit": None, "jitter": 0.0, "last": None, "lost": 0, "cls": name})
                if f["transit"] is not None:
                    f["jitter"] += (abs(owd - f["transit"]) - f["jitter"]) / 16.0
                f["transit"], f["cls"] = owd, name
                if f["last"] is not None and idx > f["last"] + 1:
                    f["lost"] += idx - f["last"] - 1
                f["last"] = max(idx, f["last"] or 0)
                a["owd"].append(owd)


def reporter():
    prom = None
    try:
        from prometheus_client import Gauge, start_http_server
        start_http_server(args.prom_port)
        prom = {k: Gauge(f"qos_{k}", k, ["cls"]) for k in ("bps", "pps", "owd_ms", "jitter_ms", "lost")}
    except Exception:
        pass
    f = open(args.csv, "w", newline=""); w = csv.writer(f)
    w.writerow(["ts", "class", "pps", "bps", "owd_avg_ms", "owd_max_ms", "jitter_ms", "rtp_lost_total"])
    last = time.time()
    while True:
        time.sleep(args.interval)
        now = time.time(); dt = now - last; last = now
        with lock:
            snap = {k: dict(v) for k, v in acc.items()}; acc.clear()
            fl = {k: dict(v) for k, v in flows.items()}
        for cls, a in snap.items():
            owd = a["owd"]
            jit = max((v["jitter"] for v in fl.values() if v["cls"] == cls), default=0.0) * 1e3
            lost = sum(v["lost"] for v in fl.values() if v["cls"] == cls)
            row = [round(now, 3), cls, round(a["pkts"] / dt, 1), round(a["bytes"] * 8 / dt),
                   round(sum(owd) / len(owd) * 1e3, 3) if owd else "", round(max(owd) * 1e3, 3) if owd else "",
                   round(jit, 3), lost]
            w.writerow(row); f.flush()
            if args.print:
                print(f"{time.strftime('%H:%M:%S')} {cls:5s} {row[2]:8} pps {row[3]/1e6:7.3f} Mbit/s  owd={row[4]} ms  jitter={row[6]} ms  rtp_loss={row[7]}", flush=True)
            if prom:
                prom["bps"].labels(cls).set(row[3]); prom["pps"].labels(cls).set(row[2])
                prom["jitter_ms"].labels(cls).set(jit); prom["lost"].labels(cls).set(lost)
                if owd: prom["owd_ms"].labels(cls).set(row[4])


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--iface", default="eth0")
    ap.add_argument("--dst-prefix", default="10.0.9.")
    ap.add_argument("--rtp-range", nargs=2, type=int, default=[16384, 16484])
    ap.add_argument("--csv", default="monitor.csv")
    ap.add_argument("--prom-port", type=int, default=9100)
    ap.add_argument("--interval", type=float, default=1.0)
    ap.add_argument("--print", action="store_true", help="print one line per class and per interval")
    args = ap.parse_args()
    threading.Thread(target=reporter, daemon=True).start()
    sniff(iface=args.iface, prn=on_packet, store=False)