#!/usr/bin/env bash
#'monitor'.   ctl.sh start|stop|status
source "$(dirname "$0")/../../config/qos.env"
PID="$RUN_DIR/monitor.pid"
stop() { [ -f "$PID" ] && kill "$(cat "$PID")" 2>/dev/null; rm -f "$PID"; return 0; }
case "${1:-}" in
  start) stop
    setsid nohup "$PY" "$VNF_DIR/monitor/monitor.py" --iface eth0 --dst-prefix 10.0.9. \
          --rtp-range 16384 16484 --csv "$RESULTS_DIR/monitor.csv" --prom-port 9100 \
          </dev/null > "$RUN_DIR/monitor.log" 2>&1 &
    echo $! > "$PID"; echo "[monitor] start" ;;
  stop)   stop; echo "[monitor] stop" ;;
  status) tail -n 8 "$RESULTS_DIR/monitor.csv" 2>/dev/null; tail -n 3 "$RUN_DIR/monitor.log" ;;
  *) echo "uso: $0 start|stop|status"; exit 1 ;;
esac
