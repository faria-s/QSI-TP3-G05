#!/usr/bin/env python3
"""Live dashboard for the QoS experiments: one process, standard library only, no containers.

    python3 dashboard/server.py                 # http://localhost:8000
    python3 dashboard/server.py --port 8080 --results qos-vnf/results

Run it on the host (the repo is bind-mounted into the CORE container, so it sees the files the
experiments write). It only reads files:

    results/monitor.csv          per DSCP class  (monitor VNF)
    results/monitor_flows.csv    per client      (voip / video / bulk / rogue)
    results/vnf_live.csv         fw / classifier / policer counters, 1 s (scenario.py)
    results/<tag>_meta.json      + <tag>_voip.json, _video.json, _bulk.json   (client results of a run)
    results/campaign-*/          repeated runs (campaign.py)
    .qos-runs/current-experiment.json   is an experiment running right now?

Endpoints: / (UI), /api/{status,runs,run,campaigns,campaign}, /metrics (Prometheus text format, if you
still want to scrape it from a Prometheus/Grafana).
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent / "qos-vnf"
sys.path.insert(0, str(ROOT / "tools"))
import aggregate  # noqa: E402  (client metrics of a run, statistics)

RESULTS = ROOT / "results"
STATE = ROOT / ".qos-runs" / "current-experiment.json"
MARGIN_BEFORE, MARGIN_AFTER = 3.0, 2.0       # seconds shown around a run
LIVE_WINDOW = 120.0                           # seconds shown when no run is selected
SAFE = re.compile(r"^[\w.-]+$")
CLASSES = ("EF", "AF41", "BE")
FLOWS = ("voip", "video", "bulk", "rogue")


# ----------------------------------------------------------------------------- file access
_cache: dict[str, tuple[tuple[float, int], list]] = {}


def _num(x: str):
    if x == "" or x is None:
        return None
    try:
        return float(x)
    except ValueError:
        return None


def read_csv(path: Path) -> list[dict]:
    """Whole CSV as dicts (numbers converted, '' -> None). Cached by (mtime, size)."""
    try:
        st = path.stat()
    except OSError:
        return []
    key = (st.st_mtime, st.st_size)
    hit = _cache.get(str(path))
    if hit and hit[0] == key:
        return hit[1]
    rows: list[dict] = []
    try:
        with path.open(newline="") as f:
            for r in csv.DictReader(f):
                try:
                    rows.append({k: (v if k in ("class", "flow", "metric") else _num(v)) for k, v in r.items() if k})
                except AttributeError:
                    continue
    except OSError:
        return []
    rows = [r for r in rows if r.get("ts") is not None]
    _cache[str(path)] = (key, rows)
    return rows


def jload(p: Path):
    return aggregate.jload(p)


def experiment_state() -> dict:
    d = jload(STATE) or {}
    return {"active": bool(d.get("active")), "mode": d.get("mode"), "tag": d.get("tag"), "rogue": d.get("rogue"),
            "started_at": d.get("started_at"), "duration": d.get("duration")}


# ----------------------------------------------------------------------------- series
def _series_table(rows: list[dict], key: str, names: tuple[str, ...], t0: float, t1: float) -> dict:
    out = {n: {"t": [], "mbps": [], "pps": [], "owd": [], "owd_max": [], "jitter": []} for n in names}
    for r in rows:
        n = r.get(key)
        if n in out and t0 <= r["ts"] <= t1:
            o = out[n]
            o["t"].append(round(r["ts"] - t0, 2))
            o["mbps"].append(None if r.get("bps") is None else round(r["bps"] / 1e6, 4))
            o["pps"].append(r.get("pps"))
            o["owd"].append(r.get("owd_avg_ms"))
            o["owd_max"].append(r.get("owd_max_ms"))
            o["jitter"].append(r.get("jitter_ms"))
    return {n: o for n, o in out.items() if o["t"]}


def vnf_series(rows: list[dict], t0: float, t1: float) -> dict:
    """Cumulative counters (results/vnf_live.csv) -> rates / gauges, one point per 1 s sample."""
    by_ts: dict[float, dict[str, float]] = {}
    for r in rows:
        if t0 <= r["ts"] <= t1 and r.get("value") is not None:
            by_ts.setdefault(r["ts"], {})[r["metric"]] = r["value"]
    ts_sorted = sorted(by_ts)
    out: dict[str, dict] = {}

    def put(name: str, t: float, v: float) -> None:
        s = out.setdefault(name, {"t": [], "v": []})
        s["t"].append(round(t - t0, 2))
        s["v"].append(round(v, 4))

    prev_t, prev = None, None
    for ts in ts_sorted:
        cur = by_ts[ts]
        for k, v in cur.items():                     # gauges
            if k.startswith("tc_backlog_pkts:"):
                put(f"backlog_pkts:{k.split(':')[1]}", ts, v)
            elif k == "tc_root_backlog_pkts":
                put("backlog_pkts:FIFO", ts, v)
        if prev is not None and ts > prev_t:
            dt = ts - prev_t
            for k, v in cur.items():
                if k not in prev or v < prev[k]:      # new counter or reset (mode change) -> no rate
                    continue
                d = (v - prev[k]) / dt
                if k == "fw_rogue_pkts":
                    put("drop_pps:fw_rogue", ts, d)
                elif k == "fw_unauth_pkts":
                    put("drop_pps:fw_unauth", ts, d)
                elif k.startswith("police_drops:"):
                    put(f"drop_pps:police_{k.split(':')[1]}", ts, d)
                elif k.startswith("tc_drops:"):
                    put(f"drop_pps:queue_{k.split(':')[1]}", ts, d)
                elif k == "tc_root_drops":
                    put("drop_pps:queue_FIFO", ts, d)
                elif k.startswith("tc_sent_bytes:"):
                    put(f"egress_mbps:{k.split(':')[1]}", ts, d * 8 / 1e6)
                elif k == "tc_root_sent_bytes":
                    put("egress_mbps:FIFO", ts, d * 8 / 1e6)
                elif k == "nfq_in_pkts":
                    put("clf_pps:queued", ts, d)
                elif k == "clf_processed_pkts":
                    put("clf_pps:processed", ts, d)
        prev_t, prev = ts, cur
    return out


def last_value(series: dict, name: str):
    s = series.get(name)
    return s["v"][-1] if s and s["v"] else None


def window_data(t0: float, t1: float) -> dict:
    mon = read_csv(RESULTS / "monitor.csv")
    fl = read_csv(RESULTS / "monitor_flows.csv")
    vn = read_csv(RESULTS / "vnf_live.csv")
    return {
        "class": _series_table(mon, "class", CLASSES, t0, t1),
        "flow": _series_table(fl, "flow", FLOWS, t0, t1),
        "vnf": vnf_series(vn, t0, t1),
    }


def counter_delta(rows: list[dict], metric: str, t0: float, t1: float):
    pts = [r["value"] for r in rows if r.get("metric") == metric and t0 <= r["ts"] <= t1 and r.get("value") is not None]
    return (pts[-1] - pts[0]) if len(pts) >= 2 else None


# ----------------------------------------------------------------------------- runs
def list_runs() -> list[dict]:
    runs = []
    for p in RESULTS.glob("*_meta.json"):
        m = jload(p)
        if m and "started_at" in m:
            runs.append({"id": f"r:{m.get('tag', p.name[:-10])}", "kind": "run", "tag": m.get("tag"), "mode": m.get("mode"),
                         "rogue": m.get("rogue"), "started_at": m["started_at"], "duration": m.get("duration"),
                         "label": f"{m.get('tag')} · {time.strftime('%H:%M:%S', time.localtime(m['started_at']))}"})
    for c in sorted(RESULTS.glob("campaign-*"), reverse=True):
        for mp in c.glob("*/run*/meta.json"):
            m = jload(mp)
            if m and "started_at" in m:
                sc, rk = mp.parent.parent.name, mp.parent.name
                runs.append({"id": f"c:{c.name}/{sc}/{rk}", "kind": "campaign", "tag": sc, "mode": m.get("mode"),
                             "rogue": m.get("rogue"), "started_at": m["started_at"], "duration": m.get("duration"),
                             "label": f"{c.name} · {sc} · {rk}"})
    runs.sort(key=lambda r: r["started_at"], reverse=True)
    return runs


def resolve_run(rid: str) -> tuple[Path, str, Path | None] | None:
    """-> (dir with client files, prefix, dir of per-run time series or None for results/)"""
    if rid.startswith("r:") and SAFE.match(rid[2:]):
        return RESULTS, rid[2:] + "_", None
    if rid.startswith("c:"):
        parts = rid[2:].split("/")
        if len(parts) == 3 and all(SAFE.match(x) for x in parts):
            d = RESULTS / parts[0] / parts[1] / parts[2]
            if d.is_dir():
                return d, "", d
    return None


def series_for_run(meta: dict, own_dir: Path | None) -> dict:
    t0, t1 = meta["started_at"] - MARGIN_BEFORE, meta["ended_at"] + MARGIN_AFTER
    if own_dir is None:
        data = window_data(t0, t1)
        vrows = read_csv(RESULTS / "vnf_live.csv")
    else:                                  # campaign run: its own sliced copies
        mon, fl, vn = (read_csv(own_dir / n) for n in ("monitor.csv", "monitor_flows.csv", "vnf_live.csv"))
        data = {"class": _series_table(mon, "class", CLASSES, t0, t1), "flow": _series_table(fl, "flow", FLOWS, t0, t1),
                "vnf": vnf_series(vn, t0, t1)}
        vrows = vn
    s, e = meta["started_at"], meta["ended_at"]
    data["totals"] = {k: counter_delta(vrows, m, s, e) for k, m in (
        ("fw_rogue", "fw_rogue_pkts"), ("fw_unauth", "fw_unauth_pkts"),
        ("police_EF", "police_drops:EF"), ("police_AF41", "police_drops:AF41"),
        ("queue_EF", "tc_drops:EF"), ("queue_AF41", "tc_drops:AF41"), ("queue_BE", "tc_drops:BE"),
        ("queue_FIFO", "tc_root_drops"))}
    data["t0"], data["t_run"] = t0, [round(s - t0, 2), round(e - t0, 2)]
    return data


def api_run(rid: str) -> dict:
    now = time.time()
    st = experiment_state()
    if rid == "auto":
        if st["active"] and st["started_at"]:
            meta = {"tag": st["tag"] or st["mode"], "mode": st["mode"], "rogue": st["rogue"], "started_at": st["started_at"],
                    "ended_at": now, "duration": st["duration"]}
            data = series_for_run(meta, None)
            return {"id": "auto", "live": True, "label": f"A correr: {meta['tag']}", "meta": meta, "metrics": {}, **data}
        runs = list_runs()
        single = [r for r in runs if r["kind"] == "run"]
        if single:
            rid = single[0]["id"]
        else:
            mon = read_csv(RESULTS / "monitor.csv")
            end = max((r["ts"] for r in mon), default=now)
            meta = {"tag": None, "mode": None, "rogue": None, "started_at": end - LIVE_WINDOW + MARGIN_BEFORE,
                    "ended_at": end - MARGIN_AFTER, "duration": LIVE_WINDOW}
            data = series_for_run(meta, None)
            return {"id": "auto", "live": False, "label": "Monitor (últimos 2 min)", "meta": meta, "metrics": {}, **data}
    res = resolve_run(rid)
    if not res:
        raise KeyError(rid)
    d, prefix, own = res
    meta = jload(d / f"{prefix}meta.json")
    if not meta:
        raise KeyError(rid)
    metrics = aggregate.load_run(d, prefix) or {}
    data = series_for_run(meta, own)
    label = next((r["label"] for r in list_runs() if r["id"] == rid), rid)
    return {"id": rid, "live": False, "label": label, "meta": meta, "metrics": metrics, **data}


# ----------------------------------------------------------------------------- campaigns
def api_campaigns() -> list[dict]:
    out = []
    for c in sorted(RESULTS.glob("campaign-*"), reverse=True):
        man = jload(c / "campaign.json") or {}
        out.append({"name": c.name, "reps": man.get("reps"), "duration": man.get("duration"),
                    "runs": len(man.get("runs", [])), "ok": sum(1 for r in man.get("runs", []) if r.get("ok"))})
    return out


def api_campaign(name: str) -> dict:
    if not SAFE.match(name) or not (RESULTS / name).is_dir():
        raise KeyError(name)
    c = RESULTS / name
    runs: dict[str, list[dict]] = {}
    for sd in sorted(p for p in c.iterdir() if p.is_dir()):
        rs = [r for rd in sorted(sd.glob("run*"), key=lambda p: int(re.sub(r"\D", "", p.name) or 0))
              if (r := aggregate.load_run(rd))]
        if rs:
            runs[sd.name] = rs
    scen = {}
    for sc, rs in runs.items():
        scen[sc] = {}
        for k in aggregate.METRICS:
            vals = [r[k] for r in rs if k in r]
            if vals:
                s = aggregate.describe(vals)
                scen[sc][k] = {**{x: (None if s[x] != s[x] else s[x]) for x in ("n", "mean", "sd", "min", "max", "ci95")},
                               "values": vals}
    return {"name": name, "scenarios": scen, "label": aggregate.LABEL, "order": aggregate.ORDER,
            "metrics": {k: {"title": v[0], "unit": v[1], "dec": v[2]} for k, v in aggregate.METRICS.items()},
            "key": aggregate.KEY_TABLE, "manifest": jload(c / "campaign.json")}


# ----------------------------------------------------------------------------- /metrics
def prometheus_text() -> str:
    L: list[str] = []

    def g(name: str, help_: str, kind: str, samples: list[tuple[dict, float]]) -> None:
        if not samples:
            return
        L.append(f"# HELP {name} {help_}")
        L.append(f"# TYPE {name} {kind}")
        for lab, v in samples:
            ls = ",".join(f'{k}="{x}"' for k, x in lab.items())
            L.append(f"{name}{{{ls}}} {v:g}" if ls else f"{name} {v:g}")

    st = experiment_state()
    g("qosi_experiment_active", "1 while scenario.py is running an experiment", "gauge",
      [({"mode": st["mode"] or "none"}, 1.0 if st["active"] else 0.0)])
    now = time.time()
    for fname, key, names, pre in (("monitor.csv", "class", CLASSES, "class"), ("monitor_flows.csv", "flow", FLOWS, "flow")):
        last: dict[str, dict] = {}
        for r in read_csv(RESULTS / fname)[-60:]:
            last[r[key]] = r
        for field, unit, scale in (("bps", "mbps", 1e-6), ("pps", "pps", 1), ("owd_avg_ms", "owd_ms", 1), ("jitter_ms", "jitter_ms", 1)):
            g(f"qosi_{pre}_{unit}", f"{field} of the last monitor interval", "gauge",
              [({pre: n}, last[n][field] * scale) for n in names if n in last and last[n].get(field) is not None])
    vn = read_csv(RESULTS / "vnf_live.csv")
    if vn:
        tmax = max(r["ts"] for r in vn[-200:])
        cur = {r["metric"]: r["value"] for r in vn[-200:] if r["ts"] == tmax and r.get("value") is not None}
        g("qosi_vnf_counter", "cumulative VNF counter (see metric label)", "counter", [({"metric": k}, v) for k, v in sorted(cur.items())])
        g("qosi_vnf_sample_age_seconds", "age of the newest VNF sample", "gauge", [({}, now - tmax)])
    return "\n".join(L) + "\n"


# ----------------------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "qosi-dashboard"

    def log_message(self, *a) -> None:  # quiet
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj, separators=(",", ":")).encode(), "application/json")

    def do_GET(self) -> None:
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path in ("/", "/index.html"):
                self._send(200, (HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
            elif u.path == "/api/status":
                self._json({"experiment": experiment_state(), "now": time.time()})
            elif u.path == "/api/runs":
                self._json(list_runs())
            elif u.path == "/api/run":
                self._json(api_run(q.get("id", "auto")))
            elif u.path == "/api/campaigns":
                self._json(api_campaigns())
            elif u.path == "/api/campaign":
                self._json(api_campaign(q.get("name", "")))
            elif u.path == "/metrics":
                self._send(200, prometheus_text().encode(), "text/plain; version=0.0.4")
            else:
                self._send(404, b"not found", "text/plain")
        except KeyError as err:
            self._json({"error": f"not found: {err}"}, 404)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as err:  # keep the server alive whatever a half-written file looks like
            self._json({"error": repr(err)}, 500)


def main() -> int:
    global RESULTS, STATE
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 to open it from another machine")
    ap.add_argument("--results", type=Path, default=RESULTS)
    a = ap.parse_args()
    RESULTS = a.results.resolve()
    STATE = RESULTS.parent / ".qos-runs" / "current-experiment.json"
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    print(f"Dashboard: http://{'localhost' if a.host in ('127.0.0.1', '0.0.0.0') else a.host}:{a.port}   (results: {RESULTS})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
