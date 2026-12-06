#!/usr/bin/env bash
# Terminal video (10.0.1.21). Usage: video.sh [duration=30] [tag=manual]   (throughput: VIDEO_RATE=5M)
source "$(dirname "$0")/common.sh"; expect_node video
dur="${1:-30}"; tag="${2:-manual}"; out="$RESULTS_DIR/${tag}_video.json"
route_add default via 10.0.1.1; gw_check 10.0.1.1
iperf3 -c "$IP_S_VIDEO" -p "$VIDEO_PORT" -u -b "${VIDEO_RATE:-5M}" -l 1316 -t "$dur" -J > "$out"
jq -r 'if .error then "ERRO: "+.error else "vídeo: perda=\(.end.sum.lost_percent)%  jitter=\(.end.sum.jitter_ms) ms  débito=\(.end.sum.bits_per_second/1e6) Mbit/s" end' "$out"
echo "(JSON em $out)"
