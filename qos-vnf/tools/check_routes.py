#!/usr/bin/env python3
"""Static routing check: topology XML + route_add/default lines of nodes/*.sh -> hop-by-hop path.
Usage: check_routes.py [topology.xml] [nodes_dir]     (exit 1 if any path is broken)"""
import ipaddress as ip, re, sys, xml.etree.ElementTree as ET
from pathlib import Path

root = Path(__file__).resolve().parents[2]
topo = Path(sys.argv[1]) if len(sys.argv) > 1 else root / "topology/topologia_qos.xml"
nodes_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else root / "qos-vnf/nodes"
SCRIPT = {"voip": "voip", "video": "video", "bulk-ftp": "bulk", "rogue": "rogue", "s_voip": "s_voip",
          "s_video": "s_video", "s_bulk": "s_bulk", "fw": "fw", "classif": "classif", "policer": "policer",
          "monitor": "monitor"}
SWITCH_IDS = {"1", "2"}

t = ET.parse(topo).getroot()
name = {d.get("id"): d.get("name") for d in t.iter("device")}
ifaces = {}                                   # node -> [(ip_interface, l2_domain_key)]
for l in t.iter("link"):
    a, b = l.get("node1"), l.get("node2")
    for me, other, tag in ((a, b, "iface1"), (b, a, "iface2")):
        el = l.find(tag)
        if el is not None and el.get("ip4") and me not in SWITCH_IDS:
            dom = ("sw", other) if other in SWITCH_IDS else ("p2p", min(a, b), max(a, b))
            ifaces.setdefault(name[me], []).append((ip.ip_interface(f'{el.get("ip4")}/{el.get("ip4_mask")}'), dom))

routes = {}                                    # node -> [(net, gw)]
for n, sc in SCRIPT.items():
    p = nodes_dir / f"{sc}.sh"
    r = []
    if p.exists():
        for line in p.read_text().splitlines():
            line = line.split("#")[0]
            m = re.search(r"route_add\s+(default|[0-9./]+)\s+via\s+([0-9.]+)", line)
            if m: r.append((ip.ip_network("0.0.0.0/0") if m[1] == "default" else ip.ip_network(m[1]), ip.ip_address(m[2])))
    routes[n] = r

def owner(addr, dom):
    for n, ifs in ifaces.items():
        for i, d in ifs:
            if i.ip == addr and d == dom: return n

def walk(src, dst):
    cur, hops = src, [src]
    for _ in range(12):
        ifs = ifaces[cur]
        if any(i.ip == dst for i, _ in ifs): return hops, True
        cand = [(i.network.prefixlen, None, d) for i, d in ifs if dst in i.network]       # connected
        cand += [(n.prefixlen, g, None) for n, g in routes.get(cur, []) if dst in n]       # static
        if not cand: return hops + ["(sem rota em %s para %s)" % (cur, dst)], False
        _, gw, _d = max(cand, key=lambda c: (c[0], c[1] is None))
        target = dst if gw is None else gw
        dom = next((d for i, d in ifs if target in i.network), None)
        nxt = owner(target, dom)
        if nxt is None: return hops + ["(next hop %s sem dono em %s)" % (target, cur)], False
        if nxt in hops and gw is not None and nxt == cur: return hops + ["(laço em %s)" % cur], False
        cur = nxt; hops.append(cur)
    return hops + ["(TTL)"], False

def addr(n): return next(i.ip for i, _ in ifaces[n])
bad = 0
for c in ("voip", "video", "bulk-ftp", "rogue"):
    for s in ("s_voip", "s_video", "s_bulk"):
        for a, b, tag in ((c, s, "ida  "), (s, c, "volta")):
            h, ok = walk(a, addr(b))
            bad += not ok
            if (c, s) in (("voip", "s_voip"), ("bulk-ftp", "s_bulk")) or not ok:
                print(("OK  " if ok else "FALHA"), tag, " -> ".join(h))
print("\nRESULTADO:", "todas as rotas OK" if not bad else f"{bad} caminhos com falha")
sys.exit(1 if bad else 0)
