#!/usr/bin/env python3
"""Aggregate a campaign folder produced by campaign.py into tables and figures.

    python3 tools/aggregate.py results/campaign-<timestamp> [--out DIR]

Outputs (in the campaign folder unless --out):
    runs.csv      one row per run, every metric
    summary.csv   scenario x metric: n, mean, sd, min, max, ci95 (95 % half-width, Student t)
    summary.md    report-ready tables (mean ± sd) + QoS-vs-baseline comparison
    fig_*.png     figures (only if matplotlib is installed: pip install matplotlib)

Standard library only for the tables, so it also runs on a laptop away from CORE.
Primary metrics come from the CLIENTS (rtp_probe / iperf3), not from monitor.csv: the monitor's RTP
loss counter is only reliable at low load (see README). Monitor data is used for per-class throughput.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import statistics as st
import sys
from pathlib import Path

from fsutil import fix_permissions
from vnfparse import parse_counters

ORDER = ["baseline", "qos", "baseline_norogue", "qos_norogue"]
LABEL = {"baseline": "Baseline + rogue", "qos": "QoS + rogue",
         "baseline_norogue": "Baseline", "qos_norogue": "QoS"}
# metric key -> (table header, unit, decimals)
METRICS = {
    "voip_rtt_avg_ms": ("VoIP RTT mean", "ms", 2), "voip_rtt_p50_ms": ("VoIP RTT p50", "ms", 2),
    "voip_rtt_p95_ms": ("VoIP RTT p95", "ms", 2), "voip_rtt_p99_ms": ("VoIP RTT p99", "ms", 2),
    "voip_rtt_max_ms": ("VoIP RTT max", "ms", 2), "voip_jitter_ms": ("VoIP jitter (client)", "ms", 2),
    "voip_loss_pct": ("VoIP loss", "%", 2),
    "video_loss_pct": ("Video loss", "%", 2), "video_jitter_ms": ("Video jitter (iperf3)", "ms", 3),
    "video_mbps": ("Video throughput", "Mbit/s", 2),
    "bulk_mbps": ("Bulk throughput", "Mbit/s", 2), "bulk_retrans": ("Bulk TCP retransmissions", "pkts", 0),
    "rogue_loss_pct": ("Rogue loss", "%", 2),
    "fw_c_rogue": ("fw: rogue drops", "pkts", 0), "fw_c_unauth": ("fw: unauthorized drops", "pkts", 0),
    "nfq_in": ("classif: pkts entering NFQUEUE", "pkts", 0), "clf_processed": ("classif: pkts processed", "pkts", 0),
    "clf_unprocessed": ("classif: NFQUEUE pkts not processed", "pkts", 0),
    "tc_queue_drops": ("policer: queue drops (pfifo/tbf)", "pkts", 0),
    "tc_police_drops": ("policer: ingress police drops", "pkts", 0),
    "mon_mbps_EF": ("Monitor throughput EF", "Mbit/s", 2), "mon_mbps_AF41": ("Monitor throughput AF41", "Mbit/s", 2),
    "mon_mbps_BE": ("Monitor throughput BE", "Mbit/s", 2),
}
KEY_TABLE = ["voip_rtt_avg_ms", "voip_rtt_p99_ms", "voip_rtt_max_ms", "voip_loss_pct", "video_loss_pct",
             "video_jitter_ms", "bulk_mbps", "bulk_retrans"]
T95 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228,
       11: 2.201, 12: 2.179, 13: 2.160, 14: 2.145, 15: 2.131, 16: 2.120, 17: 2.110, 18: 2.101, 19: 2.093,
       20: 2.086, 25: 2.060, 30: 2.042}


# ----------------------------------------------------------------------------- parsing
def jload(p: Path):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def parse_voip(d: dict | None, out: dict) -> None:
    if not d:
        return
    for k, name in (("loss_pct", "voip_loss_pct"), ("rtt_avg_ms", "voip_rtt_avg_ms"), ("rtt_p50_ms", "voip_rtt_p50_ms"),
                    ("rtt_p95_ms", "voip_rtt_p95_ms"), ("rtt_p99_ms", "voip_rtt_p99_ms"),
                    ("rtt_max_ms", "voip_rtt_max_ms"), ("jitter_ms", "voip_jitter_ms")):
        if k in d:
            out[name] = float(d[k])


def parse_iperf(d: dict | None, out: dict, kind: str) -> None:
    end = (d or {}).get("end") or {}
    if kind == "video" and end.get("sum"):
        s = end["sum"]
        out["video_loss_pct"] = float(s.get("lost_percent", "nan"))
        out["video_jitter_ms"] = float(s.get("jitter_ms", "nan"))
        out["video_mbps"] = float(s.get("bits_per_second", "nan")) / 1e6
    if kind == "bulk" and end.get("sum_received"):
        out["bulk_mbps"] = end["sum_received"]["bits_per_second"] / 1e6
        out["bulk_retrans"] = float((end.get("sum_sent") or {}).get("retransmits", 0))


def parse_monitor(p: Path, meta: dict, out: dict) -> None:
    if not p.exists():
        return
    acc: dict[str, list[float]] = {}
    with p.open(newline="") as f:
        for r in csv.DictReader(f):
            try:
                ts = float(r["ts"])
                if meta["started_at"] <= ts <= meta["ended_at"]:
                    acc.setdefault(r["class"], []).append(float(r["bps"]) / 1e6)
            except (KeyError, ValueError, TypeError):
                continue
    for cls in ("EF", "AF41", "BE"):
        if cls in acc:
            out[f"mon_mbps_{cls}"] = sum(acc[cls]) / len(acc[cls])


def load_run(d: Path, prefix: str = "") -> dict | None:
    """Metrics of one run. In a campaign folder the files are plain (voip.json, ...); for a single
    scenario.py run they live in results/ as <tag>_voip.json, so pass prefix="<tag>_"."""
    meta = jload(d / f"{prefix}meta.json")
    if not meta:
        return None
    r: dict = {}
    parse_voip(jload(d / f"{prefix}voip.json"), r)
    parse_iperf(jload(d / f"{prefix}video.json"), r, "video")
    parse_iperf(jload(d / f"{prefix}bulk.json"), r, "bulk")
    rg = jload(d / f"{prefix}rogue.json")
    if rg and "loss_pct" in rg:
        r["rogue_loss_pct"] = float(rg["loss_pct"])
    if (d / f"{prefix}vnf_counters.txt").exists():
        parse_counters((d / f"{prefix}vnf_counters.txt").read_text(errors="replace"), r)
    parse_monitor(d / "monitor.csv", meta, r)
    return {k: v for k, v in r.items() if isinstance(v, (int, float)) and not math.isnan(v)}


# ----------------------------------------------------------------------------- statistics
def describe(xs: list[float]) -> dict:
    n = len(xs)
    mean = sum(xs) / n
    sd = st.stdev(xs) if n > 1 else float("nan")
    t = float("nan")
    if n > 1:
        df = n - 1
        t = T95.get(df) or (T95[max(k for k in T95 if k <= df)] if df <= 30 else 2.0)
    ci = t * sd / math.sqrt(n) if n > 1 else float("nan")
    return {"n": n, "mean": mean, "sd": sd, "min": min(xs), "max": max(xs), "ci95": ci}


def fmt(x: float, dec: int) -> str:
    return "–" if x != x else f"{x:.{dec}f}"


def cell(s: dict | None, dec: int) -> str:
    if not s:
        return "–"
    return f"{fmt(s['mean'], dec)} ± {fmt(s['sd'], dec)}" if s["n"] > 1 else fmt(s["mean"], dec)


# ----------------------------------------------------------------------------- outputs
def write_tables(out: Path, runs: dict, stats: dict, manifest: dict | None, dur) -> None:
    keys = [k for k in METRICS if any(k in r for rs in runs.values() for r in rs)]
    with (out / "runs.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["scenario", "run"] + keys)
        for sc in runs:
            for i, r in enumerate(runs[sc], 1):
                w.writerow([sc, i] + [round(r[k], 4) if k in r else "" for k in keys])
    with (out / "summary.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["scenario", "metric", "unit", "n", "mean", "sd", "min", "max", "ci95"])
        for sc in stats:
            for k in keys:
                s = stats[sc].get(k)
                if s:
                    w.writerow([sc, k, METRICS[k][1], s["n"]] + [round(s[x], 4) for x in ("mean", "sd", "min", "max", "ci95")])

    scs = [s for s in ORDER if s in stats] + [s for s in stats if s not in ORDER]
    L = ["# Campaign summary", ""]
    if manifest:
        bad = [r for r in manifest["runs"] if not r["ok"]]
        L += [f"- Duration per run: {manifest.get('duration', dur)} s; repetitions requested: {manifest.get('reps')}",
              f"- Runs OK: {len(manifest['runs']) - len(bad)}/{len(manifest['runs'])}"]
        L += [f"- FAILED: {r['scenario']} run{r['run']} ({r['note']})" for r in bad]
        L.append("")
    L += ["Values are mean ± sample standard deviation over the n runs of each scenario.", "",
          "## Key metrics", "",
          "| Metric | " + " | ".join(f"{LABEL.get(s, s)} (n={stats[s][next(iter(stats[s]))]['n']})" for s in scs) + " |",
          "|---|" + "---|" * len(scs)]
    for k in KEY_TABLE:
        if any(k in stats[s] for s in scs):
            h, u, dec = METRICS[k]
            L.append(f"| {h} ({u}) | " + " | ".join(cell(stats[s].get(k), dec) for s in scs) + " |")
    L += ["", "## Full table", "",
          "| Metric | " + " | ".join(LABEL.get(s, s) for s in scs) + " |", "|---|" + "---|" * len(scs)]
    for k in keys:
        h, u, dec = METRICS[k]
        L.append(f"| {h} ({u}) | " + " | ".join(cell(stats[s].get(k), dec) for s in scs) + " |")
    L += ["", "## QoS vs baseline", "",
          "Ratio of means (QoS / baseline); < 1 is better for delay/loss, > 1 is better for throughput. "
          "`sig.` = the 95 % confidence intervals of the two means do not overlap (rough check; use ≥ 5 runs).", "",
          "| Condition | Metric | Baseline | QoS | QoS / baseline | sig. |", "|---|---|---|---|---|---|"]
    for cond, b, q in (("with rogue", "baseline", "qos"), ("without rogue", "baseline_norogue", "qos_norogue")):
        if b in stats and q in stats:
            for k in ("voip_rtt_avg_ms", "voip_rtt_p99_ms", "voip_loss_pct", "video_loss_pct", "bulk_mbps"):
                sb, sq = stats[b].get(k), stats[q].get(k)
                if not sb or not sq:
                    continue
                dec = METRICS[k][2]
                ratio = sq["mean"] / sb["mean"] if sb["mean"] else float("nan")
                sig = "–"
                if sb["n"] > 1 and sq["n"] > 1:
                    sig = "yes" if abs(sb["mean"] - sq["mean"]) > sb["ci95"] + sq["ci95"] else "no"
                L.append(f"| {cond} | {METRICS[k][0]} ({METRICS[k][1]}) | {fmt(sb['mean'], dec)} | {fmt(sq['mean'], dec)} | "
                         f"{fmt(ratio, 2) if sb['mean'] else 'n/a'} | {sig} |")
    L += ["", "## Notes", "",
          "- Primary metrics come from the clients (rtp_probe, iperf3). The monitor's RTP loss counter is not used.",
          "- The two *+ rogue* scenarios measure the effect of the attacker together with the VNF chain "
          "(in QoS the firewall drops the rogue); the no-rogue scenarios isolate DiffServ marking, policing and HTB."]
    (out / "summary.md").write_text("\n".join(L) + "\n")


def write_figures(out: Path, runs: dict, stats: dict) -> bool:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return False
    # categorical slots 1 and 2 of the validated default palette (blue, orange); light surface
    col = {"baseline": "#257de0", "qos": "#f47230"}
    ink, mute, grid = "#191919", "#666666", "#e3e3e3"
    panels = [("voip_rtt_avg_ms", "VoIP RTT mean (ms)"), ("voip_rtt_p99_ms", "VoIP RTT p99 (ms)"),
              ("voip_loss_pct", "VoIP loss (%)"), ("video_loss_pct", "Video loss (%)"),
              ("bulk_mbps", "Bulk throughput (Mbit/s)"), ("bulk_retrans", "Bulk TCP retransmissions")]
    panels = [p for p in panels if any(p[0] in s for s in stats.values())]
    conds = [(c, b, q) for c, b, q in (("Without rogue", "baseline_norogue", "qos_norogue"),
                                       ("With rogue", "baseline", "qos")) if b in stats or q in stats]
    if not panels or not conds:
        return False
    ncol = 3
    nrow = math.ceil(len(panels) / ncol)
    fig, axes = plt.subplots(nrow, ncol, figsize=(4.1 * ncol, 3.3 * nrow), squeeze=False)
    fig.patch.set_facecolor("white")
    w = 0.36
    for ax, (key, title) in zip(axes.flat, panels):
        ax.set_facecolor("white")
        for ci, (cname, b, q) in enumerate(conds):
            for j, (sc, mode) in enumerate(((b, "baseline"), (q, "qos"))):
                s = stats.get(sc, {}).get(key)
                if not s:
                    continue
                x = ci + (j - 0.5) * (w + 0.04)
                ax.bar(x, s["mean"], w, color=col[mode], hatch="" if mode == "baseline" else "///",
                       edgecolor="white" if mode == "baseline" else "#ffffff", linewidth=0, zorder=2)
                if s["n"] > 1:
                    ax.errorbar(x, s["mean"], yerr=s["ci95"], color=ink, capsize=3, lw=1, zorder=4)
                ys = [r[key] for r in runs[sc] if key in r]
                ax.scatter([x + (i - (len(ys) - 1) / 2) * 0.02 for i in range(len(ys))], ys, s=10, color=ink,
                           alpha=.55, zorder=5, linewidths=0)
        ax.set_xticks(range(len(conds)), [c[0] for c in conds], color=ink, fontsize=9)
        ax.set_title(title, loc="left", fontsize=10, color=ink)
        ax.set_ylim(bottom=0)
        ax.grid(axis="y", color=grid, lw=.8, zorder=0)
        ax.tick_params(colors=mute, length=0, labelsize=8)
        for sp in ax.spines.values():
            sp.set_visible(False)
    for ax in list(axes.flat)[len(panels):]:
        ax.axis("off")
    from matplotlib.patches import Patch
    fig.legend(handles=[Patch(facecolor=col["baseline"], label="Baseline (FIFO/TBF)"),
                        Patch(facecolor=col["qos"], hatch="///", edgecolor="white", label="QoS (fw + classifier + HTB)")],
               loc="upper right", ncol=2, frameon=False, fontsize=9)
    fig.suptitle("Mean ± 95 % CI; dots = individual runs", x=0.01, ha="left", fontsize=9, color=mute)
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    fig.savefig(out / "fig_overview.png", dpi=170)
    plt.close(fig)
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("campaign", type=Path)
    ap.add_argument("--out", type=Path, default=None)
    a = ap.parse_args()
    os.umask(0o022)
    out = a.out or a.campaign
    out.mkdir(parents=True, exist_ok=True)
    manifest = jload(a.campaign / "campaign.json")

    runs: dict[str, list[dict]] = {}
    for sd in sorted(p for p in a.campaign.iterdir() if p.is_dir()):
        rs = [r for rd in sorted(sd.glob("run*"), key=lambda p: int(re.sub(r"\D", "", p.name) or 0))
              if (r := load_run(rd))]
        if rs:
            runs[sd.name] = rs
    if not runs:
        print(f"no runs found in {a.campaign}", file=sys.stderr)
        return 1
    stats = {sc: {k: describe([r[k] for r in rs if k in r]) for k in METRICS if any(k in r for r in rs)}
             for sc, rs in runs.items()}
    write_tables(out, runs, stats, manifest, None)
    figs = write_figures(out, runs, stats)
    fix_permissions(out, Path(__file__).resolve().parents[1])
    print(f"[aggregate] {sum(map(len, runs.values()))} runs in {len(runs)} scenarios -> {out}")
    print("  runs.csv, summary.csv, summary.md" + (", fig_overview.png" if figs else "  (no matplotlib: figures skipped)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
