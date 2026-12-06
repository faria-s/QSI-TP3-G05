#!/usr/bin/env bash
# Gerador de tráfego (corre no host; executa dentro dos nós).
#   gen.sh voip|video|bulk|rogue [duração_s] [tag]      resultados em results/<tag>_<fluxo>.json
source "$(dirname "$0")/../config/qos.env"
N="$REPO_DIR/orchestrator/nodectl.sh"
dur="${2:-30}"; tag="${3:-run}"; out="$RESULTS_DIR/${tag}"
case "${1:-}" in
  voip)   # 50 pps x 172 B  ~ 69 kbit/s (G.711 + RTP)
    "$N" voip "$PY" "$REPO_DIR/traffic/rtp_probe.py" client --dst $IP_S_VOIP --port $RTP_PORT \
         --pps 50 --size 172 --duration "$dur" --csv "${out}_voip.csv" --json "${out}_voip.json" ;;
  video)  # UDP CBR, pacotes de 1316 B (7 x TS)
    "$N" video iperf3 -c $IP_S_VIDEO -p $VIDEO_PORT -u -b "${VIDEO_RATE:-5M}" -l 1316 -t "$dur" -J > "${out}_video.json" ;;
  bulk)   # TCP greedy (FTP-like)
    "$N" bulk-ftp iperf3 -c $IP_S_BULK -p $BULK_PORT -t "$dur" -P 2 -J > "${out}_bulk.json" ;;
  rogue)  # host não autorizado: pacotes RTP-like com EF forjado (ROGUE_PPS x 172 B)
    "$N" rogue "$PY" "$REPO_DIR/traffic/rtp_probe.py" client --dst $IP_S_VOIP --port $RTP_PORT \
         --pps "${ROGUE_PPS:-3000}" --size 172 --tos 184 --duration "$dur" --json "${out}_rogue.json" ;;
  *) sed -n '2,3p' "$0"; exit 1 ;;
esac
