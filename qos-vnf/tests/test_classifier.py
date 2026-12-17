#!/usr/bin/env python3
"""Offline unit test of the classification VNF (no CORE, no root): crafted Scapy packets -> class.

    python3 tests/test_classifier.py        (needs scapy; netfilterqueue is stubbed when missing)
"""
import importlib
import json
import sys
import types
import unittest
from pathlib import Path

try:
    importlib.import_module("netfilterqueue")
except ImportError:
    sys.modules["netfilterqueue"] = types.SimpleNamespace(NetfilterQueue=object)

CLF = Path(__file__).resolve().parents[1] / "vnfs" / "classifier"
sys.path.insert(0, str(CLF))
import classifier_nfq as clf  # noqa: E402
from scapy.layers.inet import IP, TCP, UDP  # noqa: E402

CFG = json.loads((CLF / "rules.json").read_text())
RTP = b"\x80\x00\x00\x01" + bytes(8) + bytes(150)      # RTP header, version 2
NOT_RTP = b"GET / HTTP/1.1\r\n" + bytes(150)


def udp(dport, payload, tos=0):
    return IP(src="10.0.1.11", dst="10.0.9.11", tos=tos) / UDP(sport=40000, dport=dport) / payload


def tcp(dport, tos=0):
    return IP(src="10.0.1.31", dst="10.0.9.31", tos=tos) / TCP(sport=40000, dport=dport)


class ClassifierRules(unittest.TestCase):
    def check(self, pkt, cls, rule):
        self.assertEqual(clf.classify(IP(bytes(pkt)), CFG["rules"], CFG["default"]), (cls, rule))

    def test_rtp_on_voip_port_is_ef(self):          self.check(udp(16384, RTP), "EF", "voip-rtp")
    def test_rtp_end_of_range_is_ef(self):          self.check(udp(16484, RTP), "EF", "voip-rtp")
    def test_forged_ef_non_rtp_is_be(self):         self.check(udp(16384, NOT_RTP, tos=0xB8), "BE", "default")
    def test_video_udp_is_af41(self):               self.check(udp(5004, NOT_RTP), "AF41", "video-rtp")
    def test_video_control_tcp_is_be(self):         self.check(tcp(5004), "BE", "default")
    def test_ftp_is_be(self):                       self.check(tcp(21), "BE", "bulk")
    def test_unknown_port_is_be(self):              self.check(tcp(8080), "BE", "default")
    def test_non_l4_is_be(self):                    self.check(IP(dst="10.0.9.11") / b"x", "BE", "non-l4")


class FakePacket:
    """Stands in for a netfilterqueue packet: the VNF reads the payload, rewrites it and accepts."""
    def __init__(self, raw): self.raw, self.verdict = raw, None
    def get_payload(self): return self.raw
    def set_payload(self, raw): self.raw = raw
    def accept(self): self.verdict = "accept"


class Marking(unittest.TestCase):
    def mark(self, pkt):
        fp = FakePacket(bytes(pkt))
        clf.Classifier(CFG["rules"], CFG["default"], "/dev/null").handle(fp)
        self.assertEqual(fp.verdict, "accept")
        return IP(fp.raw)

    def test_dscp_written_and_checksum_valid(self):
        out = self.mark(udp(16384, RTP))
        self.assertEqual(out.tos >> 2, 46)
        self.assertEqual(out.chksum, IP(bytes(out)).chksum)      # checksum recomputed on serialisation

    def test_host_dscp_is_overwritten(self):
        self.assertEqual(self.mark(udp(16384, NOT_RTP, tos=0xB8)).tos >> 2, 0)

    def test_ecn_bits_preserved(self):
        self.assertEqual(self.mark(udp(5004, NOT_RTP, tos=0x03)).tos, (34 << 2) | 0x03)

    def test_garbage_is_passed_unchanged(self):                  # fail-open
        fp = FakePacket(b"\x00\x01")
        clf.Classifier(CFG["rules"], CFG["default"], "/dev/null").handle(fp)
        self.assertEqual((fp.verdict, fp.raw), ("accept", b"\x00\x01"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
