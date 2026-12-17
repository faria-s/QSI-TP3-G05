"""Parsers for the text the VNFs print (nft, tc, iptables, classifier_stats.json).

Used by aggregate.py (final counters of a run) and by scenario.py (live 1 s sampler -> results/vnf_live.csv).
Standard library only.
"""
from __future__ import annotations

import json
import re

CLASS_OF_HANDLE = {"10": "EF", "20": "AF41", "30": "BE"}    # HTB leaf handles set by vnfs/policer/ctl.sh
POLICE_PREF = {"1": "EF", "2": "AF41"}                       # ingress u32 filters: pref 1 -> EF, pref 2 -> AF41
_SIZE = {"": 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3}


def _suffixed(tok: str, base: int = 1000) -> float:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([KMG]?)", tok)
    if not m:
        return float("nan")
    return float(m[1]) * {"": 1, "K": base, "M": base ** 2, "G": base ** 3}[m[2]]


def split_sections(text: str) -> dict[str, str]:
    """scenario.py writes '##### <node> (exit N)' headers between the per-VNF outputs."""
    parts = re.split(r"^##### (\w+) \(exit \d+\)\s*$", text, flags=re.M)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts) - 1, 2)}


def fw_counters(txt: str) -> dict[str, float]:
    out = {}
    for name, key in (("c_rogue", "fw_rogue_pkts"), ("c_unauth", "fw_unauth_pkts")):
        m = re.search(rf"counter {name} \{{\s*packets (\d+)", txt)
        if m:
            out[key] = float(m[1])
    return out


def classifier(txt: str) -> dict[str, float]:
    out = {}
    m = re.search(r"^\s*(\d+[KMG]?)\s+\S+\s+NFQUEUE", txt, flags=re.M)
    if m:
        out["nfq_in_pkts"] = _suffixed(m[1])
    i = txt.find("{")
    if i >= 0:
        try:
            stats, _ = json.JSONDecoder().raw_decode(txt[i:])
            rules = stats["rules"]
            for name, r in rules.items():
                out[f"clf_rule_pkts:{name}"] = float(r["packets"])
            out["clf_processed_pkts"] = float(sum(r["packets"] for r in rules.values()))
        except (ValueError, KeyError, TypeError):
            pass
    return out


def tc(txt: str) -> dict[str, float]:
    """Cumulative tc counters. Baseline (tbf) -> tc_root_*; DiffServ (htb + pfifo leaves) -> tc_*_<class>."""
    out: dict[str, float] = {}
    lines = txt.splitlines()
    for i, ln in enumerate(lines):
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        nxt2 = lines[i + 2] if i + 2 < len(lines) else ""
        sent = re.search(r"Sent (\d+) bytes (\d+) pkts?(?: \(dropped (\d+), overlimits (\d+))?", nxt)
        back = re.search(r"backlog (\d+(?:\.\d+)?[KMG]?)b (\d+)p", nxt2)
        m = re.match(r"qdisc (\w+) (\d+):", ln)
        if m and sent:
            kind, handle = m[1], m[2]
            if kind in ("pfifo", "bfifo") and handle in CLASS_OF_HANDLE:
                c = CLASS_OF_HANDLE[handle]
                out[f"tc_sent_bytes:{c}"] = float(sent[1])
                out[f"tc_sent_pkts:{c}"] = float(sent[2])
                out[f"tc_drops:{c}"] = float(sent[3] or 0)
                if back:
                    out[f"tc_backlog_bytes:{c}"] = _suffixed(back[1], 1024)
                    out[f"tc_backlog_pkts:{c}"] = float(back[2])
            elif kind == "tbf":
                out["tc_root_sent_bytes"] = float(sent[1])
                out["tc_root_sent_pkts"] = float(sent[2])
                out["tc_root_drops"] = float(sent[3] or 0)
                if back:
                    out["tc_root_backlog_bytes"] = _suffixed(back[1], 1024)
                    out["tc_root_backlog_pkts"] = float(back[2])
            continue
        pol = re.match(r"\s*police \S+ rate", ln)
        if pol:
            # ' Sent N bytes M pkts (dropped D, overlimits O)' follows after a blank line
            for j in range(i + 1, min(i + 5, len(lines))):
                s = re.search(r"Sent (\d+) bytes (\d+) pkts? \(dropped (\d+)", lines[j])
                if s:
                    pref = _pref_of(lines, i)
                    if pref in POLICE_PREF:
                        c = POLICE_PREF[pref]
                        out[f"police_sent_pkts:{c}"] = float(s[2])
                        out[f"police_drops:{c}"] = float(s[3])
                    break
    return out


def _pref_of(lines: list[str], i: int) -> str | None:
    for j in range(i, max(i - 6, -1), -1):
        m = re.match(r"filter protocol ip pref (\d+) u32", lines[j])
        if m:
            return m[1]
    return None


def live_sample(fw: str, policer: str, classif: str) -> dict[str, float]:
    """Everything the dashboard plots from the three VNFs, as {metric: cumulative value}."""
    out: dict[str, float] = {}
    out.update(fw_counters(fw))
    out.update(tc(policer))
    out.update(classifier(classif))
    return out


def parse_counters(text: str, out: dict) -> None:
    """Final counters of a run (results/<tag>_vnf_counters.txt) -> aggregate.py metric keys."""
    secs = split_sections(text)
    fw = fw_counters(secs.get("fw", ""))
    for src, dst in (("fw_rogue_pkts", "fw_c_rogue"), ("fw_unauth_pkts", "fw_c_unauth")):
        if src in fw:
            out[dst] = fw[src]
    cl = classifier(secs.get("classif", ""))
    if "nfq_in_pkts" in cl:
        out["nfq_in"] = cl["nfq_in_pkts"]
    if "clf_processed_pkts" in cl:
        out["clf_processed"] = cl["clf_processed_pkts"]
    if "nfq_in" in out and "clf_processed" in out:
        out["clf_unprocessed"] = out["nfq_in"] - out["clf_processed"]
    po = secs.get("policer", "")
    if po:
        t = tc(po)
        out["tc_queue_drops"] = sum(v for k, v in t.items() if k.startswith("tc_drops:") or k == "tc_root_drops")
        out["tc_police_drops"] = sum(v for k, v in t.items() if k.startswith("police_drops:"))
