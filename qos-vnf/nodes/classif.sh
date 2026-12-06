#!/usr/bin/env bash
# Terminal classif. Usage: classif.sh [python|iptables|off]
#   python   (omissão) Scapy+NFQUEUE ; Ctrl+C stops and removes rule
#   off      remove rules  (mode baseline)
source "$(dirname "$0")/common.sh"; expect_node classif
mode="${1:-python}"
route_add 10.0.9.0/24 via 10.0.2.2
case "$mode" in
  python)
    iptables -t mangle -F PREROUTING
    # --queue-bypass: sem daemon à escuta, os pacotes passam sem marcação (nunca bloqueia a rede)
    iptables -t mangle -A PREROUTING -i eth0 -j NFQUEUE --queue-num 0 --queue-bypass
    trap 'iptables -t mangle -F PREROUTING; echo; echo "[classif] regra NFQUEUE removida"' EXIT
    "$PY" "$VNF_DIR/classifier/classifier_nfq.py" --rules "$VNF_DIR/classifier/rules.json" \
          --queue 0 --stats "$RESULTS_DIR/classifier_stats.json" --verbose ;;
  iptables) CLASSIFIER_IMPL=iptables bash "$VNF_DIR/classifier/ctl.sh" start ;;
  off)      bash "$VNF_DIR/classifier/ctl.sh" stop ;;
  *) echo "uso: $0 [python|iptables|off]"; exit 1 ;;
esac
