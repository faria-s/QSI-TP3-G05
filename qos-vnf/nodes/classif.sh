#!/usr/bin/env bash
# Terminal classif (2nd hop: eth0=10.0.2.2 <- fw, eth1=10.0.3.1 -> policer).
# Usage: classif.sh [python|iptables|off]
#   python    (default) Scapy+NFQUEUE, foreground; Ctrl+C stops it and removes the rule
#   iptables  DSCP marking in the kernel (reference implementation)
#   off       remove the rules (baseline)
source "$(dirname "$0")/common.sh"; expect_node classif
route_add 10.0.9.0/24 via 10.0.3.2        # forward: -> policer
route_add 10.0.1.0/24 via 10.0.2.1        # return:  -> fw
mode="${1:-python}"
case "$mode" in
  python|iptables) exec bash "$VNF_DIR/classifier/ctl.sh" "$mode" ;;
  off)             bash "$VNF_DIR/classifier/ctl.sh" stop ;;
  *) echo "uso: $0 [python|iptables|off]"; exit 1 ;;
esac
