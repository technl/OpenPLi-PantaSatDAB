# -*- coding: utf-8 -*-
"""
dab_engine.py - Motore DAB/DAB+ da satellite (prima tappa: EDI su MPE -> ETI-NI -> FIC).

Catena: TS -> sezioni MPE (PID) -> datagram IP/UDP multicast -> EDI (PFT -> AF -> TAG)
        -> frame ETI-NI da 6144 byte -> FIC (ensemble, servizi, sottocanali).

Scritto dalle norme ETSI (TS 102 821 PFT/AF, TS 102 693 EDI, ETS 300 799 ETI, EN 300 401 FIC).
Il codice Rust di VMA Radio Lab / DecSAT e' servito solo come riferimento per i punti delicati.

Uso (prove da riga di comando):
    python dab_engine.py --file E:\\Temp\\dab_7E_12567V.ts --list
    python dab_engine.py --file E:\\Temp\\dab_7E_12567V.ts --dest 239.132.1.50:5004 --eti E:\\Temp\\swr.eti
    python dab_engine.py --source udp://@239.0.0.1:1234 --list --seconds 20
    python dab_engine.py --source tcp://192.168.1.16:8080 --list --seconds 20   (server TCP del Signal Analyzer)
"""

import argparse
import collections
import ctypes
import os
import socket
import sys
import time

_here = os.path.dirname(os.path.abspath(__file__))
if _here not in sys.path:
    sys.path.insert(0, _here)
import mpe_probe as mp                                   # noqa: E402  (riuso: socket, TS, sezioni, IP/UDP)

TS = 188
ETI_LEN = 6144


# ----------------------------------------------------------------------------
# CRC-16 CCITT (polinomio 0x1021, partenza 0xFFFF, risultato invertito): PFT, AF, ETI, FIB
# ----------------------------------------------------------------------------

def _crc_table():
    t = []
    for i in range(256):
        c = i << 8
        for _ in range(8):
            c = ((c << 1) ^ 0x1021) if c & 0x8000 else (c << 1)
        t.append(c & 0xFFFF)
    return t


_CRC_T = _crc_table()
import binascii as _binascii                              # ⚡ CRC-16 in C (vedi crc16)


def crc16(data):
    """CRC-16 CCITT del DAB (partenza 0xFFFF, risultato invertito). Calcolato in C da binascii."""
    return _binascii.crc_hqx(data, 0xFFFF) ^ 0xFFFF       # ⚡ ~38 volte piu' veloce del giro in Python


def crc16_python(data):
    """Stesso calcolo in Python puro (riferimento per le prove)."""
    c = 0xFFFF
    for b in data:
        c = ((c << 8) & 0xFFFF) ^ _CRC_T[((c >> 8) ^ b) & 0xFF]
    return c ^ 0xFFFF


def crc_ok(data):
    """Gli ultimi 2 byte sono il CRC dei precedenti."""
    return len(data) >= 2 and crc16(data[:-2]) == int.from_bytes(data[-2:], "big")


# ----------------------------------------------------------------------------
# EDI: PFT (frammenti) -> AF (pacchetto) -> TAG -> frame ETI-NI
# ----------------------------------------------------------------------------

class EdiDecoder(object):
    """Un decoder per ogni flusso multicast (un ensemble)."""

    MAX_GROUPS = 8

    def __init__(self):
        self.groups = collections.OrderedDict()           # pseq -> {count, fec, rsk, rsz, frags}
        self.is_deti = False
        self.stats = collections.Counter()

    # -- datagram UDP: uno o piu' pacchetti PF / AF ---------------------------
    def push(self, data, out):
        pos, n = 0, len(data)
        while pos + 2 <= n:
            sync = data[pos:pos + 2]
            if sync == b"AF":
                if n - pos < 12:
                    break
                ln = int.from_bytes(data[pos + 2:pos + 6], "big")
                if pos + 12 + ln > n:
                    self.stats["af_short"] += 1
                    break
                self.af(data[pos:pos + 12 + ln], out)
                pos += 12 + ln
            elif sync == b"PF":
                if n - pos < 14:
                    break
                flags = int.from_bytes(data[pos + 10:pos + 12], "big")
                plen = flags & 0x3FFF
                head = 12 + (2 if flags & 0x8000 else 0) + (4 if flags & 0x4000 else 0) + 2
                if pos + head + plen > n:
                    self.stats["pf_short"] += 1
                    break
                self.pf(data[pos:pos + head + plen], head, plen, flags, out)
                pos += head + plen
            else:
                self.stats["no_sync"] += 1
                break

    # -- frammento PFT ---------------------------------------------------------
    def pf(self, p, head, plen, flags, out):
        if not crc_ok(p[:head]):                         # CRC dell'intestazione PF
            self.stats["pf_crc"] += 1
            return
        pseq = int.from_bytes(p[2:4], "big")
        findex = int.from_bytes(p[4:7], "big")
        fcount = int.from_bytes(p[7:10], "big")
        fec = bool(flags & 0x8000)
        rsk = p[12] if fec else 0
        rsz = p[13] if fec else 0
        if fcount == 0 or findex >= fcount or fcount > 1024 or fcount * plen > 2 * 1024 * 1024:
            self.stats["pf_bad"] += 1                     # [Superdish 9nov] tetto anche su fcount*plen: niente gruppi da decine di MB (DoS di deinterleave)
            return
        self.stats["pf"] += 1
        g = self.groups.get(pseq)
        if g is None or g["count"] != fcount or g["fec"] != fec:
            g = self.groups[pseq] = {"count": fcount, "fec": fec, "rsk": rsk, "rsz": rsz,
                                     "frags": [None] * fcount}
            while len(self.groups) > self.MAX_GROUPS:      # gruppi rimasti incompleti: si scartano
                self.groups.popitem(last=False)
                self.stats["pf_lost"] += 1
        if g["frags"][findex] is None:
            g["frags"][findex] = bytes(p[head:head + plen])
        if any(f is None for f in g["frags"]):
            return                                        # (recupero RS dei frammenti mancanti: tappa successiva)
        del self.groups[pseq]
        af = self._join(g)
        if af is None:
            self.stats["pf_join_err"] += 1
            return
        self.af(af, out)

    def _join(self, g):
        frags = g["frags"]
        if not g["fec"]:
            return b"".join(frags)
        # PFT con Reed-Solomon: i frammenti sono le colonne di una matrice; le righe sono le
        # parole di codice RS(k+48, k). Senza perdite basta togliere le 48 di parita'.
        k = g["rsk"]
        f = len(frags)
        size = len(frags[0])
        if any(len(x) > size for x in frags) or k == 0:
            return None
        total = f * size
        inter = bytearray(total)
        for col, fr in enumerate(frags):                  # ⚡ ogni frammento al suo posto in un colpo solo
            inter[col:col + len(fr) * f:f] = fr
        cw = k + 48
        blocks = total // cw
        data = bytearray(b"".join(inter[i * cw:i * cw + k] for i in range(blocks)))
        if g["rsz"]:
            data = data[:len(data) - g["rsz"]]
        if data[:2] != b"AF":
            return None
        ln = int.from_bytes(data[2:6], "big") + 12
        return bytes(data[:ln]) if ln <= len(data) else None

    # -- pacchetto AF ------------------------------------------------------------
    def af(self, p, out):
        ln = int.from_bytes(p[2:6], "big")
        if len(p) < ln + 12 or p[9:10] != b"T":
            self.stats["af_bad"] += 1
            return
        if p[8] & 0x80 and not crc_ok(p[:ln + 12]):     # bit CF: il CRC c'e' e va controllato
            self.stats["af_crc"] += 1
            return
        self.stats["af"] += 1
        tags = p[10:10 + ln]
        i = 0
        deti = None
        streams = {}
        while i + 8 <= len(tags):
            name = tags[i:i + 4]
            bits = int.from_bytes(tags[i + 4:i + 8], "big")
            val = tags[i + 8:i + 8 + (bits + 7) // 8]
            i += 8 + (bits + 7) // 8
            if name == b"*ptr":
                self.is_deti = val[:4] == b"DETI"
            elif name == b"deti":
                deti = val
            elif name[:3] == b"est" and len(val) >= 3:
                streams[name[3]] = val
        if not self.is_deti or deti is None:
            self.stats["af_no_deti"] += 1
            return
        fr = self._eti(deti, streams)
        if fr is None:
            self.stats["eti_bad"] += 1
            return
        out.append(fr)

    # -- TAG deti + est<n> -> frame ETI-NI (ETS 300 799) ----------------------------
    def _eti(self, d, streams):
        if len(d) < 6:
            return None
        h = int.from_bytes(d[0:2], "big")
        atstf, ficf, rfudf = h >> 15, (h >> 14) & 1, (h >> 13) & 1
        fct = ((h >> 8) & 0x1F) * 250 + (h & 0xFF)
        w = int.from_bytes(d[2:6], "big")
        mid = (w >> 22) & 3
        fp = (w >> 19) & 7
        mnsc = w & 0xFFFF
        pos = 6
        tist = 0xFFFFFF
        if atstf:
            if len(d) < pos + 8:
                return None
            tist = int.from_bytes(d[pos + 5:pos + 8], "big")
            pos += 8
        ficlen = (128 if mid == 3 else 96) if ficf else 0
        fic = d[pos:pos + ficlen]
        if len(fic) != ficlen or not ficf:
            return None
        nums = sorted(streams)
        if nums != list(range(1, len(nums) + 1)):
            return None                                   # manca uno stream: frame incompleto
        nst = len(nums)
        fl = nst + 1 + ficlen // 4
        sts = []
        for n in nums:
            v = streams[n]
            stc = int.from_bytes(v[0:3], "big")
            payload = v[3:]
            if len(payload) % 8:
                return None
            sts.append(((stc >> 18) & 63, (stc >> 8) & 1023, (stc >> 2) & 63, payload))
            fl += len(payload) // 4
        fr = bytearray(b"\x55" * ETI_LEN)
        f8 = fct % 250
        fr[0] = 0xFF                                      # ERR
        fr[1:4] = b"\x07\x3a\xb6" if f8 % 2 == 0 else b"\xf8\xc5\x49"   # FSYNC alternato
        fr[4] = f8                                        # FCT
        fr[5] = 0x80 | nst                                # FICF + NST
        fr[6] = (fp << 5) | (mid << 3) | ((fl >> 8) & 7)
        fr[7] = fl & 0xFF
        c = 8
        for sid, start, tpl, payload in sts:              # STC: descrizione di ogni sottocanale
            stl = len(payload) // 8
            fr[c] = (sid << 2) | ((start >> 8) & 3)
            fr[c + 1] = start & 0xFF
            fr[c + 2] = (tpl << 2) | ((stl >> 8) & 3)
            fr[c + 3] = stl & 0xFF
            c += 4
        fr[c:c + 2] = mnsc.to_bytes(2, "big")
        fr[c + 2:c + 4] = crc16(fr[4:c + 2]).to_bytes(2, "big")   # CRC dell'intestazione
        c += 4
        mst = c
        fr[c:c + ficlen] = fic
        c += ficlen
        for _, _, _, payload in sts:
            if c + len(payload) + 8 > ETI_LEN:
                return None
            fr[c:c + len(payload)] = payload
            c += len(payload)
        fr[c:c + 2] = crc16(fr[mst:c]).to_bytes(2, "big")         # CRC del MST
        fr[c + 2:c + 4] = b"\xff\xff"
        fr[c + 4:c + 8] = tist.to_bytes(4, "big")
        return bytes(fr)


# ----------------------------------------------------------------------------
# ETI-NI -> FIC -> elenco servizi (EN 300 401)
# ----------------------------------------------------------------------------

def eti_parts(fr):
    """Frame ETI-NI -> (fic, {subch_id: payload})."""
    nst = fr[5] & 0x7F
    mid = (fr[6] >> 3) & 3
    ficlen = (128 if mid == 3 else 96) if fr[5] & 0x80 else 0
    c = 8
    sts = []
    for i in range(nst):
        sid = fr[c] >> 2
        stl = ((fr[c + 2] & 3) << 8) | fr[c + 3]
        sts.append((sid, stl * 8))
        c += 4
    c += 4                                                # MNSC + CRC
    fic = fr[c:c + ficlen]
    c += ficlen
    subs = {}
    for sid, ln in sts:
        subs[sid] = fr[c:c + ln]
        c += ln
    return fic, subs


# Set di caratteri EBU Latin (ETSI TS 101 756, tabella 1): solo le posizioni che differiscono da ASCII
_EBU = dict(zip(range(0x80, 0xA0), "áàéèíìóòúùÑÇŞß¡Ĳâäêëîïôöûüñçşğıĳ"))
_EBU.update(zip(range(0xC0, 0xE0), "ÁÀÉÈÍÌÓÒÚÙŘČŠŽĐĿÂÄÊËÎÏÔÖÛÜřčšžđŀ"))
# [Superdish 7nov] completata la tabella EBU Latin (TS 101 756): righe mancanti 0xA0-0xBF (simboli) e 0xE0-0xFF (lettere, incluse le nordiche); prima i byte >=0xA0 fuori tabella cadevano nel latin-1 (0xF7 dava il segno di divisione al posto della lettera)
_EBU.update(zip(range(0xA0, 0xC0), "ªα©‰Ǧěňőπ€£$←↑→↓º¹²³±İńűµ¿÷°¼½¾§"))
_EBU.update(zip(range(0xE0, 0x100), "ÃÅÆŒŷÝÕØÞŊŔĆŚŹŦðãåæœŵýõøþŋŕćśźŧ "))


def _label(b):
    """Etichetta DAB (16 caratteri, EBU Latin) -> testo."""
    out = []
    for c in bytes(b):
        if 0x20 <= c < 0x7F:
            out.append(chr(c))
        elif c in _EBU:
            out.append(_EBU[c])
        elif c >= 0xA0:
            out.append(bytes([c]).decode("latin-1"))
    return "".join(out).strip()


class FicDecoder(object):
    """Raccoglie dai FIG: ensemble, servizi, componenti, sottocanali, etichette."""

    def __init__(self):
        self.eid = None
        self.ens_label = ""
        self.services = {}        # sid -> {label, comps: [(ascty, subch)]}
        self.subch = {}           # subch -> {start, form, size, prot}
        self.fib_ok = 0
        self.fib_err = 0

    def feed(self, fic):
        for i in range(0, len(fic) - 31, 32):
            fib = fic[i:i + 32]
            if not crc_ok(fib):
                self.fib_err += 1
                continue
            self.fib_ok += 1
            self._fib(fib[:30])

    def _fib(self, d):
        i = 0
        while i < len(d):
            h = d[i]
            if h == 0xFF:
                break
            typ, ln = h >> 5, h & 31
            body = d[i + 1:i + 1 + ln]
            i += 1 + ln
            if len(body) < 1:
                continue
            try:
                if typ == 0:
                    self._fig0(body)
                elif typ == 1:
                    self._fig1(body)
            except IndexError:
                pass

    def _fig0(self, b):
        pd = (b[0] >> 5) & 1
        ext = b[0] & 31
        x = b[1:]
        if ext == 0 and len(x) >= 2:                      # 0/0: identificativo dell'ensemble
            self.eid = int.from_bytes(x[0:2], "big")
        elif ext == 1:                                    # 0/1: organizzazione dei sottocanali
            j = 0
            while j + 3 <= len(x):
                sc = x[j] >> 2
                start = ((x[j] & 3) << 8) | x[j + 1]
                if x[j + 2] & 0x80:                       # forma lunga: EEP
                    if j + 4 > len(x):
                        break
                    opt = (x[j + 2] >> 4) & 7
                    lvl = (x[j + 2] >> 2) & 3
                    size = ((x[j + 2] & 3) << 8) | x[j + 3]
                    self.subch[sc] = {"start": start, "size": size,
                                      "prot": "EEP-%d%s" % (lvl + 1, "A" if opt == 0 else "B")}
                    j += 4
                else:                                     # forma corta: UEP (tabella)
                    self.subch[sc] = {"start": start, "size": None,
                                      "prot": "UEP #%d" % (x[j + 2] & 63)}
                    j += 3
        elif ext == 2:                                    # 0/2: servizi e loro componenti
            j = 0
            while j < len(x):
                n = 4 if pd else 2
                if j + n + 1 > len(x):
                    break
                sid = int.from_bytes(x[j:j + n], "big")
                ncomp = x[j + n] & 15
                j += n + 1
                svc = self.services.setdefault(sid, {"label": "", "comps": [], "data": bool(pd)})
                for _ in range(ncomp):
                    if j + 2 > len(x):
                        break
                    tmid = x[j] >> 6
                    if tmid == 0:                         # audio in stream MSC
                        ascty = x[j] & 63
                        sc = x[j + 1] >> 2
                        primary = (x[j + 1] >> 1) & 1
                        comp = (ascty, sc, primary)
                        if comp not in svc["comps"]:
                            svc["comps"].append(comp)
                    j += 2

    def _fig1(self, b):
        ext = b[0] & 7
        x = b[1:]
        if ext == 0 and len(x) >= 18:                     # 1/0: nome dell'ensemble
            self.eid = int.from_bytes(x[0:2], "big")
            self.ens_label = _label(x[2:18])
        elif ext == 1 and len(x) >= 18:                   # 1/1: nome del servizio (programma)
            sid = int.from_bytes(x[0:2], "big")
            self.services.setdefault(sid, {"label": "", "comps": [], "data": False})["label"] = _label(x[2:18])
        elif ext == 5 and len(x) >= 20:                   # 1/5: nome del servizio dati
            sid = int.from_bytes(x[0:4], "big")
            self.services.setdefault(sid, {"label": "", "comps": [], "data": True})["label"] = _label(x[4:20])

    def service_rows(self, subch_kbps):
        """[(nome, sid, tipo, subch, kbit/s, protezione)] per i servizi audio."""
        rows = []
        for sid, s in sorted(self.services.items(), key=lambda kv: kv[1]["label"].lower() or "~"):
            for ascty, sc, primary in s["comps"]:
                if not primary:
                    continue
                kind = "DAB+" if ascty == 63 else ("DAB" if ascty == 0 else "audio %d" % ascty)
                rows.append((s["label"] or "(SId %04X)" % sid, sid, kind, sc, subch_kbps.get(sc),
                             self.subch.get(sc, {}).get("prot", "")))
        return rows


# ----------------------------------------------------------------------------
# DAB+ (ETSI TS 102 563): sottocanale -> superframe -> Access Unit HE-AAC -> LOAS/LATM
# ----------------------------------------------------------------------------

def _fire_table():
    t = []
    for i in range(256):
        c = i << 8
        for _ in range(8):
            c = ((c << 1) ^ 0x782F) if c & 0x8000 else (c << 1)
        t.append(c & 0xFFFF)
    return t


_FIRE_T = _fire_table()


def fire_ok(sf):
    """Fire code: i primi 2 byte proteggono i 9 successivi (polinomio 0x782F, partenza 0)."""
    c = 0
    for b in sf[2:11]:
        c = ((c << 8) & 0xFFFF) ^ _FIRE_T[((c >> 8) ^ b) & 0xFF]
    return c == int.from_bytes(sf[0:2], "big") and any(sf[0:11])


class _Bits(object):
    def __init__(self):
        self.v = 0
        self.n = 0

    def put(self, val, nbits):
        self.v = (self.v << nbits) | (val & ((1 << nbits) - 1))
        self.n += nbits

    def bytes(self):
        pad = (-self.n) % 8
        return (self.v << pad).to_bytes((self.n + pad) // 8, "big")


_SR_INDEX = {96000: 0, 88200: 1, 64000: 2, 48000: 3, 44100: 4, 32000: 5, 24000: 6, 22050: 7,
             16000: 8, 12000: 9, 11025: 10, 8000: 11}


class FaadDecoder(object):
    """Decoder AAC FAAD2 (libfaad) caricato con ctypes: decodifica anche l'HE-AAC con frame da 960
    del DAB+, che ffmpeg non gestisce (SBR + 960). Cerca la DLL accanto a questo file o in 'faad'."""

    _ct = ctypes

    class _Info(ctypes.Structure):
        _fields_ = [("bytesconsumed", ctypes.c_ulong), ("samples", ctypes.c_ulong), ("channels", ctypes.c_ubyte),
                    ("error", ctypes.c_ubyte), ("samplerate", ctypes.c_ulong), ("sbr", ctypes.c_ubyte),
                    ("object_type", ctypes.c_ubyte), ("header_type", ctypes.c_ubyte),
                    ("num_front_channels", ctypes.c_ubyte), ("num_side_channels", ctypes.c_ubyte),
                    ("num_back_channels", ctypes.c_ubyte), ("num_lfe_channels", ctypes.c_ubyte),
                    ("channel_position", ctypes.c_ubyte * 64), ("ps", ctypes.c_ubyte)]

    NAMES = ("libfaad-2.dll", "libfaad2.dll", "faad.dll", "libfaad.so.2", "libfaad.dylib")

    @classmethod
    def find(cls, explicit=None):
        cands = [explicit] if explicit else []
        for d in (_here, os.path.join(_here, "faad")):
            cands += [os.path.join(d, n) for n in cls.NAMES]
        cands += list(cls.NAMES)                          # anche dal PATH di sistema
        for c in cands:
            if not c:
                continue
            try:
                if os.path.isabs(c) and os.path.isdir(os.path.dirname(c)) and hasattr(os, "add_dll_directory"):
                    os.add_dll_directory(os.path.dirname(c))   # le DLL di supporto accanto a libfaad
                return cls._ct.CDLL(c), c
            except OSError:
                continue
        return None, None

    def __init__(self, lib):
        ct = self._ct
        self.lib = lib
        lib.NeAACDecOpen.restype = ct.c_void_p
        lib.NeAACDecInit2.argtypes = [ct.c_void_p, ct.c_char_p, ct.c_ulong,
                                      ct.POINTER(ct.c_ulong), ct.POINTER(ct.c_ubyte)]
        lib.NeAACDecInit2.restype = ct.c_byte
        lib.NeAACDecDecode.argtypes = [ct.c_void_p, ct.POINTER(self._Info), ct.c_char_p, ct.c_ulong]
        lib.NeAACDecDecode.restype = ct.c_void_p
        lib.NeAACDecClose.argtypes = [ct.c_void_p]
        lib.NeAACDecGetErrorMessage.restype = ct.c_char_p
        lib.NeAACDecGetErrorMessage.argtypes = [ct.c_ubyte]
        self.h = None
        self.asc = None
        self.samplerate = 0
        self.channels = 0
        self.errors = collections.Counter()

    def configure(self, asc):
        """asc = AudioSpecificConfig (bytes). Si reinizializza solo se cambia."""
        if asc == self.asc and self.h:
            return True
        if self.h:
            self.lib.NeAACDecClose(self.h)
        ct = self._ct
        self.h = self.lib.NeAACDecOpen()
        sr, ch = ct.c_ulong(0), ct.c_ubyte(0)
        if self.lib.NeAACDecInit2(self.h, asc, len(asc), ct.byref(sr), ct.byref(ch)) < 0:
            if not self.errors["init"]:
                try:
                    sys.stderr.write("[FAAD] init fallita, configurazione %s\n" % _binascii.hexlify(asc).decode())
                    sys.stderr.flush()
                except Exception:
                    pass
            self.errors["init"] += 1
            return False
        self.asc = asc
        return True

    def decode(self, au):
        """Una AU -> PCM 16 bit interleaved (bytes), con frequenza e canali in self.samplerate/channels."""
        info = self._Info()
        ptr = self.lib.NeAACDecDecode(self.h, self._ct.byref(info), au, len(au))
        if info.error or not ptr or not info.samples:
            if info.error:
                self.errors[self.lib.NeAACDecGetErrorMessage(info.error).decode("ascii", "replace")] += 1
            return b""
        self.samplerate, self.channels = info.samplerate, info.channels
        return self._ct.string_at(ptr, info.samples * 2)


def _mono_a_stereo(pcm):
    """PCM 16 bit mono -> stereo (ogni campione su entrambi i canali)."""
    import array
    a = array.array("h")
    a.frombytes(pcm[:len(pcm) - len(pcm) % 2])
    b = array.array("h", bytes(len(a) * 4))
    b[0::2] = a
    b[1::2] = a
    return b.tobytes()


class WavOut(object):
    """PCM -> WAV in streaming (lunghezza 'infinita'): ffplay legge frequenza e canali dall'intestazione."""

    def __init__(self, fh):
        self.fh = fh
        self.started = False
        self.prebuf = 0.0                                 # [PantaSat] secondi di riserva prima di partire (HE-AAC v2)
        self._attesa = b""

    def write(self, pcm, sr, ch):
        if not pcm:
            return 0
        n = 0
        if not self.started:
            if ch not in (1, 2) or sr <= 0:
                return 0                                  # frame senza formato valido: aspetto il prossimo
            hdr = (b"RIFF" + (0xFFFFFFFF).to_bytes(4, "little") + b"WAVEfmt " + (16).to_bytes(4, "little") +
                   (1).to_bytes(2, "little") + ch.to_bytes(2, "little") + sr.to_bytes(4, "little") +
                   (sr * ch * 2).to_bytes(4, "little") + (ch * 2).to_bytes(2, "little") + (16).to_bytes(2, "little") +
                   b"data" + (0xFFFFFFFF).to_bytes(4, "little"))
            if self.prebuf > 0:
                # [PantaSat] HE-AAC v2: accumulo un po' di audio prima di partire, cosi' il lettore
                # ha una riserva e non resta a secco ogni 2 secondi (singhiozzo su OpenPLi)
                self._attesa += pcm
                if len(self._attesa) < int(sr * ch * 2 * self.prebuf):
                    return 0
                pcm, self._attesa = self._attesa, b""
                try:
                    sys.stderr.write("[FAAD] riserva di %.1f s pronta, parto\n" % self.prebuf)
                    sys.stderr.flush()
                except Exception:
                    pass
            try:
                sys.stderr.write("[FAAD] uscita WAV: %d Hz, %d canali\n" % (sr, ch))
                sys.stderr.flush()
            except Exception:
                pass
            self.fh.write(hdr)
            self.started = True
            n += len(hdr)
        self.fh.write(pcm)
        return n + len(pcm)


class DabPlusAudio(object):
    """Riceve i byte di un sottocanale DAB+ (un blocco ogni 24 ms) e produce un flusso LOAS/LATM
    con le Access Unit AAC: ffmpeg/ffplay lo decodificano direttamente (AAC con frame da 960)."""

    def __init__(self, pad=None, faad=None):
        self.faad = faad                                  # FaadDecoder: se c'e' l'uscita e' PCM (WAV)
        self.pcm_sr = self.pcm_ch = 0
        self.frames = []                                  # ultimi blocchi da 24 ms
        self.stats = collections.Counter()
        self.info = None                                  # descrizione del formato audio
        self.pad = pad                                    # PadDecoder per testo e immagini (facoltativo)

    def push(self, block):
        """block = byte del sottocanale di un frame ETI. Restituisce i byte LOAS prodotti."""
        self.frames.append(bytes(block))
        if len(self.frames) < 5:
            return b""
        sf = b"".join(self.frames[:5])
        if not fire_ok(sf):                               # non e' l'inizio di un superframe
            self.frames.pop(0)
            self.stats["sync_skip"] += 1
            return b""
        self.frames = []
        return self._superframe(sf)

    def _superframe(self, sf):
        s = len(sf) // 120                                # numero di parole RS(120,110)
        if s == 0:                                        # [Superdish 8nov] superframe troppo corto (subch stretto/corrotto): salta, non andare in IndexError
            return b""
        data = sf[:110 * s]                               # (la correzione RS si aggiunge piu' avanti)
        h = data[2]
        dac_rate, sbr, aac_ch, ps = (h >> 6) & 1, (h >> 5) & 1, (h >> 4) & 1, (h >> 3) & 1
        num_aus = {(0, 0): 4, (0, 1): 2, (1, 0): 6, (1, 1): 3}[(dac_rate, sbr)]
        starts = [{2: 5, 3: 6, 4: 8, 6: 11}[num_aus]]
        bits = int.from_bytes(data[3:3 + 8], "big")       # au_start da 12 bit l'uno
        for i in range(num_aus - 1):
            starts.append((bits >> (64 - 12 * (i + 1))) & 0xFFF)
        starts.append(len(data))
        out_sr = 48000 if dac_rate else 32000
        core_sr = out_sr // 2 if sbr else out_sr
        if self.info is None:
            self.info = "DAB+ %s%s%s, %d Hz" % ("HE-AAC v2" if ps else ("HE-AAC" if sbr else "AAC-LC"),
                                               "", " stereo" if (aac_ch or ps) else " mono", out_sr)
        asc = self._asc(core_sr, out_sr, sbr, ps, aac_ch)   # aac_channel_mode: 1 = nucleo stereo
        out = bytearray()
        for i in range(num_aus):
            a, b = starts[i], starts[i + 1]
            if not (0 < a < b <= len(data)):
                self.stats["au_bad"] += 1
                continue
            au = data[a:b]
            if not crc_ok(au):                            # ogni AU ha il suo CRC-16
                self.stats["au_crc"] += 1
                continue
            self.stats["au"] += 1
            if self.pad is not None:
                pf = au_pad(au[:-2])
                if pf:
                    self.pad.push(pf)
            if self.faad is not None:                     # PCM decodificato da FAAD2
                # [PantaSat] HE-AAC v2: FAAD2 vecchi (es. 2.8.8 di OpenPLi) non accettano l'oggetto 29 (PS)
                # nella configurazione esplicita -> init fallita, radio muta. Per il v2 uso la segnalazione
                # implicita (solo nucleo AAC-LC, come dablin): SBR e PS li trova FAAD2 dentro i dati.
                asc_faad = self._asc(core_sr, out_sr, 0, 0, aac_ch) if ps else asc
                if self.faad.configure(asc_faad.bytes()):
                    pcm = self.faad.decode(au[:-2])
                    if pcm and self.faad.channels == 1:
                        # [PantaSat] HE-AAC v2 (stereo parametrico): FAAD2 puo' dare frame mono e poi stereo.
                        # Il WAV dichiara canali e frequenza una volta sola: esco SEMPRE in stereo, cosi'
                        # l'intestazione resta valida per tutta la radio (prima: radio v2 mute su OpenPLi)
                        pcm = _mono_a_stereo(pcm)
                    if pcm:
                        out += pcm
                        self.pcm_sr = self.pcm_sr or self.faad.samplerate      # frequenza del primo frame buono
                        self.pcm_ch = 2
            else:
                out += self._loas(asc, au[:-2])
        self.stats["superframes"] += 1
        return bytes(out)

    @staticmethod
    def _asc(core_sr, out_sr, sbr, ps, stereo):
        """AudioSpecificConfig con segnalazione esplicita di SBR/PS e frameLengthFlag = 1 (960)."""
        b = _Bits()
        if sbr:
            b.put(29 if ps else 5, 5)                     # PS (HE-AAC v2) oppure SBR (HE-AAC)
            b.put(_SR_INDEX[core_sr], 4)
            b.put(2 if stereo else 1, 4)                  # canali del nucleo AAC (con PS e' mono)
            b.put(_SR_INDEX[out_sr], 4)                   # frequenza di uscita dell'SBR
            b.put(2, 5)                                   # oggetto di base: AAC LC
        else:
            b.put(2, 5)
            b.put(_SR_INDEX[core_sr], 4)
            b.put(2 if stereo else 1, 4)
        b.put(1, 1)                                       # frameLengthFlag: 960 campioni
        b.put(0, 1)                                       # dependsOnCoreCoder
        b.put(0, 1)                                       # extensionFlag
        return b

    @staticmethod
    def _loas(asc, payload):
        """Una AU in un pacchetto LOAS (AudioSyncStream) con la configurazione inclusa."""
        m = _Bits()
        m.put(0, 1)                                       # useSameStreamMux = 0: config presente
        m.put(0, 1)                                       # audioMuxVersion
        m.put(1, 1)                                       # allStreamsSameTimeFraming
        m.put(0, 6)                                       # numSubFrames
        m.put(0, 4)                                       # numProgram
        m.put(0, 3)                                       # numLayer
        m.put(asc.v, asc.n)                               # AudioSpecificConfig
        m.put(0, 3)                                       # frameLengthType
        m.put(0xFF, 8)                                    # latmBufferFullness
        m.put(0, 1)                                       # otherDataPresent
        m.put(0, 1)                                       # crcCheckPresent
        n = len(payload)
        while n >= 255:                                   # PayloadLengthInfo
            m.put(255, 8)
            n -= 255
        m.put(n, 8)
        for byte in payload:
            m.put(byte, 8)
        body = m.bytes()
        return bytes([0x56, 0xE0 | (len(body) >> 8), len(body) & 0xFF]) + body


# ----------------------------------------------------------------------------
# PAD (EN 300 401 7.4): testo DLS e immagini MOT Slideshow dentro le AU DAB+
# ----------------------------------------------------------------------------

def au_pad(au):
    """PAD di una AU DAB+: e' il data_stream_element (id 4) all'inizio della AU, se c'e'."""
    if len(au) < 3 or (au[0] >> 5) != 4:
        return None
    align = (au[0] >> 0) & 1                              # 3 bit id + 4 bit tag + 1 bit allineamento
    cnt = au[1]
    pos = 2
    if cnt == 255:
        cnt += au[2]
        pos = 3
    del align                                             # l'intestazione e' gia' allineata al byte
    return au[pos:pos + cnt] if pos + cnt <= len(au) else None


def _text(cs, b):
    """Testo DLS / MOT: set 0 = EBU Latin, 15 = UTF-8, 4 = ISO 8859-1."""
    if cs == 15:
        return bytes(b).decode("utf-8", "replace").strip()
    if cs == 4:
        return bytes(b).decode("latin-1").strip()
    return _label(b)


_XPAD_LEN = (4, 6, 8, 12, 16, 24, 32, 48)                 # lunghezze delle sotto-parti X-PAD variabili
_MIME_EXT = {(2, 0): ".gif", (2, 1): ".jpg", (2, 2): ".bmp", (2, 3): ".png"}


class PadDecoder(object):
    """F-PAD + X-PAD -> DLS (testo) e gruppi di dati MOT -> immagini dello slideshow."""

    def __init__(self, slides_dir=None, on_text=None, on_image=None):
        self.slides_dir = slides_dir
        self.on_text = on_text
        self.on_image = on_image
        self.last_app = 0
        self.last_len = 0
        self.dls_buf = bytearray()
        self.mot_buf = bytearray()
        self.mot_len = None
        self.dls_toggle = None
        self.dls_segs = {}
        self.dls_cs = 0
        self.text = ""
        self.mot = {}                                     # transport id -> {"head": {n: b}, "body": {n: b}, ...}
        self.done_mot = set()
        self.stats = collections.Counter()

    # -- un campo PAD (finisce con i 2 byte di F-PAD) ------------------------------
    def push(self, f):
        n = len(f)
        if n < 2:
            return
        l1, l0 = f[n - 2], f[n - 1]
        if l1 >> 6:                                       # F-PAD di tipo diverso da 00
            return
        xind = (l1 >> 4) & 3
        ci = bool(l0 & 0x02)
        xb = f[:n - 2][::-1]                              # l'X-PAD sta prima dell'F-PAD, al contrario
        subs = []
        pos = 0
        if xind == 0:
            return
        if xind == 1:                                     # X-PAD corto: 4 byte
            if ci:
                if not xb:
                    return
                subs.append((xb[0] & 31, 3))
                pos = 1
            else:
                subs.append((self._cont(), 4))
        elif xind == 2:                                   # X-PAD variabile
            if ci:
                for _ in range(4):
                    if pos >= len(xb):
                        return
                    b = xb[pos]
                    pos += 1
                    if b & 31 == 0:
                        break
                    subs.append((b & 31, _XPAD_LEN[b >> 5]))
            else:
                if not self.last_len:
                    return
                subs.append((self._cont(), self.last_len))
        else:
            return
        total = 0
        for app, ln in subs:
            self._sub(app, bytes(xb[pos:pos + ln]))
            pos += ln
            total += ln
            self.last_app = app
        if xind == 2 and ci:
            self.last_len = total
        elif xind == 1:
            self.last_len = 0

    def _cont(self):
        return {2: 3, 12: 13}.get(self.last_app, self.last_app)

    def _sub(self, app, data):
        self.stats["app%d" % app] += 1
        if app == 1:                                      # lunghezza del prossimo gruppo MOT (con CRC)
            if len(data) >= 4 and crc_ok(data[:4]):
                self.mot_len = ((data[0] & 0x3F) << 8) | data[1]
        elif app == 2:                                    # inizio di un segmento DLS
            self.dls_buf = bytearray(data)
            self._try_dls()
        elif app == 3 and self.dls_buf:
            self.dls_buf += data
            self._try_dls()
        elif app == 12:                                   # inizio di un gruppo di dati MOT
            self.mot_buf = bytearray(data)
            self._try_mot()
        elif app == 13 and self.mot_buf:
            self.mot_buf += data
            if len(self.mot_buf) > 65536:                 # [Superdish 8nov] flux corrotto (app-13 senza app-12/app-1): non far crescere mot_buf all'infinito
                self.mot_buf = bytearray()
            self._try_mot()

    # -- DLS ----------------------------------------------------------------------
    def _try_dls(self):
        b = self.dls_buf
        if len(b) < 2:
            return
        c = b[0] & 0x10
        ln = (b[0] & 0x0F)
        need = (2 + ln + 1 + 2) if not c else ((2 + (b[1] & 0x0F) + 1 + 2) if ln == 2 else 4)
        if len(b) < need:
            return
        g = bytes(b[:need])
        self.dls_buf = bytearray()
        if not crc_ok(g):
            self.stats["dls_crc"] += 1
            return
        self.stats["dls_seg"] += 1
        toggle, first, last = g[0] >> 7, (g[0] >> 6) & 1, (g[0] >> 5) & 1
        if c:
            if ln == 1:                                   # comando "cancella il testo"
                self.dls_segs = {}
                self.dls_last = None                      # [Superdish 8nov]
            return                                        # (DL Plus: tappa successiva)
        if toggle != self.dls_toggle:                     # nuovo testo
            self.dls_toggle = toggle
            self.dls_segs = {}
            self.dls_last = None                          # [Superdish 8nov] nuovo testo: dimentico l'ultimo segmento noto
        if first:
            self.dls_cs = g[1] >> 4
            seg = 0
        else:
            seg = (g[1] >> 4) & 7
        self.dls_segs[seg] = g[2:-2]
        if last:                                          # [Superdish 8nov] ricordo quale segmento porta il "last"
            self.dls_last = seg
        _lastseg = getattr(self, "dls_last", None)         # [Superdish 8nov] completo anche se il "last" e' arrivato PRIMA di un intermedio
        if _lastseg is not None and all(i in self.dls_segs for i in range(_lastseg + 1)):
            txt = _text(self.dls_cs, b"".join(self.dls_segs[i] for i in range(_lastseg + 1)))
            if txt and txt != self.text:
                self.text = txt
                self.dls_last = None
                if self.on_text:
                    self.on_text(txt)

    # -- gruppi di dati MOT -> oggetti ------------------------------------------------
    def _try_mot(self):
        if self.mot_len is None or len(self.mot_buf) < self.mot_len:
            return
        g = bytes(self.mot_buf[:self.mot_len])
        self.mot_buf = bytearray()
        self.mot_len = None
        self.stats["mot_groups"] += 1
        self._data_group(g)

    def _data_group(self, g):
        if len(g) < 2:
            return
        b0 = g[0]
        if b0 & 0x40:                                     # gruppo con CRC
            if not crc_ok(g):
                self.stats["mot_crc"] += 1
                return
            g = g[:-2]
        gtype = b0 & 0x0F
        pos = 2 + (2 if b0 & 0x80 else 0)
        seg_last, seg_no = False, 0
        if b0 & 0x20:                                     # campo segmento
            if pos + 2 > len(g):                          # [Superdish 7nov] 5.6.1 - guardia gruppo MOT troncato
                return
            seg_last = bool(g[pos] & 0x80)
            seg_no = ((g[pos] & 0x7F) << 8) | g[pos + 1]
            pos += 2
        tid = None
        if b0 & 0x10:                                     # accesso utente: transport id
            if pos >= len(g):                             # [Superdish 7nov] 5.6.1 - guardia gruppo MOT troncato
                return
            ua = g[pos]
            li = ua & 0x0F
            if ua & 0x10 and li >= 2 and pos + 3 <= len(g):   # [Superdish 8nov] non leggere un transport-id troncato (collassava a tid piccolo, oggetti diversi aliasati)
                tid = int.from_bytes(g[pos + 1:pos + 3], "big")
            pos += 1 + li
        if tid is None or gtype not in (3, 4) or pos + 2 > len(g):
            return
        seg = g[pos + 2:pos + 2 + (((g[pos] & 0x1F) << 8) | g[pos + 1])]   # intestazione di segmento: 13 bit
        if tid in self.done_mot:
            return
        o = self.mot.setdefault(tid, {"head": {}, "body": {}, "hlast": None, "blast": None})
        part = "head" if gtype == 3 else "body"
        o[part][seg_no] = seg
        if seg_last:
            o["hlast" if gtype == 3 else "blast"] = seg_no
        self._try_object(tid, o)
        while len(self.mot) > 20:                         # oggetti rimasti a meta': si tengono gli ultimi
            self.mot.pop(next(iter(self.mot)))

    def _try_object(self, tid, o):
        if o["hlast"] is None or o["blast"] is None:
            return
        if any(i not in o["head"] for i in range(o["hlast"] + 1)):
            return
        if any(i not in o["body"] for i in range(o["blast"] + 1)):
            return
        head = b"".join(o["head"][i] for i in range(o["hlast"] + 1))
        body = b"".join(o["body"][i] for i in range(o["blast"] + 1))
        if len(head) < 7:
            return
        core = int.from_bytes(head[:7], "big")
        body_size = core >> 28
        hsize = (core >> 15) & 0x1FFF
        ctype, csub = (core >> 9) & 0x3F, core & 0x1FF
        name = ""
        p = 7
        while p < min(hsize, len(head)):                   # parametri dell'estensione
            pli, pid = head[p] >> 6, head[p] & 0x3F
            p += 1
            if pli == 0:
                ln = 0
            elif pli == 1:
                ln = 1
            elif pli == 2:
                ln = 4
            else:
                if p >= len(head):                        # [Superdish 7nov] 5.6.1 - guardia parametro MOT troncato
                    break
                if head[p] & 0x80:
                    if p + 1 >= len(head):
                        break
                    ln = ((head[p] & 0x7F) << 8) | head[p + 1]
                    p += 2
                else:
                    ln = head[p] & 0x7F
                    p += 1
            val = head[p:p + ln]
            p += ln
            if pid == 0x0C and val:                       # ContentName
                name = _text(val[0] >> 4, val[1:])
        if len(body) < body_size:
            return
        body = body[:body_size]
        del self.mot[tid]
        self.done_mot.add(tid)
        if len(self.done_mot) > 512:                      # [Superdish 8nov] tetto ai transport-id noti: non tenerli all'infinito su sessione lunga
            self.done_mot.pop()
        self.stats["mot_objects"] += 1
        ext = _MIME_EXT.get((ctype, csub), "")
        if not name:
            name = "slide_%05d%s" % (tid, ext)
        elif ext and not os.path.splitext(name)[1]:
            name += ext
        path = None
        if self.slides_dir:
            safe = "".join(ch if ch.isalnum() or ch in "._- " else "_" for ch in os.path.basename(name)) or "slide"
            os.makedirs(self.slides_dir, exist_ok=True)
            path = os.path.join(self.slides_dir, safe)
            try:
                with open(path, "wb") as fh:
                    fh.write(body)
            except OSError:
                path = None
        if self.on_image:
            self.on_image(name, len(body), path)


# ----------------------------------------------------------------------------
# Ricevitore: TS -> MPE -> UDP -> un EdiDecoder per ogni destinazione
# ----------------------------------------------------------------------------

class DabReceiver(object):
    def __init__(self, pid=None, dest=None, eti_out=None, subch=None, audio_out=None, pad=None, faad=None):
        self.pid = pid
        self.subch = subch                                # sottocanale da estrarre (audio)
        self.audio = DabPlusAudio(pad, faad) if subch is not None else None
        self.audio_fh = audio_out                         # file binario o stdout
        self.wav = WavOut(audio_out) if (faad is not None and audio_out is not None) else None
        self.audio_bytes = 0
        self.dest = dest                                  # (ip, porta) o None = tutte
        self.asm = {}
        self.cand = collections.Counter()
        self.mpe_pids = set([pid]) if pid is not None else set()
        self.edi = {}                                     # (ip, porta, pid) -> EdiDecoder
        self.fic = {}                                     # (ip, porta, pid) -> FicDecoder
        self.frames = collections.Counter()
        self.subch_bytes = collections.defaultdict(dict)  # chiave -> {subch: byte per frame}
        self.eti_fh = open(eti_out, "wb") if eti_out else None
        self.eti_written = 0

    def feed_ts(self, pkt):
        if pkt[0] != 0x47:
            return
        pid = ((pkt[1] & 0x1F) << 8) | pkt[2]
        if pid == 0x1FFF:
            return
        afc = (pkt[3] >> 4) & 3
        if not afc & 1:
            return
        off = 4 + (1 + pkt[4] if afc & 2 else 0)
        if off >= TS:
            return
        payload = pkt[off:]
        pusi = pkt[1] & 0x40
        if pid not in self.mpe_pids:
            if self.pid is not None or not pusi or pid < 0x20:
                return
            ptr = payload[0]                              # autorilevamento: 3 sezioni 0x3E di fila
            if 1 + ptr < len(payload) and payload[1 + ptr] == 0x3E:
                self.cand[pid] += 1
                if self.cand[pid] >= 3:
                    self.mpe_pids.add(pid)
            else:
                self.cand[pid] = 0
            if pid not in self.mpe_pids:
                return
        a = self.asm.get(pid)
        if a is None:
            a = self.asm[pid] = mp.SectionAssembler()
        for s in a.feed(bool(pusi), pkt[3] & 15, payload):
            if s[0] == 0x3E and len(s) > 16 and not (s[5] & 0x3C):
                dg = s[12:-4]
                if s[5] & 0x02:
                    dg = dg[8:]
                self.feed_ip(dg, pid)

    def feed_ip(self, dg, pid):
        ip = mp.parse_ip_udp(dg)
        if ip is None or ip["proto"] != 17 or ip["frag"]:
            return
        if self.dest and (ip["dst"], ip["dport"]) != self.dest:
            return
        p = ip["payload"]
        if p[:2] not in (b"PF", b"AF"):
            return
        key = (ip["dst"], ip["dport"], pid)
        dec = self.edi.get(key)
        if dec is None:
            dec = self.edi[key] = EdiDecoder()
            self.fic[key] = FicDecoder()
        out = []
        dec.push(bytes(p), out)
        for fr in out:
            self.frames[key] += 1
            fic, subs = eti_parts(fr)
            self.fic[key].feed(fic)
            self.subch_bytes[key] = dict((k, len(v)) for k, v in subs.items())
            if self.eti_fh:
                self.eti_fh.write(fr)
                self.eti_written += 1
            if self.audio is not None and self.subch in subs:
                data = self.audio.push(subs[self.subch])
                if data and self.wav is not None:          # PCM da FAAD2 -> WAV
                    if not self.wav.started and self.audio.info and "v2" in self.audio.info:
                        self.wav.prebuf = 1.5                  # [PantaSat] riserva solo per le HE-AAC v2
                    self.audio_bytes += self.wav.write(data, self.audio.pcm_sr, self.audio.pcm_ch)
                elif data and self.audio_fh:               # LOAS/LATM per ffmpeg
                    self.audio_fh.write(data)
                    self.audio_bytes += len(data)

    def report(self):
        lines = []
        for key in sorted(self.edi):
            ip, port, pid = key
            f = self.fic[key]
            st = self.edi[key].stats
            kbps = dict((sc, n * 8 // 24) for sc, n in self.subch_bytes[key].items())   # byte ogni 24 ms
            lines.append("")
            lines.append("== %s:%d (PID 0x%04X)  Ensemble: %s  EId %s" % (
                ip, port, pid, f.ens_label or "?", ("%04X" % f.eid) if f.eid is not None else "?"))
            lines.append("   ETI frames %d  |  PF %d  AF %d  |  FIB ok %d err %d  |  persi: PF-crc %d, gruppi %d, AF-crc %d" % (
                self.frames[key], st["pf"], st["af"], f.fib_ok, f.fib_err, st["pf_crc"], st["pf_lost"], st["af_crc"]))
            for name, sid, kind, sc, kb, prot in f.service_rows(kbps):
                lines.append("   %-18s SId %04X  %-5s subch %2d  %4s kbit/s  %s" % (
                    name, sid, kind, sc, kb if kb is not None else "?", prot))
        return "\n".join(lines)

    def close(self):
        if self.eti_fh:
            self.eti_fh.close()


def main():
    ap = argparse.ArgumentParser(description="DAB/DAB+ from satellite: EDI over MPE -> ETI-NI -> services")
    ap.add_argument("--source", default="udp://@239.0.0.1:1234", help="udp://@IP:port (multicast) or tcp://IP:port (Signal Analyzer TCP server)")
    ap.add_argument("--file", default="", help="read a .ts file instead of UDP")
    ap.add_argument("--pid", default="auto", help="MPE PID (default: auto)")
    ap.add_argument("--dest", default="", help="only this EDI stream, e.g. 239.132.1.50:5004")
    ap.add_argument("--eti", default="", help="save the ETI-NI frames to this file (needs --dest)")
    ap.add_argument("--subch", type=int, default=None, help="DAB+ sub-channel to extract (needs --dest)")
    ap.add_argument("--audio", default="", help="with --subch: write LOAS/LATM audio here ('-' = stdout, for ffplay)")
    ap.add_argument("--slides", default="", help="with --subch: save the slideshow images in this folder")
    ap.add_argument("--decoder", default="auto", choices=("auto", "faad", "ffmpeg"),
                    help="auto: FAAD2 (WAV output) if libfaad is found, otherwise LOAS for ffmpeg")
    ap.add_argument("--faad-lib", default="", help="path of libfaad-2.dll (default: next to this file or in 'faad')")
    ap.add_argument("--seconds", type=float, default=20.0, help="live: how long to listen (0 = until Ctrl+C)")
    ap.add_argument("--list", action="store_true", help="print ensembles and services at the end")
    a = ap.parse_args()

    pid = None if a.pid in ("", "auto") else int(a.pid, 0)
    dest = None
    if a.dest:
        h, p = a.dest.rsplit(":", 1)
        dest = (h, int(p))
    if a.eti and not dest:
        ap.error("--eti richiede --dest (un solo ensemble per file)")
    if a.subch is not None and not dest:
        ap.error("--subch richiede --dest")
    afh = None
    if a.audio == "-":
        afh = sys.stdout.buffer
    elif a.audio:
        afh = open(a.audio, "wb")
    log = sys.stderr if a.audio == "-" else sys.stdout      # con l'audio su stdout i messaggi vanno su stderr

    def show_text(t):
        print("[DLS] %s" % t, file=log, flush=True)

    def show_image(name, size, path):
        print("[SLIDE] %s (%d byte)%s" % (name, size, (" -> " + path) if path else ""), file=log, flush=True)

    pad = PadDecoder(a.slides or None, show_text, show_image) if a.subch is not None else None
    faad = None
    if a.subch is not None and a.decoder != "ffmpeg":
        lib, where = FaadDecoder.find(a.faad_lib or None)
        if lib is not None:
            faad = FaadDecoder(lib)
            print("[DAB] decoder FAAD2: %s (uscita WAV)" % where, file=log)
        elif a.decoder == "faad":
            print("[DAB] libfaad non trovata: metti libfaad-2.dll accanto a dab_engine.py", file=log)
            return
        else:
            print("[DAB] libfaad non trovata: uscita LOAS per ffmpeg (HE-AAC non supportato da ffmpeg)", file=log)
    rx = DabReceiver(pid, dest, a.eti or None, a.subch, afh, pad, faad)
    t0 = time.time()
    try:
        if a.file:
            with open(a.file, "rb") as fh:
                while True:
                    chunk = fh.read(TS * 5000)
                    if not chunk:
                        break
                    for i in range(0, len(chunk) - TS + 1, TS):
                        rx.feed_ts(chunk[i:i + TS])
        elif a.source.lower().startswith("tcp://"):
            # Sorgente TCP: flusso TS grezzo dal server TCP del Signal Analyzer (come faceva "nc ip porta" in WSL)
            host, port = a.source[6:].split("?")[0].lstrip("@").rsplit(":", 1)
            sock = socket.create_connection((host, int(port)), timeout=5)
            sock.settimeout(0.5)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 16 * 1024 * 1024)
            except OSError:
                pass
            print("[DAB] collegato al server TCP %s:%s %s..." % (host, port, ("per %.0f s" % a.seconds) if a.seconds > 0
                                                                 else "fino a Ctrl+C"), file=sys.stderr, flush=True)
            buf = b""
            riallineamenti = 0
            while a.seconds <= 0 or time.time() - t0 < a.seconds:
                try:
                    d = sock.recv(256 * 1024)
                except socket.timeout:
                    continue
                if not d:
                    print("[DAB] il server TCP ha chiuso la connessione", file=sys.stderr, flush=True)
                    break
                buf += d
                n = len(buf)
                i = 0
                while i + TS <= n:
                    if buf[i] != 0x47 or (i + 2 * TS <= n and buf[i + TS] != 0x47):
                        # TCP non ha confini di pacchetto: si cerca di nuovo il sync 0x47 (confermato dal pacchetto dopo)
                        j = i + 1
                        while j + TS <= n and not (buf[j] == 0x47 and (j + 2 * TS > n or buf[j + TS] == 0x47)):
                            j += 1
                        riallineamenti += 1
                        i = j
                        continue
                    rx.feed_ts(buf[i:i + TS])
                    i += TS
                buf = buf[i:]
                if afh is not None:
                    afh.flush()                           # verso ffplay subito, senza aspettare il buffer
            sock.close()
            if riallineamenti:
                print("[DAB] TCP: riallineamenti sul sync 0x47: %d" % riallineamenti, file=sys.stderr, flush=True)
        else:
            host, port = mp.parse_source(a.source)
            sock = mp._open_socket(host, port, None)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 16 * 1024 * 1024)
            except OSError:
                pass
            print("[DAB] in ascolto su %s:%d %s..." % (host, port, ("per %.0f s" % a.seconds) if a.seconds > 0
                                                         else "fino a Ctrl+C"), file=sys.stderr)
            while a.seconds <= 0 or time.time() - t0 < a.seconds:
                try:
                    d, _ = sock.recvfrom(65535)
                except socket.timeout:
                    continue
                for pkt in mp.ts_from_datagram(d):
                    rx.feed_ts(pkt)
                if afh is not None:
                    afh.flush()                           # verso ffplay subito, senza aspettare il buffer
    except (KeyboardInterrupt, BrokenPipeError):          # Ctrl+C oppure ffplay chiuso
        pass
    finally:
        rx.close()
        if afh is not None and a.audio != "-":
            afh.close()
    print("[DAB] PID MPE: %s, flussi EDI: %d, tempo %.1f s" % (
        ", ".join("0x%04X" % x for x in sorted(rx.mpe_pids)) or "-", len(rx.edi), time.time() - t0), file=log)
    if a.eti:
        print("[DAB] frame ETI-NI salvati: %d in %s" % (rx.eti_written, a.eti), file=log)
    if rx.audio is not None:
        st = rx.audio.stats
        print("[DAB] audio subch %d: %s | superframe %d, AU %d, AU con CRC errato %d, scarti di sincronismo %d, %d byte" % (
            a.subch, rx.audio.info or "?", st["superframes"], st["au"], st["au_crc"], st["sync_skip"],
            rx.audio_bytes), file=log)
        if faad is not None and faad.errors:
            print("[DAB] errori FAAD2: %s" % dict(faad.errors), file=log)
        if pad is not None:
            ps = pad.stats
            print("[DAB] PAD: testi DLS %d (CRC errati %d), gruppi MOT %d (CRC errati %d), immagini %d" % (
                ps["dls_seg"], ps["dls_crc"], ps["mot_groups"], ps["mot_crc"], ps["mot_objects"]), file=log)
    if a.list or not (a.eti or a.audio):
        print(rx.report(), file=log)


if __name__ == "__main__":
    main()
