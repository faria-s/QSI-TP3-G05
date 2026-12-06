#!/usr/bin/env bash
# Terminal s_voip (10.0.9.11) Ctrl+C to stop.
source "$(dirname "$0")/common.sh"; expect_node s_voip
route_add default via 10.0.9.1; gw_check 10.0.9.1
echo "A escutar UDP $RTP_PORT (eco)..."
exec "$PY" "$REPO_DIR/traffic/rtp_probe.py" server --port "$RTP_PORT"
