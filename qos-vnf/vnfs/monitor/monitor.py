#!/usr/bin/env python3
"""Monitoring VNF: passive sniffer probe per DSCP class.

Per interval (1 s) and per class: pps, bps, one-way delay (OWD), and RFC 3550 jitter
for RTP-like flows, plus packet loss (sequence number gaps). CORE nodes share the
kernel clock, so OWD = t_capture - t_send (timestamp in payload) is exact.
Every known class (EF/AF41/BE) is reported every interval (zeros when idle, so consumers never
see a frozen last value). Flows idle for FLOW_TTL seconds are retired: their lost packets are
folded into a per-class closed total and their jitter stops contaminating later runs.
With --flows name=ip,... the same figures are also kept per source host (voip, video, bulk, rogue),
which is how the DSCP classes are told apart from the clients (the rogue is not a class).
Output: monitor.csv (per class) and monitor_flows.csv (per flow), read by dashboard/server.py.
"""
import argparse, collections, csv, struct, threading, time
from scapy.all import sniff
from scapy.layers.inet import IP, UDP

NAMES = {46: "EF", 34: "AF41", 0: "BE"}
FLOW_TTL = 3.0                 # s without packets -> flow is retired
lost_closed = collections.defaultdict(int)   # class -> packets lost by retired flows
lock = threading.Lock()
acc = collections.defaultdict(lambda: {"pkts": 0, "bytes": 0, "owd": []})
flows = {}          # (src, sport) -> RFC3550 state
facc = collections.defaultdict(lambda: {"pkts": 0, "bytes": 0, "owd": []})   # per named host
fjit = {}           # host name -> RFC3550 jitter of its RTP stream
host_name = {}      # source IP -> flow name (from --flows)
args = None


def on_packet(p):
    if IP not in p:
        return
    ip = p[IP]
    if not ip.dst.startswith(args.dst_prefix):          # ignore return traffic
        return
    name = NAMES.get(ip.tos >> 2, f"DSCP{ip.tos >> 2}")
    host = host_name.get(ip.src)
    with lock:
        a = acc[name]; a["pkts"] += 1; a["bytes"] += ip.len
        if host:
            fa = facc[host]; fa["pkts"] += 1; fa["bytes"] += ip.len
        if UDP in p and args.rtp_range[0] <= p[UDP].dport <= args.rtp_range[1]:
            d = bytes(p[UDP].payload)
            if len(d) >= 24 and d[0] >> 6 == 2:
                ts, idx = struct.unpack("!dI", d[12:24])
                owd = float(p.time) - ts
                f = flows.setdefault((ip.src, p[UDP].sport),
                                     {"transit": None, "jitter": 0.0, "last": None, "lost": 0, "cls": name, "seen": 0.0})
                if f["transit"] is not None:
                    f["jitter"] += (abs(owd - f["transit"]) - f["jitter"]) / 16.0
                f["transit"], f["cls"], f["seen"] = owd, name, time.time()
                if f["last"] is not None and idx > f["last"] + 1:
                    f["lost"] += idx - f["last"] - 1
                f["last"] = max(idx, f["last"] or 0)
                a["owd"].append(owd)
                if host:
                    facc[host]["owd"].append(owd)
                    fjit[host] = f["jitter"]


def reporter():
    f = open(args.csv, "w", newline=""); w = csv.writer(f)
    w.writerow(["ts", "class", "pps", "bps", "owd_avg_ms", "owd_max_ms", "jitter_ms", "rtp_lost_total", "pkts", "bytes"])
    ff = fw = None
    if host_name:
        ff = open(args.flows_csv, "w", newline=""); fw = csv.writer(ff)
        fw.writerow(["ts", "flow", "pps", "bps", "owd_avg_ms", "owd_max_ms", "jitter_ms", "pkts", "bytes"])
    last = time.time()
    while True:
        time.sleep(args.interval)
        now = time.time(); dt = now - last; last = now
        with lock:
            snap = {k: dict(v) for k, v in acc.items()}; acc.clear()
            for k in [k for k, v in flows.items() if v["seen"] and now - v["seen"] > FLOW_TTL]:
                lost_closed[flows[k]["cls"]] += flows[k]["lost"]; del flows[k]
            fl = {k: dict(v) for k, v in flows.items()}
            lost_closed_snap = dict(lost_closed)
            fsnap = {k: dict(v) for k, v in facc.items()}; facc.clear()
            fj = dict(fjit)
        classes = set(snap) | set(NAMES.values())
        for cls in sorted(classes):
            a = snap.get(cls, {"pkts": 0, "bytes": 0, "owd": []})
            owd = a["owd"]
            # jitter only from flows that sent in this interval (blank when no RTP samples)
            live = [v["jitter"] for v in fl.values() if v["cls"] == cls and now - v["seen"] <= args.interval * 2]
            jit = (max(live) * 1e3) if (owd and live) else ""
            lost = lost_closed_snap.get(cls, 0) + sum(v["lost"] for v in fl.values() if v["cls"] == cls)
            row = [round(now, 3), cls, round(a["pkts"] / dt, 1), round(a["bytes"] * 8 / dt),
                   round(sum(owd) / len(owd) * 1e3, 3) if owd else "", round(max(owd) * 1e3, 3) if owd else "",
                   round(jit, 3) if jit != "" else "", lost, a["pkts"], a["bytes"]]
            w.writerow(row); f.flush()
            if args.print:
                print(f"{time.strftime('%H:%M:%S')} {cls:5s} {row[2]:8} pps {row[3]/1e6:7.3f} Mbit/s  owd={row[4]} ms  jitter={row[6]} ms  rtp_loss={row[7]}", flush=True)
        for name in (sorted(set(host_name.values())) if fw else []):
            a = fsnap.get(name, {"pkts": 0, "bytes": 0, "owd": []}); owd = a["owd"]
            fw.writerow([round(now, 3), name, round(a["pkts"] / dt, 1), round(a["bytes"] * 8 / dt),
                         round(sum(owd) / len(owd) * 1e3, 3) if owd else "", round(max(owd) * 1e3, 3) if owd else "",
                         round(fj[name] * 1e3, 3) if owd and name in fj else "", a["pkts"], a["bytes"]])
            ff.flush()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--iface", default="eth0")
    ap.add_argument("--dst-prefix", default="10.0.9.")
    ap.add_argument("--rtp-range", nargs=2, type=int, default=[16384, 16484])
    ap.add_argument("--csv", default="monitor.csv")
    ap.add_argument("--flows", default="", help="name=ip,name=ip,... per-host accounting (e.g. voip=10.0.1.11,rogue=10.0.1.99)")
    ap.add_argument("--flows-csv", default="monitor_flows.csv")
    ap.add_argument("--interval", type=float, default=1.0)
    ap.add_argument("--print", action="store_true", help="print one line per class and per interval")
    args = ap.parse_args()
    host_name.update({ip: n for n, ip in (kv.split("=", 1) for kv in args.flows.split(",") if "=" in kv)})
    threading.Thread(target=reporter, daemon=True).start()
    sniff(iface=args.iface, prn=on_packet, store=False)
