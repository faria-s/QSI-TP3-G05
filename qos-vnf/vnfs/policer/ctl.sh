#!/usr/bin/env bash
# Policer VNF.  ctl.sh diffserv|baseline|stop|status
#   diffserv: eth0 (ingress)  token-bucket policing per class (excess is dropped)
#             eth1 (egress, 10 Mbit/s bottleneck)  HTB with priorities EF > AF41 > BE
#   baseline: eth1 plain TBF at the bottleneck rate, single FIFO (no classes, no policing)
source "$(dirname "$0")/../../config/qos.env"
IN=eth0; OUT=eth1
clear_all() { tc qdisc del dev $IN ingress 2>/dev/null; tc qdisc del dev $OUT root 2>/dev/null; return 0; }

case "${1:-}" in
  baseline)
    clear_all
    tc qdisc add dev $OUT root tbf rate $LINK_RATE burst $BASE_BURST limit $BASE_LIMIT
    echo "[policer] baseline (TBF $LINK_RATE, FIFO)" ;;

  diffserv)
    clear_all
    # --- ingress: policing by DSCP (0xb8 = EF, 0x88 = AF41)
    tc qdisc add dev $IN handle ffff: ingress
    tc filter add dev $IN parent ffff: protocol ip prio 1 u32 match ip tos 0xb8 0xfc \
        police rate $EF_POLICE burst $EF_PBURST drop flowid :1
    tc filter add dev $IN parent ffff: protocol ip prio 2 u32 match ip tos 0x88 0xfc \
        police rate $AF_POLICE burst $AF_PBURST drop flowid :1
    # --- egress: HTB, one pfifo per class; unclassified traffic goes to 1:30 (BE)
    tc qdisc add dev $OUT root handle 1: htb default 30
    tc class add dev $OUT parent 1:  classid 1:1  htb rate $LINK_RATE ceil $LINK_RATE
    tc class add dev $OUT parent 1:1 classid 1:10 htb rate $EF_RATE ceil $EF_CEIL prio 0 quantum 3000
    tc class add dev $OUT parent 1:1 classid 1:20 htb rate $AF_RATE ceil $AF_CEIL prio 1 quantum 3000
    tc class add dev $OUT parent 1:1 classid 1:30 htb rate $BE_RATE ceil $BE_CEIL prio 2 quantum 3000
    tc qdisc add dev $OUT parent 1:10 handle 10: pfifo limit $EF_QLEN
    tc qdisc add dev $OUT parent 1:20 handle 20: pfifo limit $AF_QLEN
    tc qdisc add dev $OUT parent 1:30 handle 30: pfifo limit $BE_QLEN
    tc filter add dev $OUT parent 1: protocol ip prio 1 u32 match ip tos 0xb8 0xfc flowid 1:10
    tc filter add dev $OUT parent 1: protocol ip prio 2 u32 match ip tos 0x88 0xfc flowid 1:20
    echo "[policer] diffserv (HTB $LINK_RATE: EF/AF41/BE)" ;;

  stop)   clear_all; echo "[policer] stop" ;;
  status) tc -s qdisc show dev $OUT; tc -s class show dev $OUT; tc -s filter show dev $IN parent ffff: ;;
  *) echo "uso: $0 diffserv|baseline|stop|status"; exit 1 ;;
esac
