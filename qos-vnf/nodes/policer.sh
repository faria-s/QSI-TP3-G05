#!/usr/bin/env bash
# Terminal policer. Usage: policer.sh [diffserv|baseline|off|status]
source "$(dirname "$0")/common.sh"; expect_node policer
route_add 10.0.9.0/24 via 10.0.4.2
route_add 10.0.1.0/24 via 10.0.3.1
case "${1:-diffserv}" in
  diffserv) bash "$VNF_DIR/policer/ctl.sh" diffserv ;;
  baseline) bash "$VNF_DIR/policer/ctl.sh" baseline ;;
  off)      bash "$VNF_DIR/policer/ctl.sh" stop ;;
  status)   bash "$VNF_DIR/policer/ctl.sh" status ;;
  *) echo "uso: $0 [diffserv|baseline|off|status]"; exit 1 ;;
esac
