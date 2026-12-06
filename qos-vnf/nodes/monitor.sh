#!/usr/bin/env bash
# Terminal monitor:  Ctrl+C to stop.
source "$(dirname "$0")/common.sh"; expect_node monitor
route_add 10.0.1.0/24 via 10.0.4.1
exec "$PY" "$VNF_DIR/monitor/monitor.py" --iface eth0 --dst-prefix 10.0.9. --rtp-range 16384 16484 \
     --csv "$RESULTS_DIR/monitor.csv" --prom-port 9100 --print
