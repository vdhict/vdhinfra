import struct,sys
f=open(sys.argv[1],'rb').read(); e='<' if f[:4] in (b'\x4d\x3c\xb2\xa1',b'\xd4\xc3\xb2\xa1') else '>'
off=24; esp=tcp=mark=0; espb=0
while off+16<=len(f):
    ts,tn,cl,ol=struct.unpack(e+'IIII',f[off:off+16]); off+=16; pk=f[off:off+cl]; off+=cl
    if len(pk)<34 or pk[12:14]!=b'\x08\x00': continue
    p=pk[23]
    if p==50: esp+=1; espb+=len(pk)
    elif p==6:
        tcp+=1
        if b'PQC-MARKER-PLAINTEXT' in pk: mark+=1
print(f"ESP packets={esp} ({espb} bytes) tcp8080 packets={tcp} packets-with-plaintext-marker={mark}")
