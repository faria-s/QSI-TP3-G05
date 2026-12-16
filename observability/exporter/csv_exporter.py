#!/usr/bin/env python3
"""Expose current QoSI samples with the active experiment mode as Prometheus labels."""

import argparse
import csv
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

METRICS = {
    "bps": ("qos_bps", "Current throughput in bits per second."),
    "pps": ("qos_pps", "Current packet rate in packets per second."),
    "owd_avg_ms": ("qos_owd_ms", "Average one-way delay in milliseconds."),
    "jitter_ms": ("qos_jitter_ms", "RTP jitter in milliseconds."),
    "rtp_lost_total": ("qos_lost", "RTP packets lost during this experiment run."),
}
VALID_MODES = {"baseline", "qos"}


def read_experiment_state(state_path):
    try:
        with open(state_path, encoding="utf-8") as state_file:
            state = json.load(state_file)
        mode = state.get("mode")
        started_at = float(state["started_at"])
        run_id = state.get("run_id") or f"{mode}-{int(started_at)}"
        if mode in VALID_MODES:
            return mode, started_at, state.get("active") is True, run_id
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
        pass
    return None


def read_latest_rows(csv_path, state_path):
    rows = {}
    loss_offsets = {}
    try:
        with open(csv_path, newline="", encoding="utf-8") as csv_file:
            csv_present = 1
            experiment = read_experiment_state(state_path)
            if experiment is None:
                return rows, loss_offsets, csv_present, None
            _, started_at, _, _ = experiment
            for row in csv.DictReader(csv_file):
                traffic_class = row.get("class")
                if not traffic_class:
                    continue
                try:
                    timestamp = float(row["ts"])
                except (KeyError, TypeError, ValueError):
                    continue
                if timestamp < started_at:
                    try:
                        loss_offsets[traffic_class] = int(float(row.get("rtp_lost_total", 0)))
                    except (TypeError, ValueError):
                        pass
                else:
                    rows[traffic_class] = row
            return rows, loss_offsets, csv_present, experiment
    except (OSError, csv.Error, UnicodeError):
        return rows, loss_offsets, 0, None


def render_metrics(csv_path, state_path):
    rows, loss_offsets, csv_present, experiment = read_latest_rows(csv_path, state_path)
    mode = experiment[0] if experiment is not None else None
    active = experiment[2] if experiment is not None else False
    run_id = experiment[3] if experiment is not None else None
    lines = [
        "# HELP qos_monitor_csv_present Whether the monitor CSV is available.",
        "# TYPE qos_monitor_csv_present gauge",
        f"qos_monitor_csv_present {csv_present}",
        "# HELP qos_experiment_active Whether a baseline or QoS experiment is running.",
        "# TYPE qos_experiment_active gauge",
        f"qos_experiment_active {int(active)}",
    ]

    if rows and mode is not None:
        timestamps = []
        if active:
            for metric_name, (prom_name, help_text) in METRICS.items():
                lines.extend((f"# HELP {prom_name} {help_text}", f"# TYPE {prom_name} gauge"))
                for traffic_class, row in sorted(rows.items()):
                    value = row.get(metric_name, "")
                    if value == "":
                        continue
                    try:
                        numeric_value = float(value)
                    except ValueError:
                        continue
                    if metric_name == "rtp_lost_total":
                        numeric_value = max(0, int(numeric_value) - loss_offsets.get(traffic_class, 0))
                    class_label = json.dumps(traffic_class)
                    mode_label = json.dumps(mode)
                    run_label = json.dumps(run_id)
                    lines.append(f'{prom_name}{{cls={class_label},mode={mode_label},run_id={run_label}}} {numeric_value}')

        for row in rows.values():
            try:
                timestamps.append(float(row["ts"]))
            except (KeyError, TypeError, ValueError):
                continue
        if timestamps:
            lines.extend((
                "# HELP qos_monitor_last_sample_timestamp_seconds Timestamp of the latest monitor sample.",
                "# TYPE qos_monitor_last_sample_timestamp_seconds gauge",
                f'qos_monitor_last_sample_timestamp_seconds{{mode={json.dumps(mode)},run_id={json.dumps(run_id)}}} {max(timestamps)}',
            ))

    return "\n".join(lines) + "\n"


class MetricsHandler(BaseHTTPRequestHandler):
    csv_path = ""
    state_path = ""

    def do_GET(self):
        if self.path != "/metrics":
            self.send_error(404)
            return
        payload = render_metrics(self.csv_path, self.state_path).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, fmt, *args):
        return


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv", required=True)
    parser.add_argument("--state", required=True)
    parser.add_argument("--port", type=int, default=9100)
    args = parser.parse_args()

    MetricsHandler.csv_path = args.csv
    MetricsHandler.state_path = args.state
    server = ThreadingHTTPServer(("0.0.0.0", args.port), MetricsHandler)
    server.serve_forever()


if __name__ == "__main__":
    main()
