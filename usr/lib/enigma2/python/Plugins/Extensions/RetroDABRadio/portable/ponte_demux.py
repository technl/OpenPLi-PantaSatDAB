# -*- coding: utf-8 -*-
"""
ponte_demux.py - Ponte per l'ETI (DAB direttamente nel PID, senza MPE): legge i PID dal demux del decoder
(filtro TS, come le registrazioni di Enigma2) e li manda in UDP a 127.0.0.1, dove li legge il motore
(dab_service.py --source udp://@127.0.0.1:PORTA --eti ...).
Si ferma con SIGTERM (lo manda il plugin) e libera sempre i filtri del demux (lezione dell'SF8008:
filtri lasciati occupati = demux "busy" fino al riavvio).

Uso: python3 ponte_demux.py --pid 7031[,7131] [--porta 5567] [--demux 0]
"""
import fcntl
import os
import select
import signal
import socket
import struct
import sys


def opzione(nome, predefinito):
    if nome in sys.argv:
        i = sys.argv.index(nome)
        if i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return predefinito


PIDS = [int(x, 0) for x in opzione("--pid", "").split(",") if x.strip()]
PORTA = int(opzione("--porta", "5567"))
DEMUX = "/dev/dvb/adapter0/demux%d" % int(opzione("--demux", "0"))

DMX_STOP = 0x00006F2A
DMX_START = 0x00006F29
DMX_SET_PES_FILTER = 0x40146F2C
DMX_SET_BUFFER_SIZE = 0x00006F2D
DMX_ADD_PID = 0x40026F33


def esci(*_):
    raise SystemExit(0)


signal.signal(signal.SIGTERM, esci)
if not PIDS or len(PIDS) > 16:
    print("ponte_demux: servono da 1 a 16 PID (--pid)", flush=True)
    sys.exit(2)

fd = os.open(DEMUX, os.O_RDWR | os.O_NONBLOCK)
avviato = False
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
try:
    for kb in (2048, 1024, 512, 256):
        try:
            fcntl.ioctl(fd, DMX_SET_BUFFER_SIZE, kb * 1024)
            break
        except OSError:
            pass
    # uscita 3 = TSDEMUX_TAP (TS letto dal demux), pes_type 20 = OTHER, avvio dopo aver aggiunto i PID
    fcntl.ioctl(fd, DMX_SET_PES_FILTER, struct.pack("<HxxIIII", PIDS[0], 0, 3, 20, 0))
    for p in PIDS[1:]:
        fcntl.ioctl(fd, DMX_ADD_PID, struct.pack("<H", p))
    fcntl.ioctl(fd, DMX_START)
    avviato = True
    print("ponte_demux: PID %s dal %s -> UDP 127.0.0.1:%d" % (",".join(map(str, PIDS)), DEMUX, PORTA), flush=True)
    buf = b""
    while True:
        r, _, _ = select.select([fd], [], [], 0.5)
        if not r:
            continue
        try:
            buf += os.read(fd, 188 * 512)
        except OSError:
            continue                                      # es. overflow del buffer: si va avanti
        k = buf.find(b"\x47")                             # allineamento ai pacchetti TS
        if k > 0:
            buf = buf[k:]
        n = (len(buf) // 188) * 188
        for i in range(0, n, 188 * 7):
            try:
                s.sendto(buf[i:min(i + 188 * 7, n)], ("127.0.0.1", PORTA))
            except OSError:
                pass                                      # motore non ancora pronto
        buf = buf[n:]
except SystemExit:
    pass
except OSError as ex:
    print("ponte_demux: errore demux: %s" % ex, flush=True)
finally:
    try:
        fcntl.ioctl(fd, DMX_STOP)                         # si liberano sempre i filtri
    except OSError:
        pass
    os.close(fd)
    s.close()
