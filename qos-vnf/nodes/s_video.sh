#!/usr/bin/env bash
# Terminal s_video (10.0.9.21) Ctrl+C to stop.
source "$(dirname "$0")/common.sh"; expect_node s_video
route_add default via 10.0.9.1; gw_check 10.0.9.1
exec iperf3 -s -p "$VIDEO_PORT"
