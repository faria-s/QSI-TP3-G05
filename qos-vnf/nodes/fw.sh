#!/usr/bin/env bash
# Terminal fw. Usage: fw.sh [on|off|status|counters]
source "$(dirname "$0")/common.sh"; expect_node fw
route_add 10.0.9.0/24 via 10.0.3.2
route_add 10.0.1.0/24 via 10.0.2.1
case "${1:-on}" in
  on)       bash "$VNF_DIR/firewall/ctl.sh" start ;;
  off)      bash "$VNF_DIR/firewall/ctl.sh" stop ;;
  status)   bash "$VNF_DIR/firewall/ctl.sh" status ;;
  counters) bash "$VNF_DIR/firewall/ctl.sh" counters ;;
  *) echo "uso: $0 [on|off|status|counters]"; exit 1 ;;
esac
