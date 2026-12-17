# QoS VNF

Virtual network functions (VNFs) that give QoS to a bottleneck link, on a CORE topology running in Docker:
access control, classification/marking, policing + scheduling and passive monitoring, with
a live web dashboard and scripts for repeated, comparable experiments.

```
voip  ┐
video ├─ sw n1 ─ fw ─ classif ─ policer ─ monitor ─ sw n2 ─┬ s_voip
bulk  │  10.0.1.0/24  .2.0/30   .3.0/30    .4.0/30  10.0.9.0/24 ├ s_video
rogue ┘                                                      └ s_bulk
```

## VNFs

| Node | VNF | Implementation |
|---|---|---|
| `fw` | Access control | nftables whitelist (src → dst : port), policy drop, counters `c_rogue` / `c_unauth` (`vnfs/firewall/`) |
| `classif` | Classification / marking | Scapy + NFQUEUE; the hosts' DSCP is discarded (trust boundary), EF only for RTP v2 payloads. Kernel reference: `classif.sh iptables` (`vnfs/classifier/`) |
| `policer` | Policing + scheduling | ingress token-bucket policing per class; egress HTB (EF > AF41 > BE) on the 10 Mbit/s bottleneck. Baseline: single TBF/FIFO (`vnfs/policer/`) |
| `monitor` | Monitoring | passive sniffer: pps, bps, one-way delay, jitter, RTP loss per DSCP class and per client → `results/monitor.csv`, `monitor_flows.csv` (`vnfs/monitor/`) |

The firewall is the first hop so that floods are dropped in the kernel before reaching the userspace classifier.

## Traffic

| Client | Generator | Server | Port | Class |
|---|---|---|---|---|
| `voip` | `traffic/rtp_probe.py`, 50 pps × 172 B (G.711) | `s_voip` (echo) | UDP 16384 | EF |
| `video` | `iperf3 -u -b 5M` | `s_video` | UDP 5004 + TCP 5004 (iperf3 control) | AF41 |
| `bulk-ftp` | `iperf3 -P 2` (greedy TCP) | `s_bulk` | TCP 21 | BE |
| `rogue` | `rtp_probe.py`, 3000 pps (flood from an unauthorized host) | `s_voip` | UDP 16384 | dropped by `fw` |

The bottleneck (`LINK_KBIT`, default 10 Mbit/s, emulated with `tc` at the `policer` output) and every policer/HTB rate are defined in `qos-vnf/config/qos.env` as percentages of it, so changing one number rescales the whole policy. Ports are defined there too; `rules.nft`, `rules.json` and `policer/ctl.sh` must match them.

## 1. Setup

From the host:

```bash
bash docker/core.bash --build
bash docker/core.bash --start
bash docker/core.bash --gui        # opens CORE with topology/topologia_qos.xml
```

In the CORE GUI, **start the session** (restart it after changing the topology). `bash docker/core.bash --help` lists all options.

## 2. Running experiments

Inside the container:

```bash
bash docker/core.bash --shell
cd /workspace/qos-vnf

./tools/scenario.py --start                 # servers + monitor
./tools/scenario.py --baseline 30           # no QoS
./tools/scenario.py --qos 30                # fw + classifier + DiffServ/HTB
./tools/scenario.py --qos --no-rogue 30     # same without the attacker (results/qos_norogue_*)
./tools/scenario.py --stop
```

Each run writes to `qos-vnf/results/` (`<tag>` = `baseline`, `qos`, `baseline_norogue`, `qos_norogue`):

| File | Content |
|---|---|
| `<tag>_voip.json/.csv`, `<tag>_video.json`, `<tag>_bulk.json`, `<tag>_rogue.json` | client results (RTT/loss/jitter, iperf3) |
| `<tag>_vnf_counters.txt` | evidence that each VNF acted: nft counters, `tc -s`, NFQUEUE/classifier counters |
| `<tag>_meta.json` | run parameters and start/end timestamps |
| `monitor.csv`, `monitor_flows.csv` | per-second monitor samples, per DSCP class and per client (voip/video/bulk/rogue) |
| `vnf_live.csv` | per-second counters of fw, classifier and policer (drops per place, queue backlog, NFQUEUE) |

After editing the topology or the `route_add` lines of `nodes/*.sh`, check the paths in both directions without starting CORE:

```bash
python3 tools/check_routes.py
```

## 3. Repeated runs and aggregation

A single run is not enough (run-to-run variation is large). `campaign.py` runs every scenario N times
(interleaved, with a cool-down) and archives each run; `aggregate.py` produces the tables and figure.

```bash
./tools/campaign.py -n 5 -d 30       # 4 scenarios × 5 repetitions × 30 s (~25 min); --dry-run shows the plan
python3 tools/aggregate.py results/campaign-<timestamp>
```

Output in `results/campaign-<timestamp>/`: `<scenario>/run<k>/` (raw files), `runs.csv`, `summary.csv`,
`summary.md` (mean ± sd, QoS vs baseline with a confidence-interval check from 5 runs on) and
`fig_overview.png` (whiskers: 95 % CI with n ≥ 5, min–max otherwise). Client metrics are the primary
source; the monitor's RTP loss counter is only reliable at low load and is not used.

## 4. Dashboard

One process on the host, standard library only (no containers, no Prometheus, no Grafana, no internet):

```bash
python3 dashboard/server.py            # http://localhost:8000   (--port, --host 0.0.0.0)
```

It reads the files in `qos-vnf/results/`, so it works while an experiment runs (updates every 2 s) and afterwards (never empty: it shows the last run).

| Tab | Content |
|---|---|
| **Corrida** | tiles (VoIP RTT p99/loss, video loss, bulk Mbit/s, rogue blocked, policer drops) and charts: throughput per client, VoIP one-way delay, jitter, throughput per DSCP class, **drops per place** (fw, ingress policing, EF/AF41/BE queues), queue backlog, classifier NFQUEUE in vs processed, policer egress. Pick any past run in the selector. |
| **Comparar** | two runs (e.g. baseline vs QoS) overlaid, with the client metrics side by side and their ratio |
| **Campanha** | a `campaign.py` folder: mean, runs and min–max (95 % CI from n ≥ 5) for baseline vs QoS, with and without rogue |

`/metrics` serves the latest values in Prometheus text format, in case a Prometheus/Grafana is required:
add `- targets: ["host.docker.internal:8000"]` to a scrape config. Every chart has a table view and light/dark themes.

## Layout

```
docker/            CORE image and container helper (core.bash)
topology/          CORE topology (XML)
qos-vnf/
  config/qos.env   addresses, ports, rates (single source for the shell scripts)
  nodes/           one script per node: sets its routes and runs the VNF / client / server
  vnfs/            firewall, classifier, policer, monitor
  traffic/         rtp_probe.py (VoIP probe, echo server, flood)
  tests/           test_classifier.py (offline unit tests of the classifier: python3 tests/test_classifier.py)
  tools/           scenario.py, campaign.py, aggregate.py, vnfparse.py (counter parsers), check_routes.py
dashboard/         server.py + index.html (live dashboard, see section 4)
```
