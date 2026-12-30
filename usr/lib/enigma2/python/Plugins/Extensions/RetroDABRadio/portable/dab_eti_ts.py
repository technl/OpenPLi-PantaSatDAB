# -*- coding: utf-8 -*-
"""
dab_eti_ts.py - DAB da satellite in formato ETI dentro un PID del TS (senza MPE/IP/EDI).

Due formati, come nei preset del DAB Studio:
  - "na": ETI-NA (G.704) a 2048 kbit/s nel PID, con uno scostamento fisso in ogni pacchetto
          (preset "ts2na -p PID -s 12 | na2ni"). Si cerca la sincronia E1 bit per bit, poi blocchi,
          superblocchi e multitrama (24 ms), si deinterallaccia e si ricostruisce il frame ETI-NI.
  - "ni": ETI-NI (V.11) nel PID, un frame per ogni pacchetto con inizio (preset "tsniv2ni PID").

Scritto dalle norme ETSI (ETS 300 799, ETI). Gli strumenti eti-tools (ts2na/na2ni) e tsniv2ni sono
serviti solo come riferimento per il formato dei feed satellitari.
L'uscita e' sempre un frame ETI-NI da 6144 byte, lo stesso che il motore ricava dall'EDI.
Correzione Reed-Solomon dell'ETI-NA (RS(240,235) / RS(240,226)): solo quando il CRC del frame ETI segnala
un errore, cosi' con un buon segnale non costa nulla (dab_rs.py).
"""

import collections
import operator

try:
    import dab_engine as de                               # CRC (stessa cartella)
except ImportError:                                       # pragma: no cover
    de = None

ETI_LEN = 6144
TS_LEN = 188                                              # pacchetto TS
E1 = 32                                                   # byte per trama E1 (2048 kbit/s, 125 us)
FR_BLOCK = 8                                              # trame E1 per blocco
BLK_SB = 8                                                # blocchi per superblocco
SB_MF = 3                                                 # superblocchi per multitrama (24 ms)
FR_MF = FR_BLOCK * BLK_SB * SB_MF                         # 192 trame = 6144 byte
SB_LEN = E1 * FR_BLOCK * BLK_SB                           # 2048 byte
ROWS, COLS = 8, 240                                       # tabella di interallacciamento
FAS, FAS_MASK = 0x1B, 0x7F                                # parola di allineamento E1 (x0011011)
FSYNC = (b"\xff\x07\x3a\xb6", b"\xff\xf8\xc5\x49")       # ERR + FSYNC pari / dispari


def _perm_superblocco():
    """Posizione di ingresso per ogni byte della tabella 8x240 (TS0 e TS16 di ogni trama si saltano)."""
    perm = [0] * (ROWS * COLS)
    ptr = 0
    for col in range(COLS):
        for row in range(ROWS):
            if ptr % 16 == 0:                             # TS0 / TS16: allineamento e gestione
                ptr += 1
            perm[col + row * COLS] = ptr
            ptr += 1
    return perm


def _perm_li(max_read):
    """Byte della tabella deinterallacciata (3 superblocchi) che formano i dati ETI-LI, in ordine.
    Righe 0 e 1 di ogni superblocco: un byte di gestione ogni 30 (si salta)."""
    out = []
    for row in range(ROWS * SB_MF):
        base = row * COLS
        if row % ROWS < 2:
            rp = 0
            while rp < max_read:
                n = 29
                if rp + n > max_read:
                    n = max_read - rp - 1
                rp += 1
                out.extend(range(base + rp, base + rp + n))
                rp += n
        else:
            out.extend(range(base, base + max_read))
    return out


_SB = _perm_superblocco()
_MF = [sb * SB_LEN + i for sb in range(SB_MF) for i in _SB]           # multitrama grezza -> tabella
# permutazione completa: multitrama allineata (6144 byte) -> dati ETI-LI
_LI = {}
for _t, _mr in ((0, 235), (1, 226)):                      # RS(240,235) oppure RS(240,226)
    _LI[_t] = operator.itemgetter(*[_MF[i] for i in _perm_li(_mr)])
_INV = bytes(range(255, -1, -1))                          # inversione dei bit (tabella per translate)
_TAB = operator.itemgetter(*_MF)                          # multitrama allineata -> tabella deinterallacciata
_LIT = dict((_t, operator.itemgetter(*_perm_li(_mr))) for _t, _mr in ((0, 235), (1, 226)))   # tabella -> ETI-LI
_RS = {}                                                  # tipo -> ReedSolomon (creato al primo errore)


def _rs(tipo):
    if tipo not in _RS:
        import dab_rs
        _RS[tipo] = dab_rs.ReedSolomon(5 if tipo == 0 else 14, 0x187, 120, 1, COLS)
    return _RS[tipo]


def _frame_ok(fr):
    """CRC dell'intestazione e del MST (dati) del frame ETI-NI."""
    if de is None:
        return True
    nst = fr[5] & 0x7F
    c = 8 + 4 * nst
    if c + 4 > len(fr) or not de.crc_ok(fr[4:c + 4]):
        return False
    fl = ((fr[6] & 7) << 8) | fr[7]                       # parole da 4 byte in STC + EOH + MST
    fine = 8 + 4 * fl
    if fine + 2 > len(fr) or fine < c + 4:
        return False
    return de.crc16(fr[c + 4:fine]) == int.from_bytes(fr[fine:fine + 2], "big")


def _gestione(b):
    """Byte di gestione (TS1 della prima trama di un blocco) -> (superblocco, blocco)."""
    return (b >> 3) & 3, (b >> 5) & 7


def _header_ok(fr):
    """CRC dell'intestazione ETI (da FC fino a MNSC)."""
    if de is None:
        return True
    nst = fr[5] & 0x7F
    c = 8 + 4 * nst
    return c + 4 <= len(fr) and de.crc_ok(fr[4:c + 4])


class EtiNaDecoder(object):
    """Byte del PID (gia' senza scostamento) -> frame ETI-NI."""

    def __init__(self):
        self.raw = bytearray()                            # byte grezzi, non ancora allineati
        self.al = bytearray()                             # byte allineati alla trama E1
        self.bit = None                                   # posizione del bit di sincronia (0..7)
        self.inv = False
        self.locked = False                               # allineati alla multitrama
        self.even = 0
        self.stats = collections.Counter()

    # -- 1) sincronia E1 bit per bit -------------------------------------------------
    def _cerca_e1(self):
        buf = self.raw
        if len(buf) < E1 * 2 * 9 + 2:
            return False
        for bit in range(8):
            for pos in range(E1 * 2):
                inv = None
                ok = True
                for k in range(8):                        # 8 trame pari di fila
                    p = pos + k * E1 * 2
                    v = ((buf[p] << bit) | (buf[p + 1] >> (8 - bit))) & 0xFF if bit else buf[p]
                    v &= FAS_MASK
                    if v == FAS:
                        i = False
                    elif v == FAS ^ FAS_MASK:
                        i = True
                    else:
                        ok = False
                        break
                    if inv is None:
                        inv = i
                    elif inv != i:
                        ok = False
                        break
                if ok:
                    self.bit, self.inv = bit, inv
                    del self.raw[:pos]
                    self.stats["e1_sync"] += 1
                    return True
        del self.raw[:len(buf) - E1 * 2 * 9]             # niente: si tiene solo la coda
        return False

    def _allinea(self):
        """Sposta i byte grezzi in self.al, allineati al bit di sincronia."""
        n = len(self.raw) - 1
        if n <= 0:
            return
        if self.bit == 0:
            chunk = bytes(self.raw[:n])
        else:
            x = int.from_bytes(self.raw[:n + 1], "big")
            chunk = ((x >> (8 - self.bit)) & ((1 << (8 * n)) - 1)).to_bytes(n, "big")
        del self.raw[:n]
        if self.inv:
            chunk = chunk.translate(_INV)
        self.al += chunk

    # -- 2) sincronia di multitrama ----------------------------------------------------
    def _cerca_multitrama(self):
        al = self.al
        need = (FR_BLOCK - 1 + FR_BLOCK * (BLK_SB * SB_MF * 2)) * E1 + 2
        if len(al) < need:
            return False
        for j in range(FR_BLOCK):                         # trama di inizio blocco
            for m in range(BLK_SB * SB_MF):               # blocco di inizio multitrama
                ok = True
                for t in range(BLK_SB * SB_MF):
                    b = al[(j + FR_BLOCK * (m + t)) * E1 + 1]
                    if _gestione(b) != (t // BLK_SB, t % BLK_SB):
                        ok = False
                        break
                if ok:
                    del self.al[:(j + FR_BLOCK * m) * E1]
                    self.locked = True
                    self.stats["mf_sync"] += 1
                    return True
        self._perso()                                     # niente: si ricomincia dalla sincronia E1
        return False

    def _perso(self):
        self.stats["resync"] += 1
        self.al = bytearray()
        self.bit = None
        self.locked = False

    # -- 3) multitrama -> frame ETI-NI -------------------------------------------------
    def _multitrama(self, mf):
        giusti = 0                                        # controllo: blocco 0 e 1 di ogni superblocco
        for sb in range(SB_MF):
            for blk in (0, 1):
                if _gestione(mf[sb * SB_LEN + blk * FR_BLOCK * E1 + 1]) == (sb, blk):
                    giusti += 1
        if giusti < 4:                                    # tollerante: qualche byte rovinato lo corregge l'RS
            return None
        tipo = (mf[FR_BLOCK * E1 + 1] >> 1) & 1           # RS(240,235) o RS(240,226)
        li = bytes(_LI[tipo](mf))
        fr = bytearray(FSYNC[self.even] + li)
        fr += b"\x55" * (ETI_LEN - len(fr))
        if not _frame_ok(fr):                             # errore: correzione Reed-Solomon delle 24 righe
            t = bytearray(_TAB(mf))
            rs = _rs(tipo)
            for r in range(ROWS * SB_MF):
                cw = t[r * COLS:(r + 1) * COLS]
                if not any(rs.sindromi(cw)):
                    continue
                n = rs.correggi(cw)
                if n < 0:
                    self.stats["rs_fail"] += 1
                    continue
                t[r * COLS:(r + 1) * COLS] = cw
                self.stats["rs_corr"] += n
            fr = bytearray(FSYNC[self.even] + bytes(_LIT[tipo](t)))
            fr += b"\x55" * (ETI_LEN - len(fr))
        self.even ^= 1
        return bytes(fr)

    def push(self, data, out):
        """data = byte del PID dopo lo scostamento. I frame ETI-NI completi vanno in out."""
        self.raw += data
        if self.bit is None and not self._cerca_e1():
            return
        self._allinea()
        if not self.locked and not self._cerca_multitrama():
            return
        while len(self.al) >= ETI_LEN:
            mf = bytes(self.al[:ETI_LEN])
            fr = self._multitrama(mf)
            if fr is None:                                # sincronia persa
                self.stats["mf_lost"] += 1
                self.locked = False
                self._cerca_multitrama()
                return
            del self.al[:ETI_LEN]
            self.stats["frames"] += 1
            if not _header_ok(fr):
                self.stats["eti_crc"] += 1
                continue
            out.append(fr)


class EtiNiTsDecoder(object):
    """Pacchetti TS di un PID con ETI-NI (V.11): ogni frame comincia in un pacchetto con PUSI."""

    def __init__(self):
        self.buf = None
        self.stats = collections.Counter()

    def _chiudi(self, out):
        b = self.buf
        self.buf = None
        if not b or len(b) < 8:
            return
        fr = bytearray(FSYNC[b[0] & 1] + bytes(b[:ETI_LEN - 4]))   # b[0] = FCT: pari/dispari
        fr += b"\x55" * (ETI_LEN - len(fr))
        self.stats["frames"] += 1
        if not _header_ok(fr):
            self.stats["eti_crc"] += 1
            return
        out.append(bytes(fr))

    def push_ts(self, pkt, out):
        if len(pkt) < 5:
            return
        afc = (pkt[3] >> 4) & 3
        if not afc & 1:
            return                                        # solo campo di adattamento
        start = 4 + (1 + pkt[4] if afc & 2 else 0)
        if start >= 188:
            return
        if pkt[1] & 0x40:                                 # inizio frame (un byte di puntatore)
            self._chiudi(out)
            self.buf = bytearray(pkt[start + 1:])
        elif self.buf is not None:
            self.buf += pkt[start:]
            if len(self.buf) > ETI_LEN:                   # troppo lungo: frame rotto
                self.stats["too_long"] += 1
                self.buf = None


def parse_spec(s):
    """'1062:na:12,1063:na:12,7031:ni' -> {pid: (modo, scostamento)}"""
    out = {}
    for part in (s or "").split(","):
        part = part.strip()
        if not part:
            continue
        f = part.split(":")
        pid = int(f[0], 0)
        modo = (f[1] if len(f) > 1 else "na").lower()
        off = int(f[2]) if len(f) > 2 else (12 if modo == "na" else 0)
        if modo not in ("na", "ni"):
            raise ValueError("modo ETI sconosciuto: %s" % modo)
        out[pid] = (modo, off)
    return out


class EtiSniffer(object):
    """Fiuto automatico dell'ETI dentro i PID del TS, senza preset (niente PID ne' scostamento da sapere prima).

    Ogni PID nuovo si prova una sola volta, per al massimo MAX_PKT pacchetti:
      - ETI-NI (tsniv2ni): pacchetti con PUSI e frame con il CRC dell'intestazione giusto
      - ETI-NA (ts2na):    nessun PUSI, sincronia E1 + multitrama con scostamento 12 oppure 0
    Un PID e' riconosciuto solo con piu' frame ETI con CRC giusto: i falsi allarmi sono praticamente impossibili.
    I PID con PES (video/audio TV) si scartano subito."""

    MAX_PKT = 600
    OFFSETS = (12, 0)
    FRAME_NI = 3                                          # frame buoni per dire "e' ETI-NI"
    FRAME_NA = 2                                          # frame buoni per dire "e' ETI-NA"

    def __init__(self):
        self.prove = {}                                   # pid -> stato della prova
        self.esclusi = set()
        self.trovati = {}                                 # pid -> (modo, scostamento)

    def feed(self, pid, pkt):
        """Un pacchetto TS. Restituisce (modo, scostamento, decoder gia' agganciato) se il PID e' riconosciuto."""
        if pid in self.esclusi or pid in self.trovati:
            return None
        if len(pkt) < 5:
            return None
        afc = (pkt[3] >> 4) & 3
        if not afc & 1:
            return None
        start = 4 + (1 + pkt[4] if afc & 2 else 0)
        if start >= TS_LEN:
            return None
        pusi = pkt[1] & 0x40
        t = self.prove.get(pid)
        if t is None:
            if pusi and pkt[start:start + 3] == b"\x00\x00\x01":
                self.esclusi.add(pid)                     # PES (video/audio TV): non e' ETI
                return None
            t = self.prove[pid] = {"n": 0, "pusi": 0, "ni": EtiNiTsDecoder(), "ni_ok": 0,
                                   "na": dict((o, EtiNaDecoder()) for o in self.OFFSETS),
                                   "na_ok": dict((o, 0) for o in self.OFFSETS)}
        t["n"] += 1
        out = []
        if pusi:
            t["pusi"] += 1
            if pkt[start:start + 3] == b"\x00\x00\x01":
                return self._scarta(pid)
        if t["pusi"]:                                     # con PUSI: solo ETI-NI
            t["ni"].push_ts(pkt, out)
            t["ni_ok"] += len(out)
            if t["ni_ok"] >= self.FRAME_NI:
                return self._trovato(pid, "ni", 0, t["ni"])
        else:                                             # senza PUSI: ETI-NA con i vari scostamenti
            for o, dec in t["na"].items():
                if start + o < TS_LEN:
                    out = []
                    dec.push(pkt[start + o:], out)
                    t["na_ok"][o] += len(out)
                    if t["na_ok"][o] >= self.FRAME_NA:
                        return self._trovato(pid, "na", o, dec)
        if t["n"] >= self.MAX_PKT:
            return self._scarta(pid)
        return None

    def _scarta(self, pid):
        self.esclusi.add(pid)
        self.prove.pop(pid, None)
        return None

    def _trovato(self, pid, modo, off, dec):
        self.trovati[pid] = (modo, off)
        self.prove.pop(pid, None)
        return modo, off, dec
