#!/usr/bin/env bash
# ctl.sh start|stop|status
# CLASSIFIER_IMPL=python (Scapy+NFQUEUE, por omissão) | iptables (DSCP target, baseline)
source "$(dirname "$0")/../../config/qos.env"
IMPL="${CLASSIFIER_IMPL:-python}"; PID="$RUN_DIR/classifier.pid"; IN=eth0

stop() {
  iptables -t mangle -F PREROUTING 2>/dev/null
  [ -f "$PID" ] && kill "$(cat "$PID")" 2>/dev/null; rm -f "$PID"; return 0
}
case "${1:-}" in
  start)
    stop
    if [ "$IMPL" = python ]; then
      setsid nohup "$PY" "$VNF_DIR/classifier/classifier_nfq.py" --rules "$VNF_DIR/classifier/rules.json" \
            --queue 0 --stats "$RESULTS_DIR/classifier_stats.json" </dev/null > "$RUN_DIR/classifier.log" 2>&1 &
      echo $! > "$PID"; sleep 1
      iptables -t mangle -A PREROUTING -i $IN -j NFQUEUE --queue-num 0 --queue-bypass
    else
      iptables -t mangle -A PREROUTING -i $IN -j DSCP --set-dscp 0
      iptables -t mangle -A PREROUTING -i $IN -p udp --dport 16384:16484 -j DSCP --set-dscp-class EF
      iptables -t mangle -A PREROUTING -i $IN -p udp --dport 5004:5010   -j DSCP --set-dscp-class AF41
      iptables -t mangle -A PREROUTING -i $IN -p tcp --dport 8080        -j DSCP --set-dscp-class AF41
    fi
    echo "[classifier] start ($IMPL)" ;;
  stop)   stop; echo "[classifier] stop" ;;
  status) iptables -t mangle -L PREROUTING -n -v; [ -f "$RESULTS_DIR/classifier_stats.json" ] && cat "$RESULTS_DIR/classifier_stats.json" ;;
  *) echo "uso: $0 start|stop|status"; exit 1 ;;
esac
