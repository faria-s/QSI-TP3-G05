#!/usr/bin/env bash
# Terminal  s_bulk (10.0.9.31) Ctrl+C to stop.
source "$(dirname "$0")/common.sh"; expect_node s_bulk
route_add default via 10.0.9.1; gw_check 10.0.9.1
exec iperf3 -s -p "$BULK_PORT"
