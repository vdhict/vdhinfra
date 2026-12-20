import struct, sys
# usage: pqc-ceph-pcap-count.py file.pcap [port]  : counts TCP packets on ceph ports and those holding the plaintext marker;
# with a port also the marker packets to or from that port (one daemon, canary)
f = open(sys.argv[1], 'rb').read()
port = int(sys.argv[2]) if len(sys.argv) > 2 else None
e = '<' if f[:4] in (b'\x4d\x3c\xb2\xa1', b'\xd4\xc3\xb2\xa1') else '>'
off = 24; tcp = mark = byt = pm = pt = 0
while off + 16 <= len(f):
    ts, tn, cl, ol = struct.unpack(e + 'IIII', f[off:off + 16]); off += 16
    pk = f[off:off + cl]; off += cl
    if len(pk) < 54 or pk[12:14] != b'\x08\x00' or pk[23] != 6: continue
    ihl = (pk[14] & 0xf) * 4; sp, dp = struct.unpack('>HH', pk[14 + ihl:18 + ihl])
    tcp += 1; byt += len(pk); m = b'PQC-CEPH-MARKER' in pk
    mark += m
    if port and port in (sp, dp): pt += 1; pm += m
print(f"ceph tcp packets={tcp} ({byt} bytes) packets-with-plaintext-marker={mark}" + (f"; port {port}: packets={pt} with-marker={pm}" if port else ""))
