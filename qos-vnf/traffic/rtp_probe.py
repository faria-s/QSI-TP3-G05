#!/usr/bin/env python3
"""RTP-like probe (G.711, 20 ms): echo server + client measuring RTT, jitter, and packet loss.

Packet = RTP header (12 B, version 2) + [t_send:double, idx:uint32] + padding up to --size.
  server:  rtp_probe.py server --port 16384
  client:  rtp_probe.py client --dst 10.0.9.11 --port 16384 --pps 50 --duration 30 --csv x.csv --json x.json
  --tos N  forces the TOS byte on the socket (to test the VNF in isolation or simulate a malicious host).
"""
import argparse, csv, json, socket, statistics, struct, threading, time

HDR = "!BBHII"   # V/P/X/CC, M/PT, seq, timestamp, SSRC


def build(idx, size, ssrc=0x1234):
    now = time.time()
    h = struct.pack(HDR, 0x80, 0, idx & 0xFFFF, (idx * 160) & 0xFFFFFFFF, ssrc)
    return (h + struct.pack("!dI", now, idx)).ljust(size, b"\0"), now


def server(a):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("0.0.0.0", a.port))
    while True:
        d, addr = s.recvfrom(2048)
        s.sendto(d, addr)


def client(a):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    if a.tos is not None:
        s.setsockopt(socket.IPPROTO_IP, socket.IP_TOS, a.tos)
    s.settimeout(0.2)
    sent, rtts, done = {}, {}, threading.Event()

    def rx():
        while not done.is_set():
            try:
                d, _ = s.recvfrom(2048)
            except socket.timeout:
                continue
            t = time.time()
            if len(d) >= 24:
                ts, idx = struct.unpack("!dI", d[12:24])
                rtts[idx] = (t - ts) * 1e3

    th = threading.Thread(target=rx, daemon=True); th.start()
    n, step = int(a.pps * a.duration), 1.0 / a.pps
    t0 = time.perf_counter()
    for i in range(n):
        pkt, ts = build(i, a.size)
        sent[i] = ts
        s.sendto(pkt, (a.dst, a.port))
        delay = t0 + (i + 1) * step - time.perf_counter()
        if delay > 0:
            time.sleep(delay)
    time.sleep(1.0); done.set(); th.join()

    ordered = [rtts[i] for i in sorted(rtts)]
    res = {"sent": n, "received": len(ordered), "loss_pct": round(100 * (1 - len(ordered) / n), 2) if n else 0}
    if ordered:
        q = statistics.quantiles(ordered, n=100) if len(ordered) > 2 else [ordered[0]] * 99
        res.update(rtt_min_ms=round(min(ordered), 3), rtt_avg_ms=round(statistics.mean(ordered), 3),
                   rtt_p50_ms=round(q[49], 3), rtt_p95_ms=round(q[94], 3), rtt_p99_ms=round(q[98], 3),
                   rtt_max_ms=round(max(ordered), 3),
                   jitter_ms=round(statistics.mean(abs(x - y) for x, y in zip(ordered, ordered[1:])), 3) if len(ordered) > 1 else 0)
    if a.csv:
        with open(a.csv, "w", newline="") as f:
            w = csv.writer(f); w.writerow(["idx", "t_send", "rtt_ms"])
            for i in range(n):
                w.writerow([i, round(sent[i], 6), round(rtts[i], 3) if i in rtts else ""])
    if a.json:
        json.dump(res, open(a.json, "w"), indent=1)
    print(json.dumps(res))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["server", "client"])
    ap.add_argument("--dst", default="127.0.0.1"); ap.add_argument("--port", type=int, default=16384)
    ap.add_argument("--pps", type=float, default=50); ap.add_argument("--size", type=int, default=172)
    ap.add_argument("--duration", type=float, default=10); ap.add_argument("--tos", type=int)
    ap.add_argument("--csv"); ap.add_argument("--json")
    a = ap.parse_args()
    server(a) if a.mode == "server" else client(a)