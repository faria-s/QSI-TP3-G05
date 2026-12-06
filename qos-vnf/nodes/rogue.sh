#!/usr/bin/env bash
# Terminal rogue (10.0.1.99) Usage: rogue.sh [duration_s=30] [pps=3000] [tag=manual]
source "$(dirname "$0")/common.sh"; expect_node rogue
dur="${1:-30}"; pps="${2:-3000}"; tag="${3:-manual}"
route_add default via 10.0.1.1; gw_check 10.0.1.1
exec "$PY" "$REPO_DIR/traffic/rtp_probe.py" client --dst "$IP_S_VOIP" --port "$RTP_PORT" --pps "$pps" --size 172 \
     --tos 184 --duration "$dur" --json "$RESULTS_DIR/${tag}_rogue.json"
