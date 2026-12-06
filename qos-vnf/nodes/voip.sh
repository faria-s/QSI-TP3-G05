#!/usr/bin/env bash
# Terminal voip (10.0.1.11). Usage: voip.sh [duration=30] [tag=manual]
source "$(dirname "$0")/common.sh"; expect_node voip
dur="${1:-30}"; tag="${2:-manual}"
route_add default via 10.0.1.1; gw_check 10.0.1.1
exec "$PY" "$REPO_DIR/traffic/rtp_probe.py" client --dst "$IP_S_VOIP" --port "$RTP_PORT" --pps 50 --size 172 \
     --duration "$dur" --csv "$RESULTS_DIR/${tag}_voip.csv" --json "$RESULTS_DIR/${tag}_voip.json"
