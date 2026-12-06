#!/usr/bin/env python3
"""Classification VNF: reads packets via NFQUEUE, classifies them with Scapy, and marks DSCP.

- Trust boundary: the original DSCP is discarded and replaced by the matching rule's DSCP.
- 'rtp_check': for the EF class, only marks traffic if the UDP payload looks like RTP (version 2),
  preventing arbitrary traffic on VoIP ports from stealing priority.
- Fail-open: any error -> the packet passes through unchanged.
"""
import argparse, json, os, signal, sys, time
from netfilterqueue import NetfilterQueue
from scapy.layers.inet import IP, UDP, TCP

DSCP = {"BE": 0, "CS1": 8, "AF41": 34, "EF": 46}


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
        self.stats, self.last_dump = {}, 0.0

    def handle(self, pkt):
        try:
            raw = pkt.get_payload()
            ip = IP(raw)
            cls, rule = classify(ip, self.rules, self.default)
            ip.tos = (DSCP[cls] << 2) | (ip.tos & 0x03)   # preserve ECN
            del ip.chksum                                   # only IP checksum depends on TOS
            pkt.set_payload(bytes(ip))
            s = self.stats.setdefault(rule, {"class": cls, "packets": 0, "bytes": 0})
            s["packets"] += 1; s["bytes"] += len(raw)
            self.maybe_dump()
        except Exception as e:                              # fail-open
            print("error:", e, file=sys.stderr)
        pkt.accept()

    def maybe_dump(self, force=False):
        now = time.time()
        if force or now - self.last_dump > 2:
            with open(self.stats_path, "w") as f:
                json.dump({"ts": now, "rules": self.stats}, f, indent=1)
            self.last_dump = now
            if self.verbose:
                print(time.strftime("%H:%M:%S"), " | ".join(f"{k}->{v['class']}: {v['packets']} pkts" for k, v in self.stats.items()) or "(no traffic)", flush=True)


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
    print(f"classifier active (queue {a.queue}, {len(cfg['rules'])} rules)", flush=True)
    try:
        q.run()
    except KeyboardInterrupt:
        pass
    finally:
        c.maybe_dump(force=True); q.unbind()

if __name__ == "__main__":
    main()