#!/usr/bin/env bash
# 'fw'.   ctl.sh start|stop|status|counters
D="$(dirname "$0")"
case "${1:-}" in
  start)    nft -f "$D/rules.nft" && echo "[firewall] start" ;;
  stop)     nft flush ruleset; echo "[firewall] stop (aceita tudo)" ;;
  status)   nft list ruleset ;;
  counters) nft list counters ;;
  *) echo "uso: $0 start|stop|status|counters"; exit 1 ;;
esac
