"""Does ESP reordering deeper than the replay window explain XfrmInStateProtoError? (tsk-2026-12-20-144)

Runs inside the capture pod of pqc-esp-reorder.yaml; pqc-measure-esp-reorder.sh pipes it in. It reads ESP headers only
(snaplen 64: outer IP + SPI + sequence number, never a key), keeps nothing on disk and prints totals only.

What is counted, per SA (outer source, outer destination, SPI): packets whose sequence number is 1024 or more behind
the highest one seen. With ESN and a 1024 window the kernel takes such a packet for the next 2^32 round, uses
seq_hi + 1, the GCM check fails and XfrmInStateProtoError goes up. The counter is node-wide, so ALL inbound ESP is
captured, not only that of the load.

Order. tcpdump sees packets in the order the CPUs hand them over. With several receive queues that is not the exact
decrypt order ACROSS SAs, which does not matter here. WITHIN one SA it is exact when the NIC picks the queue from the
outer addresses only and RPS is off: one SA is then one queue, and the tap and the decryption run in the same
softirq in the same order. order_basis() checks both settings and the result says "approximate" when they do not hold.
"""
import re
import signal
import struct
import subprocess
import sys
import threading
import time

WINDOW = 1024
PROTO = "XfrmInStateProtoError"


class Reorder:
    """Per-SA sequence tracking with the kernel's rule: the top only moves forward, modulo 2^32."""

    def __init__(self, window=WINDOW):
        self.window = window
        self.sa = {}  # key -> [top, packets, late, deep, max_depth, duplicate_of_top]

    def add(self, key, seq):
        s = self.sa.get(key)
        if s is None:
            self.sa[key] = [seq, 1, 0, 0, 0, 0]
            return
        s[1] += 1
        behind = (s[0] - seq) & 0xFFFFFFFF
        if behind == 0:
            s[5] += 1
        elif behind >= 0x80000000:  # ahead of the top, also across the 32 bit wrap
            s[0] = seq
        else:
            s[2] += 1
            if behind > s[4]:
                s[4] = behind
            if behind >= self.window:
                s[3] += 1

    def total(self, i):
        return sum(s[i] for s in self.sa.values())


def read_pcap(stream, tracker):
    """Feed every ESP packet of a pcap stream to the tracker; returns the packets that were not plain IPv4 ESP."""
    head = stream.read(24)
    if len(head) < 24:
        return 0
    order = {b"\xd4\xc3\xb2\xa1": "<", b"\x4d\x3c\xb2\xa1": "<"}.get(head[:4], ">")
    rec = struct.Struct(order + "8xI4x")
    esp = struct.Struct(">II")
    skipped = 0
    while True:
        h = stream.read(16)
        if len(h) < 16:
            return skipped
        caplen = rec.unpack(h)[0]
        p = stream.read(caplen)
        if len(p) < caplen:
            return skipped
        if caplen < 42 or p[12:14] != b"\x08\x00" or p[23] != 50:
            skipped += 1
            continue
        off = 14 + (p[14] & 15) * 4
        if caplen < off + 8:
            skipped += 1
            continue
        spi, seq = esp.unpack_from(p, off)
        tracker.add((p[26:30], p[30:34], spi), seq)


def verdict(deep, errors, packets, dropped):
    if packets == 0:
        return "INVALID: no ESP packets captured"
    if errors < 100:
        return "INCONCLUSIVE: fewer than 100 new errors, no burst in this window; run again"
    if dropped > packets * 0.01:
        return "INCONCLUSIVE: tcpdump dropped more than 1% of the packets; run again"
    ratio = deep / errors
    if 0.8 <= ratio <= 1.25:
        return f"CONFIRMED: deep reordering explains the errors (deep/errors {ratio:.2f})"
    if ratio < 0.1:
        return f"REFUTED: deep reordering does not explain the errors (deep/errors {ratio:.2f})"
    return f"PARTIAL: deep reordering is not the whole story (deep/errors {ratio:.2f})"


def xfrm_stat():
    with open("/proc/net/xfrm_stat") as f:
        return {k: int(v) for k, v in (line.split() for line in f)}


def order_basis(hash_text, rps_masks):
    fields = set(re.findall(r"^(IP SA|IP DA|L4 .*|VLAN.*|SPI.*|ESP.*)$", hash_text, re.M))
    if fields and fields <= {"IP SA", "IP DA"} and rps_masks and not any(int(m.replace(",", ""), 16) for m in rps_masks):
        return "exact per SA (queue chosen on outer addresses only, RPS off)"
    return "approximate (one SA may be spread over several CPUs: treat the count as an estimate)"


def nic_order(ifc):
    import glob

    text = subprocess.run(["ethtool", "-n", ifc, "rx-flow-hash", "esp4"], capture_output=True, text=True).stdout
    masks = [open(p).read().strip() for p in glob.glob(f"/sys/class/net/{ifc}/queues/rx-*/rps_cpus")]
    return order_basis(text, masks)


def main(ifc, seconds):
    order = nic_order(ifc)
    print("order:", order)
    dump = subprocess.Popen(
        ["tcpdump", "-p", "-ni", ifc, "-Q", "in", "-s", "64", "-B", "65536", "-w", "-", "esp"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=1 << 20)
    first = b""
    while b"listening on" not in first:
        first = dump.stderr.readline()
        if not first:
            sys.exit(f"tcpdump did not start (exit {dump.wait()})")
    before = xfrm_stat()
    tracker = Reorder()
    reader = threading.Thread(target=read_pcap, args=(dump.stdout, tracker))
    reader.start()
    print(f"capturing {seconds} s", flush=True)
    time.sleep(seconds)
    dump.send_signal(signal.SIGINT)
    after = xfrm_stat()
    reader.join()
    err = dump.stderr.read().decode()
    dump.wait()
    m = re.search(r"(\d+) packets? dropped by kernel", err)
    dropped = int(m.group(1)) if m else 0

    print("per SA: source > destination spi packets late deep(>=1024) max_depth")
    for (src, dst, spi), s in sorted(tracker.sa.items(), key=lambda x: -x[1][1]):
        name = ".".join(map(str, src)) + " > " + ".".join(map(str, dst))
        print(f"  {name} {spi} {s[1]} {s[2]} {s[3]} {s[4]}")
    packets, deep = tracker.total(1), tracker.total(3)
    print("xfrm_stat delta:", {k: after[k] - before[k] for k in after if after[k] != before[k]} or "none")
    errors = after[PROTO] - before[PROTO]
    print(f"total packets={packets} late={tracker.total(2)} deep={deep} {PROTO}=+{errors} tcpdump_dropped={dropped}")
    print(verdict(deep, errors, packets, dropped) + ("" if order.startswith("exact") else " [order approximate]"))


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]))
