#!/usr/bin/env bash
# Terminal bulk-ftp (10.0.1.31). Usage: bulk.sh [duration_s=30] [tag=manual]
source "$(dirname "$0")/common.sh"; expect_node bulk-ftp
dur="${1:-30}"; tag="${2:-manual}"; out="$RESULTS_DIR/${tag}_bulk.json"
route_add default via 10.0.1.1; gw_check 10.0.1.1
iperf3 -c "$IP_S_BULK" -p "$BULK_PORT" -t "$dur" -P 2 -J > "$out"
jq -r 'if .error then "ERRO: "+.error else "bulk: débito=\(.end.sum_received.bits_per_second/1e6) Mbit/s" end' "$out"
echo "(JSON em $out)"
