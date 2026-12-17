#!/usr/bin/env bash
# Classifier VNF.  ctl.sh python|iptables|stop|status
#   python    Scapy + NFQUEUE (the VNF). Runs in the foreground; Ctrl+C / SIGTERM removes the rule.
#   iptables  same marking done by the kernel (DSCP target): reference to measure the cost of the
#             userspace VNF. No trust-boundary RTP check; same classes and ports as rules.json.
source "$(dirname "$0")/../../config/qos.env"
IN=eth0

flush() { iptables -t mangle -F PREROUTING 2>/dev/null; }

case "${1:-}" in
  python)
    flush
    # --queue-bypass: without a listening daemon packets pass unmarked (never blocks the network)
    iptables -t mangle -A PREROUTING -i $IN -j NFQUEUE --queue-num 0 --queue-bypass
    trap 'flush; echo "[classifier] NFQUEUE rule removed"' EXIT
    "$PY" "$VNF_DIR/classifier/classifier_nfq.py" --rules "$VNF_DIR/classifier/rules.json" \
          --queue 0 --stats "$RESULTS_DIR/classifier_stats.json" --verbose ;;
  iptables)
    flush
    iptables -t mangle -A PREROUTING -i $IN -j DSCP --set-dscp 0
    iptables -t mangle -A PREROUTING -i $IN -p udp --dport 16384:16484 -j DSCP --set-dscp-class EF
    iptables -t mangle -A PREROUTING -i $IN -p udp --dport 5004:5010   -j DSCP --set-dscp-class AF41
    echo "[classifier] iptables (DSCP target)" ;;
  stop)   flush; echo "[classifier] stop" ;;
  status) iptables -t mangle -L PREROUTING -n -v -x
          [ -f "$RESULTS_DIR/classifier_stats.json" ] && cat "$RESULTS_DIR/classifier_stats.json" ;;
  *) echo "uso: $0 python|iptables|stop|status"; exit 1 ;;
esac
