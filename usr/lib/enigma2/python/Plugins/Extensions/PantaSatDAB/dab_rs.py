# -*- coding: utf-8 -*-
"""
dab_rs.py - Correzione d'errore Reed-Solomon per il DAB.

  - DAB+ (ETSI TS 102 563): RS(120,110) accorciato da RS(255,245), GF(2^8) con polinomio 0x11D,
    radici del generatore alfa^0..alfa^9. Interallacciamento virtuale: la parola i del superframe
    e' formata dai byte i, i+s, i+2s, ... (s = byte del sottocanale ogni 24 ms / 24).
  - ETI-NA (ETS 300 799, G.704): RS(240,235) o RS(240,226) accorciati da RS(255,...), polinomio 0x187,
    prima radice alfa^120 (come na2ni con FEC).

Scritto da noi; decodifica classica: sindromi -> Berlekamp-Massey -> Chien -> Forney.
Le parole senza errori (il caso normale) costano solo il calcolo delle sindromi.
"""


class ReedSolomon(object):
    def __init__(self, nroots, gfpoly=0x11D, fcr=0, prim=1, n=255):
        self.nroots = nroots
        self.fcr = fcr
        self.prim = prim
        self.n = n                                        # lunghezza della parola (accorciata)
        self.exp = [0] * 512
        self.log = [0] * 256
        x = 1
        for i in range(255):                              # tabelle del campo GF(2^8)
            self.exp[i] = x
            self.log[x] = i
            x <<= 1
            if x & 0x100:
                x ^= gfpoly
        for i in range(255, 512):
            self.exp[i] = self.exp[i - 255]
        # radici del generatore: alfa^((fcr + j) * prim), j = 0..nroots-1
        self.radici_log = [((fcr + j) * prim) % 255 for j in range(nroots)]

    def _mul(self, a, b):
        if a == 0 or b == 0:
            return 0
        return self.exp[self.log[a] + self.log[b]]

    def sindromi(self, cw):
        """cw: parola di n byte (dati + parita'). Restituisce la lista delle sindromi (tutte 0 = nessun errore)."""
        exp, log = self.exp, self.log
        out = []
        for rl in self.radici_log:
            s = 0
            for c in cw:                                  # Horner: s = s * alfa^r + c
                if s:
                    s = exp[log[s] + rl] ^ c
                else:
                    s = c
            out.append(s)
        return out

    def correggi(self, cw):
        """Corregge la parola (bytearray, modificata sul posto).
        Restituisce il numero di byte corretti (0 = nessun errore) oppure -1 se non correggibile."""
        S = self.sindromi(cw)
        if not any(S):
            return 0
        exp, log, n = self.exp, self.log, self.n
        # Berlekamp-Massey: polinomio localizzatore degli errori (Lambda)
        L = [1] + [0] * self.nroots
        B = [1] + [0] * self.nroots
        el = 0
        for r in range(self.nroots):
            d = S[r]
            for i in range(1, el + 1):
                d ^= self._mul(L[i], S[r - i])
            B = [0] + B[:-1]                              # B = x * B
            if d:
                T = [L[i] ^ self._mul(d, B[i]) for i in range(len(L))]
                if 2 * el <= r:
                    el = r + 1 - el
                    inv_d = exp[255 - log[d]]
                    B = [self._mul(inv_d, v) for v in L]
                L = T
        grado = max(i for i, v in enumerate(L) if v)
        if grado != el or el == 0 or 2 * el > self.nroots:
            return -1
        # Chien: posizioni degli errori (posizione p = indice dal fondo della parola)
        pos = []
        for p in range(n):
            # Lambda(alfa^(-p*prim)) == 0 ?
            xinv = (-p * self.prim) % 255
            v = 0
            for i, li in enumerate(L):
                if li:
                    v ^= exp[(log[li] + xinv * i) % 255]
            if v == 0:
                pos.append(p)
        if len(pos) != el:
            return -1                                     # troppi errori
        # Omega = S(x) * Lambda(x) mod x^nroots
        Om = [0] * self.nroots
        for i in range(self.nroots):
            v = 0
            for j in range(min(i, el) + 1):
                v ^= self._mul(S[i - j], L[j])
            Om[i] = v
        # Forney (con fcr generico): e = X^(1-fcr) * Omega(X^-1) / Lambda'(X^-1)
        for p in pos:
            Xl = (p * self.prim) % 255                    # log di X = alfa^(p*prim)
            Xinv = (255 - Xl) % 255
            num = 0
            for i, o in enumerate(Om):
                if o:
                    num ^= exp[(log[o] + Xinv * i) % 255]
            den = 0
            for i in range(1, len(L), 2):                 # derivata formale: solo i termini dispari
                if L[i]:
                    den ^= exp[(log[L[i]] + Xinv * (i - 1)) % 255]
            if den == 0:
                return -1
            e = exp[(log[num] - log[den] + Xl * (1 - self.fcr)) % 255] if num else 0
            cw[n - 1 - p] ^= e
        if any(self.sindromi(cw)):
            return -1
        return len(pos)

    def codifica(self, dati):
        """Solo per le prove: dati (n - nroots byte) -> parola completa con la parita'."""
        g = [1]
        for rl in self.radici_log:                        # generatore = prod (x - alfa^r)
            g2 = [0] * (len(g) + 1)
            for i, c in enumerate(g):
                g2[i] ^= c
                g2[i + 1] ^= self._mul(c, self.exp[rl])
            g = g2
        rem = [0] * self.nroots
        for c in dati:
            f = c ^ rem[0]
            rem = rem[1:] + [0]
            if f:
                for i in range(self.nroots):
                    rem[i] ^= self._mul(f, g[i + 1])
        return bytearray(dati) + bytearray(rem)


_RS_DABPLUS = None


def correggi_superframe(sf):
    """Superframe DAB+ (5 blocchi da 24 ms, 120*s byte) -> (bytearray corretto, byte corretti, parole non correggibili)."""
    global _RS_DABPLUS
    if _RS_DABPLUS is None:
        _RS_DABPLUS = ReedSolomon(10, 0x11D, 0, 1, 120)
    rs = _RS_DABPLUS
    s = len(sf) // 120
    buf = bytearray(sf[:120 * s])
    corretti = 0
    rotte = 0
    for i in range(s):                                    # parola i: byte i, i+s, i+2s, ...
        cw = buf[i::s]
        if not any(rs.sindromi(cw)):
            continue
        r = rs.correggi(cw)
        if r < 0:
            rotte += 1
            continue
        buf[i::s] = cw
        corretti += r
    return buf, corretti, rotte
