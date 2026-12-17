#!/usr/bin/env python3
"""Run repeated scenario experiments and archive every run in its own folder.

Runs INSIDE the CORE container (same place as scenario.py). It only orchestrates: each run is a
normal `scenario.py --<mode> [--no-rogue] <duration>` call; its outputs are then moved out of
results/ into

    results/campaign-<timestamp>/<scenario>/run<k>/{voip.json,voip.csv,video.json,bulk.json,
        rogue.json,vnf_counters.txt,classifier_stats.json,meta.json,monitor.csv,monitor_flows.csv,
        vnf_live.csv,logs/}

Scenarios are interleaved (rep 1 of every scenario, then rep 2, ...) so slow drift of the host
(CPU frequency, other processes) is spread over all scenarios instead of biasing one of them.

Usage:
    ./tools/campaign.py                       # 4 scenarios x 5 repetitions x 30 s
    ./tools/campaign.py -n 3 -d 20 --scenarios baseline_norogue,qos_norogue
    ./tools/campaign.py --dry-run             # print the plan only
Then:  python3 tools/aggregate.py results/campaign-<timestamp>
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from fsutil import fix_permissions

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"
SCENARIO = ROOT / "tools" / "scenario.py"
CORE_PYTHON = "/opt/core/venv/bin/python"

ALL_SCENARIOS = ["baseline", "qos", "baseline_norogue", "qos_norogue"]
# client result files written by scenario.py as results/<tag>_<name>
FILES = ("voip.json", "voip.csv", "video.json", "bulk.json", "rogue.json", "vnf_counters.txt", "meta.json")
TIME_SERIES = ("monitor.csv", "monitor_flows.csv", "vnf_live.csv")     # sliced to the run's time window
REQUIRED = ["voip.json", "video.json", "bulk.json", "vnf_counters.txt", "meta.json"]


def scenario_args(name: str, duration: int) -> list[str]:
    mode = name.split("_")[0]
    args = [f"--{mode}"]
    if name.endswith("_norogue"):
        args.append("--no-rogue")
    return args + [str(duration)]


def scenario_cmd(script: Path, extra: list[str]) -> list[str]:
    py = CORE_PYTHON if Path(CORE_PYTHON).exists() else sys.executable
    return [py, str(script), *extra]


def clean_results(tag: str) -> None:
    """Remove leftovers of a previous run so a stale file can never be mistaken for a new one."""
    for name in FILES:
        (RESULTS / f"{tag}_{name}").unlink(missing_ok=True)
    (RESULTS / "classifier_stats.json").unlink(missing_ok=True)


def slice_csv(name: str, dst: Path, t0: float, t1: float, margin: float = 1.0) -> int:
    """Copy the rows of results/<name> (first column = ts) with t0-margin <= ts <= t1+margin to dst."""
    src = RESULTS / name
    if not src.exists():
        return 0
    n = 0
    try:
        with src.open(newline="") as fi, dst.open("w", newline="") as fo:
            rd = csv.reader(fi)
            wr = csv.writer(fo)
            header = next(rd, None)
            if header:
                wr.writerow(header)
            for row in rd:
                try:
                    ts = float(row[0])
                except (ValueError, IndexError):
                    continue                      # partial line being written by the monitor
                if t0 - margin <= ts <= t1 + margin:
                    wr.writerow(row)
                    n += 1
    except OSError:
        pass
    return n


def archive_run(tag: str, run_dir: Path, started: float) -> tuple[bool, str]:
    run_dir.mkdir(parents=True, exist_ok=True)
    missing = []
    for name in FILES:
        src = RESULTS / f"{tag}_{name}"
        if src.exists() and src.stat().st_mtime >= started - 1:
            shutil.move(str(src), run_dir / name)
        elif name in REQUIRED:
            missing.append(name)
    stats = RESULTS / "classifier_stats.json"
    if stats.exists() and stats.stat().st_mtime >= started - 1:
        shutil.copy(stats, run_dir / "classifier_stats.json")
    if missing:
        return False, "missing " + ", ".join(missing)
    meta = json.loads((run_dir / "meta.json").read_text())
    rows = {n: slice_csv(n, run_dir / n, meta["started_at"], meta["ended_at"]) for n in TIME_SERIES}
    logs = Path(meta.get("logs_dir", ""))
    if logs.is_dir():
        (run_dir / "logs").mkdir(exist_ok=True)
        for f in logs.glob("client_*.log"):
            shutil.copy(f, run_dir / "logs" / f.name)
    return True, "rows " + ", ".join(f"{n.removesuffix('.csv')}={k}" for n, k in rows.items())


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-n", "--reps", type=int, default=5, help="repetitions per scenario (default 5)")
    ap.add_argument("-d", "--duration", type=int, default=30, help="seconds per run (default 30)")
    ap.add_argument("--scenarios", default=",".join(ALL_SCENARIOS),
                    help=f"comma list from {ALL_SCENARIOS} (default: all)")
    ap.add_argument("--cooldown", type=float, default=8.0, help="seconds between runs (default 8)")
    ap.add_argument("--out", type=Path, default=None, help="output folder (default results/campaign-<ts>)")
    ap.add_argument("--no-restart", action="store_true",
                    help="do not restart servers+monitor at the start (default: --stop/--start for a clean monitor)")
    ap.add_argument("--fail-fast", action="store_true", help="abort on the first failed run")
    ap.add_argument("--scenario-script", type=Path, default=SCENARIO, help=argparse.SUPPRESS)  # for tests
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    names = [s.strip() for s in a.scenarios.split(",") if s.strip()]
    bad = [s for s in names if s not in ALL_SCENARIOS]
    if bad:
        ap.error(f"unknown scenario(s): {bad}; valid: {ALL_SCENARIOS}")

    os.umask(0o022)   # new files readable by the host user
    out = a.out or RESULTS / time.strftime("campaign-%Y%m%d-%H%M%S")
    total = a.reps * len(names)
    est = total * (a.duration + 12 + a.cooldown) / 60
    print(f"[campaign] {len(names)} scenarios x {a.reps} reps x {a.duration}s = {total} runs (~{est:.0f} min) -> {out}")
    if a.dry_run:
        for k in range(1, a.reps + 1):
            for s in names:
                print("  ", f"run{k}", s, " ".join(scenario_args(s, a.duration)))
        return 0

    out.mkdir(parents=True, exist_ok=True)
    manifest = {"started": time.time(), "duration": a.duration, "reps": a.reps, "scenarios": names, "runs": []}

    def save() -> None:
        (out / "campaign.json").write_text(json.dumps(manifest, indent=2))
        fix_permissions(out, ROOT)

    if not a.no_restart:
        subprocess.run(scenario_cmd(a.scenario_script, ["--stop"]), cwd=ROOT)
        subprocess.run(scenario_cmd(a.scenario_script, ["--start"]), cwd=ROOT, check=True)
        time.sleep(3)

    failed = 0
    for k in range(1, a.reps + 1):
        for s in names:
            tag = s
            print(f"\n[campaign] === run{k}/{a.reps}  {s} ===", flush=True)
            clean_results(tag)
            t_start = time.time()
            rc = subprocess.run(scenario_cmd(a.scenario_script, scenario_args(s, a.duration)), cwd=ROOT).returncode
            ok, note = (False, f"scenario.py exit code {rc}")
            if rc == 0:
                ok, note = archive_run(tag, out / s / f"run{k}", t_start)
            failed += not ok
            manifest["runs"].append({"scenario": s, "run": k, "ok": ok, "note": note,
                                     "dir": f"{s}/run{k}", "t_start": t_start, "t_end": time.time()})
            save()
            print(f"[campaign] run{k} {s}: {'OK' if ok else 'FAILED'} ({note})", flush=True)
            if not ok and a.fail_fast:
                return 1
            time.sleep(a.cooldown)

    manifest["finished"] = time.time()
    save()
    print(f"\n[campaign] finished: {total - failed}/{total} runs OK. Next:\n  python3 tools/aggregate.py {out}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
