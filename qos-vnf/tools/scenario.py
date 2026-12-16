#!/opt/core/venv/bin/python
from __future__ import annotations

import argparse
import fcntl
import json
import shlex
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

_CORE_PYTHON = "/opt/core/venv/bin/python"
_ROOT = Path(__file__).resolve().parents[1]
_NODES_DIR = _ROOT / "nodes"
_RUNS = _ROOT / ".qos-runs"

_SERVERS = [
    ("s_voip", "s_voip", ["bash", str(_NODES_DIR / "s_voip.sh")]),
    ("s_video", "s_video", ["bash", str(_NODES_DIR / "s_video.sh")]),
    ("s_bulk", "s_bulk", ["bash", str(_NODES_DIR / "s_bulk.sh")]),
    ("monitor", "monitor", ["bash", str(_NODES_DIR / "monitor.sh")]),
]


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
        [
            _CORE_PYTHON,
            "-c",
            "import sys; from core.api.grpc.client import CoreGrpcClient; "
            "c = CoreGrpcClient(); c.connect(); "
            "st, out = c.node_command(int(sys.argv[1]), int(sys.argv[2]), sys.argv[3], shell=True); "
            "c.close(); sys.stdout.write(out); sys.exit(st)",
            str(session),
            str(node_id),
            inner_cmd,
        ],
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
        "pkill -f classifier_nfq.py || true; iptables -t mangle -F PREROUTING || true",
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


def _write_experiment_state(
    mode: str | None,
    started_at: float | None = None,
    active: bool | None = None,
    run_id: str | None = None,
) -> None:
    state_path = _RUNS / "current-experiment.json"
    valid_mode = mode in ("baseline", "qos")
    is_active = valid_mode if active is None else active and valid_mode
    if is_active and started_at is None:
        started_at = time.time()
    payload = {
        "active": is_active,
        "mode": mode if valid_mode else None,
        "run_id": run_id if valid_mode else None,
        "started_at": started_at if valid_mode else None,
    }
    temp_path = state_path.with_suffix(".tmp")
    temp_path.write_text(json.dumps(payload))
    temp_path.replace(state_path)


def _run_action(args: argparse.Namespace) -> None:
    with _core_conn() as core:
        session, nodes = _resolve_session_and_nodes(core, args.session)
        session_dir = _RUNS / f"session-{session}"
        session_dir.mkdir(parents=True, exist_ok=True)
        lock_file = session_dir / "lock"

        with lock_file.open("a") as lf:
            fcntl.flock(lf, fcntl.LOCK_EX)

            if args.action == "start":
                _write_experiment_state(None)
                run_dir = _start_servers(core, session, nodes, session_dir)
                print(f"[start] Ready. Logs in: {run_dir / 'logs'}")
                return

            if args.action == "stop":
                _write_experiment_state(None)
                _stop_servers(core, session, nodes, session_dir)
                return

            dur_bulk = args.duration if args.duration is not None else 30
            dur_video = args.duration if args.duration is not None else 20
            dur_voip = args.duration if args.duration is not None else 20
            dur_rogue = args.duration if args.duration is not None else 30
            pps_rogue = 3000

            run_dir = _ensure_servers(core, session, nodes, session_dir)
            logs = run_dir / "logs"

            if args.action == "baseline":
                print("[mode] --baseline")
                _stop_classif(core, session, nodes, session_dir)
                _run_in_node(
                    core,
                    session,
                    nodes["policer"],
                    f"cd {shlex.quote(str(_ROOT))} && bash {shlex.quote(str(_NODES_DIR / 'policer.sh'))}",
                )
                _run_in_node(
                    core,
                    session,
                    nodes["fw"],
                    f"cd {shlex.quote(str(_ROOT))} && bash {shlex.quote(str(_NODES_DIR / 'fw.sh'))} off",
                )
                _run_in_node(
                    core,
                    session,
                    nodes["classif"],
                    f"cd {shlex.quote(str(_ROOT))} && bash {shlex.quote(str(_NODES_DIR / 'classif.sh'))} off",
                )
            else:
                print("[mode] --qos")
                _stop_classif(core, session, nodes, session_dir)
                _run_in_node(
                    core,
                    session,
                    nodes["policer"],
                    f"cd {shlex.quote(str(_ROOT))} && bash {shlex.quote(str(_NODES_DIR / 'policer.sh'))}",
                )
                _run_in_node(
                    core,
                    session,
                    nodes["fw"],
                    f"cd {shlex.quote(str(_ROOT))} && bash {shlex.quote(str(_NODES_DIR / 'fw.sh'))} off",
                )
                _run_in_node(
                    core,
                    session,
                    nodes["policer"],
                    f"cd {shlex.quote(str(_ROOT))} && bash {shlex.quote(str(_NODES_DIR / 'policer.sh'))} diffserv",
                )
                _run_in_node(
                    core,
                    session,
                    nodes["fw"],
                    f"cd {shlex.quote(str(_ROOT))} && bash {shlex.quote(str(_NODES_DIR / 'fw.sh'))} on",
                )
                classif_pid = _start_bg(
                    core,
                    session,
                    nodes["classif"],
                    "classif",
                    logs / "classif.log",
                    ["bash", str(_NODES_DIR / "classif.sh"), "python"],
                )
                (session_dir / "active_classif.json").write_text(
                    json.dumps({"pid": classif_pid, "log": str(logs / "classif.log")}, indent=2)
                )
                print(f"  - classif (n{nodes['classif']}) running with PID {classif_pid}")

            time.sleep(1)
            print(
                f"[clients] Running bulk={dur_bulk}s, video={dur_video}s, "
                f"voip={dur_voip}s, rogue={dur_rogue}s ({pps_rogue} pps)..."
            )

            client_specs: list[tuple[str, str, str]] = [
                (
                    "bulk",
                    "bulk-ftp",
                    f"cd {shlex.quote(str(_ROOT))} && bash {shlex.quote(str(_NODES_DIR / 'bulk.sh'))} {dur_bulk} {args.action}",
                ),
                (
                    "video",
                    "video",
                    f"cd {shlex.quote(str(_ROOT))} && bash {shlex.quote(str(_NODES_DIR / 'video.sh'))} {dur_video} {args.action}",
                ),
                (
                    "voip",
                    "voip",
                    f"cd {shlex.quote(str(_ROOT))} && bash {shlex.quote(str(_NODES_DIR / 'voip.sh'))} {dur_voip} {args.action}",
                ),
            ]
            if "rogue" in nodes:
                client_specs.append(
                    (
                        "rogue",
                        "rogue",
                        f"cd {shlex.quote(str(_ROOT))} && bash {shlex.quote(str(_NODES_DIR / 'rogue.sh'))} {dur_rogue} {pps_rogue} {args.action}",
                    )
                )

            experiment_started_at = time.time()
            experiment_run_id = f"s{session}-{int(experiment_started_at * 1000)}"
            _write_experiment_state(
                args.action,
                experiment_started_at,
                active=True,
                run_id=experiment_run_id,
            )
            try:
                procs = [
                    subprocess.Popen(
                        [
                            _CORE_PYTHON,
                            "-c",
                            "import sys; from core.api.grpc.client import CoreGrpcClient; "
                            "c = CoreGrpcClient(); c.connect(); "
                            "st, out = c.node_command(int(sys.argv[1]), int(sys.argv[2]), sys.argv[3], shell=True); "
                            "c.close(); sys.stdout.write(out); sys.exit(st)",
                            str(session),
                            str(nodes[node_name]),
                            cmd_str,
                        ],
                        stdout=(logs / f"client_{label}.log").open("w"),
                        stderr=subprocess.STDOUT,
                    )
                    for label, node_name, cmd_str in client_specs
                ]

                for p in procs:
                    rc = p.wait()
                    if rc != 0:
                        raise RuntimeError(f"A client exited with code {rc}. Check {logs}")

                print(f"[done] Experiment --{args.action} finished. Logs in: {logs}")
            finally:
                _write_experiment_state(
                    args.action,
                    experiment_started_at,
                    active=False,
                    run_id=experiment_run_id,
                )


def parse_args() -> argparse.Namespace:
    epilog = """\
What each flag / option does:
  --start              Starts servers (s_voip, s_video, s_bulk) and monitor in
                       background, verifies PIDs, and saves session state.
  --stop               Stops active servers, classifier, and monitor in the
                       session (SIGTERM / SIGKILL if needed) and clears state.
  --baseline [dur]     Ensures servers are running, clears prior QoS state,
                       applies baseline config (policer.sh, fw.sh off, classif.sh off),
                       and runs clients (bulk.sh, video.sh, voip.sh, rogue.sh)
                       with <dur> baseline arguments.
  --qos [dur]          Ensures servers are running, clears prior state, applies
                       QoS config (policer.sh diffserv, fw.sh on, classif.sh python
                       in background), and runs clients (bulk.sh, video.sh, voip.sh,
                       rogue.sh) with <dur> qos arguments.
  --session ID         Selects the CORE session ID (default: latest active).
  duration             Optional duration in seconds for clients (default:
                       bulk=30s, video=20s, voip=20s).

Examples:
  ./tools/scenario.py --start
  ./tools/scenario.py --baseline 30
  ./tools/scenario.py --qos 20
  ./tools/scenario.py --session 1 --qos
  ./tools/scenario.py --stop
"""

    ap = argparse.ArgumentParser(
        description="QoS scenario orchestrator for CORE (run inside the container).",
        epilog=epilog,
        formatter_class=argparse.RawTextHelpFormatter,
    )
    ap.add_argument(
        "--session",
        type=int,
        default=None,
        help="CORE session ID (default: latest active session)",
    )

    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--start",
        action="store_const",
        const="start",
        dest="action",
        help="Start servers and monitor in background",
    )
    group.add_argument(
        "--stop",
        action="store_const",
        const="stop",
        dest="action",
        help="Stop running servers and monitor",
    )
    group.add_argument(
        "--baseline",
        action="store_const",
        const="baseline",
        dest="action",
        help="Run experiment in baseline mode (no QoS)",
    )
    group.add_argument(
        "--qos",
        action="store_const",
        const="qos",
        dest="action",
        help="Run experiment in QoS mode (DiffServ + FW + Classif)",
    )
    ap.add_argument(
        "duration",
        nargs="?",
        type=int,
        default=None,
        help="Duration in seconds (optional; default: 30/20/20)",
    )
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
