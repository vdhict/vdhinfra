"""Counting logic of pqc-esp-reorder.py on synthetic sequence numbers. Run: python3 -m unittest hack/ops/test_pqc_esp_reorder.py"""
import importlib.util
import io
import pathlib
import struct
import unittest

spec = importlib.util.spec_from_file_location("reorder", pathlib.Path(__file__).with_name("pqc-esp-reorder.py"))
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)
A, B = (bytes([10, 0, 0, 1]), bytes([10, 0, 0, 9]), 2), (bytes([10, 0, 0, 2]), bytes([10, 0, 0, 9]), 2)


def run(seqs, key=A):
    t = r.Reorder()
    for s in seqs:
        t.add(key, s & 0xFFFFFFFF)
    return dict(zip(("top", "packets", "late", "deep", "max", "dup"), t.sa[key]))


def pcap(packets):
    out = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 64, 1)
    for (src, dst, spi), seq, proto in packets:
        p = bytes(12) + b"\x08\x00" + b"\x45" + bytes(8) + bytes([proto]) + bytes(2) + src + dst
        p += struct.pack(">II", spi, seq) + bytes(22)
        out += struct.pack("<IIII", 0, 0, len(p), 1500) + p
    return io.BytesIO(out)


class Counting(unittest.TestCase):
    def test_in_order(self):
        x = run(range(1, 5001))
        self.assertEqual((x["packets"], x["late"], x["deep"]), (5000, 0, 0))

    def test_shallow_reorder(self):
        x = run([1, 3, 2, 5, 4, 100, 50])
        self.assertEqual((x["late"], x["deep"], x["max"]), (3, 0, 50))

    def test_window_edge(self):
        self.assertEqual(run([5000, 5000 - 1023])["deep"], 0)
        self.assertEqual(run([5000, 5000 - 1024])["deep"], 1)

    def test_deep_reorder_does_not_move_top(self):
        x = run(list(range(1, 3001)) + [100, 101, 102, 3001])
        self.assertEqual((x["late"], x["deep"], x["max"], x["top"]), (3, 3, 2900, 3001))

    def test_two_sas_do_not_mix(self):
        t = r.Reorder()
        for i in range(1, 2001):
            t.add(A, 900000 + i)
            t.add(B, i)
        self.assertEqual((len(t.sa), t.total(1), t.total(2), t.total(3)), (2, 4000, 0, 0))

    def test_wrap_in_order(self):
        x = run(range(2**32 - 2000, 2**32 + 2000))
        self.assertEqual((x["late"], x["deep"], x["top"]), (0, 0, 1999))

    def test_wrap_late(self):
        x = run([2**32 - 1, 2**32 + 10, 2**32 - 5, 2**32 + 3000, 2**32 - 1])
        self.assertEqual((x["late"], x["deep"]), (2, 1))

    def test_duplicate_is_not_late(self):
        x = run([7, 7])
        self.assertEqual((x["late"], x["dup"]), (0, 1))


class Pcap(unittest.TestCase):
    def test_stream(self):
        t = r.Reorder()
        skipped = r.read_pcap(pcap([(A, 5000, 50), (B, 1, 50), (A, 1, 50), (A, 9, 6), (B, 2, 50)]), t)
        self.assertEqual((skipped, len(t.sa), t.sa[A][3], t.sa[B][3]), (1, 2, 1, 0))

    def test_truncated_stream_ends_cleanly(self):
        t = r.Reorder()
        r.read_pcap(io.BytesIO(pcap([(A, 1, 50), (A, 2, 50)]).getvalue()[:-5]), t)
        self.assertEqual(t.total(1), 1)


class Reading(unittest.TestCase):
    def test_verdict(self):
        for args, word in (((2300, 2350, 10**7, 0), "CONFIRMED"), ((0, 2350, 10**7, 0), "REFUTED"),
                           ((1000, 2350, 10**7, 0), "PARTIAL"), ((0, 0, 10**7, 0), "INCONCLUSIVE"),
                           ((2300, 2350, 10**6, 20000), "INCONCLUSIVE"), ((0, 2350, 0, 0), "INVALID")):
            self.assertTrue(r.verdict(*args).startswith(word), (args, r.verdict(*args)))

    def test_order_basis(self):
        two = "IPSEC AH/ESP over IPV4 flows use these fields for computing Hash flow key:\nIP SA\nIP DA\n"
        self.assertTrue(r.order_basis(two, ["00", "00"]).startswith("exact"))
        self.assertTrue(r.order_basis(two, ["00", "0f"]).startswith("approximate"))
        self.assertTrue(r.order_basis(two + "L4 bytes 0 & 1 [TCP/UDP src port]\n", ["00"]).startswith("approximate"))
        self.assertTrue(r.order_basis("", ["00"]).startswith("approximate"))


if __name__ == "__main__":
    unittest.main()
