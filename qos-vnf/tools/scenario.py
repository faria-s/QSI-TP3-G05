#!/opt/core/venv/bin/python
"""QoS scenario orchestrator for CORE. Run it inside the container (docker/core.bash --shell).

  ./tools/scenario.py --start                  start s_voip / s_video / s_bulk and the monitor
  ./tools/scenario.py --baseline [dur]         FIFO/TBF bottleneck, fw and classifier off
  ./tools/scenario.py --qos [dur]              fw -> classifier -> policer (DiffServ + HTB)
  ./tools/scenario.py --qos --no-rogue 30      same without the rogue flood (results/qos_norogue_*)
  ./tools/scenario.py --stop                   stop everything

Each experiment runs the clients (bulk, video, voip and, unless --no-rogue, rogue) in parallel for
<dur> seconds (default 30), then saves per-VNF counters and results/<tag>_meta.json.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from vnfparse import live_sample

_CORE_PYTHON = "/opt/core/venv/bin/python"
_ROOT = Path(__file__).resolve().parents[1]
_NODES_DIR = _ROOT / "nodes"
_RUNS = _ROOT / ".qos-runs"
_STATS = _ROOT / "results" / "classifier_stats.json"
_LIVE_CSV = _ROOT / "results" / "vnf_live.csv"

DEFAULT_DURATION = 30       # seconds, same for every client
ROGUE_PPS = 3000

_SERVERS = [
    ("s_voip", "s_voip", ["bash", str(_NODES_DIR / "s_voip.sh")]),
    ("s_video", "s_video", ["bash", str(_NODES_DIR / "s_video.sh")]),
    ("s_bulk", "s_bulk", ["bash", str(_NODES_DIR / "s_bulk.sh")]),
    ("monitor", "monitor", ["bash", str(_NODES_DIR / "monitor.sh")]),
]

# Runs one command in a CORE node through gRPC (used for background starts and for the clients).
_NODE_CMD_PY = (
    "import sys; from core.api.grpc.client import CoreGrpcClient; "
    "c = CoreGrpcClient(); c.connect(); "
    "st, out = c.node_command(int(sys.argv[1]), int(sys.argv[2]), sys.argv[3], shell=True); "
    "c.close(); sys.stdout.write(out); sys.exit(st)"
)


def _node_cmd_argv(session: int, node_id: int, cmd: str) -> list[str]:
    return [_CORE_PYTHON, "-c", _NODE_CMD_PY, str(session), str(node_id), cmd]


def _script_cmd(script: str, *args: object) -> str:
    """Shell command that runs nodes/<script> from the project root."""
    tail = "".join(f" {a}" for a in args)
    return f"cd {shlex.quote(str(_ROOT))} && bash {shlex.quote(str(_NODES_DIR / script))}{tail}"


def _connect_core() -> Any:
    from core.api.grpc.client import CoreGrpcClient
    from grpc import FutureTimeoutError, channel_ready_future

    core = CoreGrpcClient()
    try:
        core.connect()
        channel_ready_future(core.channel).result(timeout=5)
    except FutureTimeoutError as err:
        core.close()
        raise RuntimeError("CORE daemon is not reachable inside the container") from err
    except Exception as err:
        core.close()
        raise RuntimeError(f"Failed to connect to CORE via gRPC: {err}") from err
    return core


@contextmanager
def _core_conn() -> Iterator[Any]:
    core = _connect_core()
    try:
        yield core
    finally:
        core.close()


def _resolve_session_and_nodes(core: Any, session_id: int | None) -> tuple[int, dict[str, int]]:
    sessions = core.get_sessions()
    if not sessions:
        raise RuntimeError("No active session found in CORE.")

    if session_id is None:
        session_id = sessions[-1].id
    elif all(s.id != session_id for s in sessions):
        raise RuntimeError(f"CORE session {session_id} not found.")

    session = core.get_session(session_id)
    nodes_map = getattr(session, "nodes", None)
    if not nodes_map and hasattr(session, "session"):
        nodes_map = getattr(session.session, "nodes", None)

    name_to_id: dict[str, int] = {}
    if isinstance(nodes_map, dict):
        for nid, node in nodes_map.items():
            name = getattr(node, "name", None)
            actual_id = getattr(node, "id", nid)
            if name and actual_id is not None:
                name_to_id[str(name)] = int(actual_id)
    elif nodes_map is not None:
        for node in nodes_map:
            name = getattr(node, "name", None)
            actual_id = getattr(node, "id", None)
            if name and actual_id is not None:
                name_to_id[str(name)] = int(actual_id)

    if not name_to_id:
        raise RuntimeError(f"No named nodes found in CORE session {session_id}.")

    return session_id, name_to_id


def _run_in_node(core: Any, session: int, node_id: int, cmd: str) -> str:
    status, output = core.node_command(session, node_id, cmd, shell=True)
    if status != 0:
        raise RuntimeError(f"n{node_id} failed (exit code {status}): {output.strip()}")
    return output


def _is_pid_running(core: Any, session: int, node_id: int, pid: int) -> bool:
    status, _ = core.node_command(session, node_id, f"kill -0 {pid}", shell=True)
    return status == 0


def _start_bg(core: Any, session: int, node_id: int, label: str, log_path: Path, cmd_args: list[str]) -> int:
    launch_py = (
        "import subprocess; "
        f"log = open({str(log_path)!r}, 'ab'); "
        f"p = subprocess.Popen({cmd_args!r}, cwd={str(_ROOT)!r}, "
        "stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, "
        "start_new_session=True, close_fds=True); "
        "print(p.pid)"
    )
    inner_cmd = f"/usr/bin/python3 -c {shlex.quote(launch_py)}"

    proc = subprocess.Popen(
        _node_cmd_argv(session, node_id, inner_cmd),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    try:
        out, err = proc.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise RuntimeError(f"{label} timed out while starting in background.")

    if proc.returncode != 0:
        log_txt = log_path.read_text(errors="replace") if log_path.exists() else "(no log)"
        raise RuntimeError(
            f"{label} failed to start (exit code {proc.returncode}).\n"
            f"stderr: {err.strip()}\nlog:\n{log_txt}"
        )

    lines = [ln.strip() for ln in out.splitlines() if ln.strip().isdigit()]
    if not lines:
        raise RuntimeError(f"{label} did not return a valid PID. Output: {out!r}")

    pid = int(lines[-1])
    time.sleep(0.5)
    if not _is_pid_running(core, session, node_id, pid):
        log_txt = log_path.read_text(errors="replace") if log_path.exists() else "(no log)"
        raise RuntimeError(f"{label} (PID {pid}) exited shortly after starting.\n{log_txt}")

    return pid


def _stop_pid(core: Any, session: int, node_id: int, label: str, node_name: str, pid: int) -> None:
    if _is_pid_running(core, session, node_id, pid):
        core.node_command(session, node_id, f"kill -TERM {pid}", shell=True)
        deadline = time.monotonic() + 5.0
        while _is_pid_running(core, session, node_id, pid) and time.monotonic() < deadline:
            time.sleep(0.1)
        if _is_pid_running(core, session, node_id, pid):
            core.node_command(session, node_id, f"kill -KILL {pid}", shell=True)
        print(f"[stop] {label} ({node_name}, PID {pid}) stopped.")
    else:
        print(f"[stop] {label} ({node_name}, PID {pid}) was already stopped.")


def _stop_classif(core: Any, session: int, nodes: dict[str, int], session_dir: Path) -> None:
    classif_id = nodes.get("classif")
    if classif_id is None:
        return
    classif_file = session_dir / "active_classif.json"
    if classif_file.exists():
        info = json.loads(classif_file.read_text())
        _stop_pid(core, session, classif_id, "classif", "classif", int(info["pid"]))
        classif_file.unlink(missing_ok=True)
    core.node_command(
        session,
        classif_id,
        "pkill -f classifier_nfq.py || true; "
        # wait for the final stats dump of the old process, otherwise it could recreate a stale file
        "for i in $(seq 50); do pgrep -f '[c]lassifier_nfq.py' >/dev/null || break; sleep 0.1; done; "
        "iptables -t mangle -F PREROUTING || true",
        shell=True,
    )


def _stop_servers(core: Any, session: int, nodes: dict[str, int], session_dir: Path) -> None:
    _stop_classif(core, session, nodes, session_dir)
    state_file = session_dir / "active_servers.json"
    if not state_file.exists():
        print(f"[stop] No active servers registered for session {session}.")
        return

    state = json.loads(state_file.read_text())
    entries = state.get("servers", [])

    for entry in entries:
        role = entry["role"]
        node_name = entry["node"]
        pid = int(entry["pid"])
        node_id = nodes.get(node_name)
        if node_id is None:
            print(f"[stop] Node '{node_name}' ({role}) no longer exists in the session.")
            continue
        _stop_pid(core, session, node_id, role, node_name, pid)

    state_file.unlink(missing_ok=True)


def _start_servers(core: Any, session: int, nodes: dict[str, int], session_dir: Path) -> Path:
    _stop_servers(core, session, nodes, session_dir)
    run_dir = Path(tempfile.mkdtemp(prefix="servers-", dir=session_dir))
    logs = run_dir / "logs"
    logs.mkdir()

    entries: list[dict[str, Any]] = []
    print(f"[session {session}] Starting servers and monitor...")
    for role, node_name, cmd in _SERVERS:
        if node_name not in nodes:
            raise RuntimeError(f"Node '{node_name}' not found in CORE session {session}.")
        node_id = nodes[node_name]
        if role in ("s_voip", "s_video"):
            core.node_command(session, node_id, "pkill -f rtp_probe.py || true", shell=True)
        elif role == "s_bulk":
            core.node_command(session, node_id, "pkill -f iperf3 || true", shell=True)

        log_path = logs / f"{role}.log"
        pid = _start_bg(core, session, node_id, role, log_path, cmd)
        entries.append({"role": role, "node": node_name, "pid": pid, "log": str(log_path)})
        print(f"  - {role} ({node_name}) running with PID {pid}")

    (session_dir / "active_servers.json").write_text(
        json.dumps({"session": session, "run_dir": str(run_dir), "servers": entries}, indent=2)
    )
    return run_dir


def _ensure_servers(core: Any, session: int, nodes: dict[str, int], session_dir: Path) -> Path:
    state_file = session_dir / "active_servers.json"
    if state_file.exists():
        state = json.loads(state_file.read_text())
        servers = state.get("servers", [])
        if servers and all(
            nodes.get(s["node"]) is not None and _is_pid_running(core, session, nodes[s["node"]], int(s["pid"]))
            for s in servers
        ):
            return Path(state["run_dir"])
    return _start_servers(core, session, nodes, session_dir)


def _write_state(payload: dict[str, Any]) -> None:
    state_path = _RUNS / "current-experiment.json"
    temp_path = state_path.with_suffix(".tmp")
    temp_path.write_text(json.dumps(payload))
    temp_path.replace(state_path)


def _clear_experiment_state() -> None:
    """No experiment running (read by dashboard/server.py)."""
    _write_state({"active": False, "mode": None, "run_id": None, "started_at": None})


def _set_experiment_state(mode: str, started_at: float, run_id: str, active: bool, **extra: Any) -> None:
    _write_state({"active": active, "mode": mode, "run_id": run_id, "started_at": started_at, **extra})


_TC_CMD = "tc -s qdisc show dev eth1; tc -s class show dev eth1; tc -s filter show dev eth0 parent ffff: 2>&1"
_CLF_CMD = ("iptables -t mangle -L PREROUTING -n -v -x 2>&1; "
            f"if [ -f {shlex.quote(str(_STATS))} ]; then cat {shlex.quote(str(_STATS))}; "
            "else echo '(no classifier stats: classifier off)'; fi")


class _LiveSampler:
    """Reads the VNF counters (fw nft, policer tc, classifier) once per second while an experiment runs and
    appends them to results/vnf_live.csv (ts,metric,value; cumulative values). Shown by dashboard/server.py."""

    def __init__(self, core: Any, session: int, nodes: dict[str, int], interval: float = 1.0) -> None:
        self.core, self.session, self.nodes, self.interval = core, session, nodes, interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _run(self, node: str, cmd: str) -> str:
        if node not in self.nodes:
            return ""
        status, text = self.core.node_command(self.session, self.nodes[node], cmd, shell=True)
        return text if status == 0 else ""

    def _loop(self) -> None:
        failures = 0
        with _LIVE_CSV.open("a", newline="") as f:
            if f.tell() == 0:
                f.write("ts,metric,value\n")
            while not self._stop.is_set():
                t0 = time.time()
                try:
                    sample = live_sample(self._run("fw", "nft list counters 2>&1"),
                                         self._run("policer", _TC_CMD), self._run("classif", _CLF_CMD))
                    failures = 0
                except Exception as err:   # a sample may fail while a VNF restarts; never break the experiment
                    failures += 1
                    if failures >= 5:
                        print(f"[live] sampler stopped: {err}", file=sys.stderr)
                        return
                    sample = {}
                ts = round((t0 + time.time()) / 2, 3)
                f.write("".join(f"{ts},{k},{int(v) if v == int(v) else v}\n" for k, v in sample.items()))
                f.flush()
                self._stop.wait(max(0.0, self.interval - (time.time() - t0)))

    def __enter__(self) -> "_LiveSampler":
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=5)


def _dump_vnf_counters(core: Any, session: int, nodes: dict[str, int], tag: str) -> None:
    """Save per-VNF counters (evidence that each VNF really acted) to results/<tag>_vnf_counters.txt."""
    cmds = [
        ("fw", "nft list counters 2>&1; echo; nft list ruleset 2>&1 | head -n 40"),
        ("policer", _TC_CMD),
        ("classif", _CLF_CMD),
    ]
    out = []
    for node, cmd in cmds:
        if node not in nodes:
            continue
        status, text = core.node_command(session, nodes[node], cmd, shell=True)
        out.append(f"##### {node} (exit {status})\n{text}\n")
    path = _ROOT / "results" / f"{tag}_vnf_counters.txt"
    path.write_text("\n".join(out))
    print(f"[counters] {path}")


def _apply_mode(core: Any, session: int, nodes: dict[str, int], session_dir: Path, logs: Path, mode: str) -> None:
    """Put the VNF chain in baseline or QoS configuration (each node script also sets its routes)."""
    def node_script(node: str, script: str, *args: str) -> None:
        _run_in_node(core, session, nodes[node], _script_cmd(script, *args))

    _stop_classif(core, session, nodes, session_dir)
    _STATS.unlink(missing_ok=True)  # never report counters of a previous run
    print(f"[mode] --{mode}")
    if mode == "baseline":
        node_script("policer", "policer.sh", "baseline")   # single FIFO (TBF) at the bottleneck
        node_script("fw", "fw.sh", "off")
        node_script("classif", "classif.sh", "off")
        return
    node_script("policer", "policer.sh", "diffserv")
    node_script("fw", "fw.sh", "on")
    classif_pid = _start_bg(core, session, nodes["classif"], "classif", logs / "classif.log",
                            ["bash", str(_NODES_DIR / "classif.sh"), "python"])
    (session_dir / "active_classif.json").write_text(
        json.dumps({"pid": classif_pid, "log": str(logs / "classif.log")}, indent=2)
    )
    print(f"  - classif (n{nodes['classif']}) running with PID {classif_pid}")


def _run_clients(session: int, nodes: dict[str, int], logs: Path, duration: int, tag: str, rogue: bool) -> None:
    """Run the clients in parallel (one process per client, output in logs/client_<name>.log)."""
    specs = [
        ("bulk", "bulk-ftp", _script_cmd("bulk.sh", duration, tag)),
        ("video", "video", _script_cmd("video.sh", duration, tag)),
        ("voip", "voip", _script_cmd("voip.sh", duration, tag)),
    ]
    if rogue:
        specs.append(("rogue", "rogue", _script_cmd("rogue.sh", duration, ROGUE_PPS, tag)))
    procs = [
        subprocess.Popen(_node_cmd_argv(session, nodes[node], cmd),
                         stdout=(logs / f"client_{label}.log").open("w"), stderr=subprocess.STDOUT)
        for label, node, cmd in specs
    ]
    for p in procs:
        rc = p.wait()
        if rc != 0:
            raise RuntimeError(f"A client exited with code {rc}. Check {logs}")


def _run_action(args: argparse.Namespace) -> None:
    with _core_conn() as core:
        session, nodes = _resolve_session_and_nodes(core, args.session)
        session_dir = _RUNS / f"session-{session}"
        session_dir.mkdir(parents=True, exist_ok=True)

        with (session_dir / "lock").open("a") as lf:
            fcntl.flock(lf, fcntl.LOCK_EX)

            if args.action == "start":
                _clear_experiment_state()
                run_dir = _start_servers(core, session, nodes, session_dir)
                print(f"[start] Ready. Logs in: {run_dir / 'logs'}")
                return
            if args.action == "stop":
                _clear_experiment_state()
                _stop_servers(core, session, nodes, session_dir)
                return

            duration = args.duration or DEFAULT_DURATION
            rogue = "rogue" in nodes and not args.no_rogue
            # results/<tag>_*
            tag = f"{args.action}_norogue" if args.no_rogue else args.action
            logs = _ensure_servers(core, session, nodes, session_dir) / "logs"

            _apply_mode(core, session, nodes, session_dir, logs, args.action)
            time.sleep(1)
            print(f"[clients] Running bulk, video, voip{', rogue (%d pps)' % ROGUE_PPS if rogue else ''} for {duration}s...")

            started_at = time.time()
            run_id = f"s{session}-{int(started_at * 1000)}"
            info = {"tag": tag, "rogue": rogue, "duration": duration}
            _set_experiment_state(args.action, started_at, run_id, active=True, **info)
            try:
                with _LiveSampler(core, session, nodes):
                    _run_clients(session, nodes, logs, duration, tag, rogue)
                ended_at = time.time()
                print(f"[done] Experiment --{args.action} finished. Logs in: {logs}")
                time.sleep(1.5)  # let the classifier flush its 1 s stats dump
                _dump_vnf_counters(core, session, nodes, tag)
                (_ROOT / "results" / f"{tag}_meta.json").write_text(json.dumps({
                    "tag": tag, "mode": args.action, "rogue": rogue, "rogue_pps": ROGUE_PPS if rogue else 0,
                    "duration": duration, "session": session, "run_id": run_id,
                    "started_at": started_at, "ended_at": ended_at, "logs_dir": str(logs),
                }, indent=2))
            finally:
                _set_experiment_state(args.action, started_at, run_id, active=False, **info)


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--session", type=int, default=None, help="CORE session ID (default: latest active session)")
    group = ap.add_mutually_exclusive_group(required=True)
    for flag, help_ in (("start", "Start servers and monitor in background"),
                        ("stop", "Stop servers, classifier and monitor"),
                        ("baseline", "Run an experiment without QoS (FIFO bottleneck)"),
                        ("qos", "Run an experiment with QoS (fw + classifier + DiffServ/HTB)")):
        group.add_argument(f"--{flag}", action="store_const", const=flag, dest="action", help=help_)
    ap.add_argument("--no-rogue", action="store_true", help="Do not run the rogue flood (results saved as <mode>_norogue_*)")
    ap.add_argument("duration", nargs="?", type=int, default=None,
                    help=f"Duration in seconds for every client (default: {DEFAULT_DURATION})")
    return ap.parse_args()


def main() -> int:
    args = parse_args()
    if args.duration is not None and args.duration <= 0:
        print("Duration must be positive.", file=sys.stderr)
        return 1
    try:
        _run_action(args)
    except Exception as err:
        print(f"Error: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
