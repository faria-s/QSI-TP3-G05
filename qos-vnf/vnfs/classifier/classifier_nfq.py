#!/usr/bin/env python3
"""Classification VNF: reads packets via NFQUEUE, classifies them with Scapy, and marks DSCP.

- Trust boundary: the original DSCP is discarded and replaced by the matching rule's DSCP.
- 'rtp_check': for the EF class, only marks traffic if the UDP payload looks like RTP (version 2),
  preventing arbitrary traffic on VoIP ports from stealing priority.
- Fail-open: any error -> the packet passes through unchanged.
- Stats: a fresh stats file is written at start-up (so stale counters from a previous run never
  survive) and refreshed every second by a background thread, even when no packets arrive.
"""
import argparse, json, os, signal, sys, threading, time
from netfilterqueue import NetfilterQueue
from scapy.layers.inet import IP, UDP, TCP

DSCP = {"BE": 0, "AF41": 34, "EF": 46}


def looks_like_rtp(payload: bytes) -> bool:
    return len(payload) >= 12 and (payload[0] >> 6) == 2


def classify(ip, rules, default):
    """Return (class_name, rule_name) for a Scapy IP packet."""
    if ip.haslayer(UDP):
        proto, l4 = "udp", ip[UDP]
    elif ip.haslayer(TCP):
        proto, l4 = "tcp", ip[TCP]
    else:
        return default, "non-l4"
    for r in rules:
        lo, hi = r["dport"]
        if r["proto"] != proto or not (lo <= l4.dport <= hi):
            continue
        if r.get("rtp_check") and not looks_like_rtp(bytes(l4.payload)):
            continue
        return r["class"], r["name"]
    return default, "default"


class Classifier:
    def __init__(self, rules, default, stats_path, verbose=False):
        self.rules, self.default, self.stats_path, self.verbose = rules, default, stats_path, verbose
        self.stats = {}
        self.lock = threading.Lock()
        self.stop_evt = threading.Event()

    def handle(self, pkt):
        try:
            raw = pkt.get_payload()
            ip = IP(raw)
            cls, rule = classify(ip, self.rules, self.default)
            ip.tos = (DSCP[cls] << 2) | (ip.tos & 0x03)   # preserve ECN
            del ip.chksum                                   # only IP checksum depends on TOS
            pkt.set_payload(bytes(ip))
            with self.lock:
                s = self.stats.setdefault(rule, {"class": cls, "packets": 0, "bytes": 0})
                s["packets"] += 1; s["bytes"] += len(raw)
        except Exception as e:                              # fail-open
            print("error:", e, file=sys.stderr)
        pkt.accept()

    def dump(self):
        """Atomic write (tmp + rename) of the counters snapshot."""
        with self.lock:
            snap = {k: dict(v) for k, v in self.stats.items()}
        tmp = self.stats_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"ts": time.time(), "rules": snap}, f, indent=1)
        os.replace(tmp, self.stats_path)
        if self.verbose:
            print(time.strftime("%H:%M:%S"), " | ".join(f"{k}->{v['class']}: {v['packets']} pkts" for k, v in snap.items()) or "(no traffic)", flush=True)

    def dump_loop(self, period=1.0):
        while not self.stop_evt.wait(period):
            try:
                self.dump()
            except OSError as e:
                print("stats error:", e, file=sys.stderr)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rules", required=True)
    ap.add_argument("--queue", type=int, default=0)
    ap.add_argument("--stats", default="/tmp/classifier_stats.json")
    ap.add_argument("--verbose", action="store_true", help="print counters every 2 s")
    a = ap.parse_args()
    cfg = json.load(open(a.rules))
    c = Classifier(cfg["rules"], cfg.get("default", "BE"), a.stats, a.verbose)
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    q = NetfilterQueue(); q.bind(a.queue, c.handle)
    c.dump()                                                # overwrite any stale stats file right away
    threading.Thread(target=c.dump_loop, daemon=True).start()
    print(f"classifier active (queue {a.queue}, {len(cfg['rules'])} rules)", flush=True)
    try:
        q.run()
    except KeyboardInterrupt:
        pass
    finally:
        c.stop_evt.set(); c.dump(); q.unbind()

if __name__ == "__main__":
    main()