# -*- coding: utf-8 -*-
"""
dab_bbframe.py - DAB da satellite in BBFrame DVB-S2 con GSE (es. NRK su 0.8W, MIS 171).

Catena (come pts2bbf + bbfedi2eti):
  pseudo-TS (PID 0x010E o 0x0118, formato Digital Devices / TBS 6903x)
    -> BBFrame (sincronismo 0xB8 + BBHEADER da 10 byte con CRC-8 DVB-S2, campo dati DFL/8 byte)
    -> pacchetti GSE (ETSI TS 102 606: interi, oppure inizio / mezzo / fine con ID di frammento)
    -> datagrammi IPv4 (protocollo 0x0800) -> stesso percorso dell'MPE: UDP -> EDI -> ETI.

Scritto da noi dalle norme (EN 302 307 BBHEADER, TS 102 606 GSE); pts2bbf (bbframe-tools) e bbfedi2eti
(eti-tools) sono serviti solo come riferimento per il formato dello pseudo-TS.
"""

import collections

PIDS = (0x010E, 0x0118)                                   # 270 (Linux) / 280 (Windows)


def _crc8_tab():
    t = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = ((c << 1) ^ 0xD5) & 0xFF if c & 0x80 else (c << 1) & 0xFF
        t.append(c)
    return t


def _crc32_tab():
    t = []
    for i in range(256):
        c = i << 24
        for _ in range(8):
            c = ((c << 1) ^ 0x04C11DB7) & 0xFFFFFFFF if c & 0x80000000 else (c << 1) & 0xFFFFFFFF
        t.append(c)
    return t


_CRC8 = _crc8_tab()
_CRC32 = _crc32_tab()


def crc8_dvbs2(data):
    """CRC-8 del BBHEADER (polinomio 0xD5, partenza 0)."""
    c = 0
    for b in data:
        c = _CRC8[c ^ b]
    return c


def crc32_mpeg2(data):
    """CRC-32 MPEG-2 (polinomio 0x04C11DB7, partenza 0xFFFFFFFF, senza riflessione)."""
    c = 0xFFFFFFFF
    for b in data:
        c = ((c << 8) & 0xFFFFFFFF) ^ _CRC32[((c >> 24) ^ b) & 0xFF]
    return c


class BbframeTs(object):
    """Pacchetti dello pseudo-TS -> BBFrame -> GSE -> datagrammi IPv4 (passati a on_ip)."""

    def __init__(self, on_ip):
        self.on_ip = on_ip
        self.buf = bytearray()
        self.frag = {}                                    # ID frammento GSE -> [lunghezza totale, dati]
        self.stats = collections.Counter()
        self.mis = collections.Counter()                  # MIS (ISI) visti nei BBHEADER

    def push_ts(self, pkt):
        n = pkt[7]                                        # byte 7: quanti byte di dati porta il pacchetto
        if n == 0 or n > 180:
            return
        if pkt[8] == 0xB8:                                # inizio di un BBFrame
            self.buf += pkt[8:8 + n]
        else:                                             # continuazione: i dati partono dal byte 9
            self.buf += pkt[9:8 + n]
        self._bbframes()

    def push_bytes(self, data):
        """Flusso di BBFrame con 0xB8 davanti (senza pseudo-TS), per registrazioni grezze."""
        self.buf += data
        self._bbframes()

    def _bbframes(self):
        b = self.buf
        while len(b) >= 11:
            if b[0] != 0xB8:                              # si cerca il sincronismo
                j = b.find(b"\xb8", 1)
                del b[:(j if j > 0 else len(b))]
                self.stats["resync"] += 1
                continue
            h = b[1:11]
            upl = (h[2] << 8) | h[3]
            dfl = (h[4] << 8) | h[5]
            if crc8_dvbs2(h[:9]) != h[9] or dfl == 0 or dfl > 58112 or dfl & 7 or upl & 7:
                del b[:1]                                 # non e' un BBHEADER: avanti di un byte
                self.stats["header_bad"] += 1
                continue
            tot = 11 + dfl // 8
            if len(b) < tot:
                if len(b) > 200000:                       # buffer anomalo: si ricomincia
                    del b[:]
                return
            dati = bytes(b[11:tot])
            if len(dati) >= 4 and crc32_mpeg2(bytes(b[1:tot - 4])) == int.from_bytes(dati[-4:], "big"):
                dati = dati[:-4]                          # CRC-32 finale opzionale
            self.mis[h[1]] += 1
            self.stats["bbframes"] += 1
            del b[:tot]
            self._gse(dati)

    def _gse(self, d):
        off = 0
        n = len(d)
        while off + 2 <= n:
            h = (d[off] << 8) | d[off + 1]
            ind, lt, ln = h >> 14, (h >> 12) & 3, h & 0x0FFF
            if h == 0:                                    # riempimento: fine dei pacchetti GSE
                break
            if ln > n - off - 2:
                self.stats["gse_bad"] += 1
                break
            p = d[off + 2:off + 2 + ln]
            off += 2 + ln
            self.stats["gse"] += 1
            lab = 6 if lt == 0 else (3 if lt == 1 else 0)
            if ind == 3:                                  # pacchetto intero
                if ln >= 2 + lab and p[0:2] == b"\x08\x00":
                    self.stats["ip"] += 1
                    self.on_ip(bytes(p[2 + lab:]))
            elif ind == 2:                                # inizio: ID, lunghezza totale, protocollo, etichetta
                if ln < 5 + lab:
                    continue
                fid, totale = p[0], (p[1] << 8) | p[2]
                self.frag.pop(fid, None)
                if p[3:5] == b"\x08\x00" and totale:
                    self.frag[fid] = [totale, bytearray(p[5 + lab:])]
            elif ind == 0:                                # mezzo
                f = self.frag.get(p[0]) if ln >= 1 else None
                if f is not None:
                    if len(f[1]) + len(p) - 1 > f[0]:     # supera la lunghezza totale dichiarata: frammento senza fine/ostile -> lo butto (niente crescita illimitata)
                        self.frag.pop(p[0], None)
                    else:
                        f[1] += p[1:]
            else:                                         # fine (ultimi 4 byte: CRC-32 del PDU)
                f = self.frag.pop(p[0], None) if ln >= 5 else None
                if f is not None:
                    f[1] += p[1:ln - 4]
                    self.stats["ip"] += 1
                    self.on_ip(bytes(f[1]))
