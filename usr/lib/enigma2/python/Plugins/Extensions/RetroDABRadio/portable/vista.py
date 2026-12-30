# -*- coding: utf-8 -*-
from ..i18n import tr
# PantaSat DAB - grafica delle schermate (sulla falsariga di PantaSat SDR Radio)
# - schermata del plugin: elenco a sinistra, ascolto a destra (immagine o logo, nome, info, testo, barre)
# - finestra passiva per l'ascolto dalla lista canali: riquadro centrale con le stesse informazioni
# Le barre: vere (livelli dal motore) quando il plugin decodifica lui con FAAD2;
# altrimenti barre di "attivita'" che si muovono finche' arrivano dati audio e si fermano se il flusso si interrompe.

import os
import random
import time

from enigma import eTimer, ePoint, eSize, getDesktop

QUI = os.path.dirname(os.path.abspath(__file__))

try:
    _W = getDesktop(0).size().width()
except Exception:
    _W = 1280
_F = 2.0 if _W >= 2560 else (1.5 if _W >= 1920 else 1.0)

LOGO = os.path.join(QUI, "logo_fhd.png" if _F > 1 and os.path.exists(os.path.join(QUI, "logo_fhd.png")) else "logo.png")


def s(v):
    return int(v * _F)


def P(x, y):
    return "%d,%d" % (s(x), s(y))


BG = "#00081018"
PANEL = "#00122230"
ACCENT = "#003c9cff"     # blu "satellite" (l'SDR usa il verde acqua)
AMBER = "#00ffb030"
TEXT = "#00e8eef2"
DIM = "#00809aa8"
NBAR = 16


def _lbl(name, x, y, w, h, size, color, extra="", bg=PANEL):
    return ('<widget name="%s" position="%s" size="%s" font="Regular;%d" foregroundColor="%s" '
            'backgroundColor="%s" transparent="1" zPosition="1" %s />\n'
            % (name, P(x, y), P(w, h), s(size), color, bg, extra))


def _barre(x, step, w, base, color_hi_from=13):
    return "".join('<widget name="vu%d" position="%s" size="%s" backgroundColor="%s" zPosition="1" />\n'
                   % (k, P(x + k * step, base - 2), P(w, 2), (AMBER if k >= color_hi_from else ACCENT))
                   for k in range(NBAR))


def _cornice(x, y, w, h):
    # bordo blu di 2 px, fondo scuro dentro, immagine sopra
    return ('<eLabel position="%s" size="%s" backgroundColor="%s" zPosition="1" />\n' % (P(x - 2, y - 2), P(w + 4, h + 4), ACCENT)
            + '<eLabel position="%s" size="%s" backgroundColor="%s" zPosition="2" />\n' % (P(x, y), P(w, h), PANEL)
            + '<widget name="slide" position="%s" size="%s" zPosition="3" alphatest="on" />\n' % (P(x, y), P(w, h)))


# ------------------------------------------------------------------ schermata del plugin
PIC_X, PIC_Y, PIC_W, PIC_H = 622, 208, 400, 300
MAIN_VU = dict(x=1040, step=12, w=9, base=506, h=150)
SLIDE_W, SLIDE_H = s(PIC_W), s(PIC_H)


def _tasto(x, colore, nome):
    return ('<eLabel position="%s" size="%s" backgroundColor="%s" zPosition="1" />\n' % (P(x, 662), P(6, 30), colore)
            + _lbl(nome, x + 16, 662, 240, 30, 22, TEXT, 'valign="center"', BG))


SKIN_MAIN = ('<screen name="PantaSatDAB" position="0,0" size="%s" flags="wfNoBorder" backgroundColor="%s" title="PantaSat DAB">\n'
             % (P(1280, 720), BG)
             + '<eLabel position="%s" size="%s" backgroundColor="%s" />\n' % (P(40, 30), P(6, 62), ACCENT)
             + _lbl("titolo", 58, 26, 700, 40, 30, ACCENT, "", BG)
             + _lbl("sottotitolo", 58, 66, 900, 28, 18, DIM, "", BG)
             + '<eLabel position="%s" size="%s" backgroundColor="%s" />\n' % (P(40, 110), P(540, 486), PANEL)
             + ('<widget name="list" position="%s" size="%s" font="Regular;%d" itemHeight="%d" foregroundColor="%s" '
                'backgroundColor="%s" foregroundColorSelected="#00ffffff" backgroundColorSelected="%s" '
                'scrollbarMode="showOnDemand" zPosition="1" />\n' % (P(48, 118), P(524, 470), s(22), s(34), TEXT, PANEL, ACCENT))
             + '<eLabel position="%s" size="%s" backgroundColor="%s" />\n' % (P(600, 110), P(640, 486), PANEL)
             + _lbl("name", 622, 120, 600, 44, 30, AMBER, 'valign="center"')
             + _lbl("where", 622, 168, 600, 30, 18, DIM)
             + _cornice(PIC_X, PIC_Y, PIC_W, PIC_H)
             + _lbl("info", 1040, 208, 190, 140, 17, TEXT, 'valign="top"')
             + _barre(**dict((k, MAIN_VU[k]) for k in ("x", "step", "w", "base")))
             + _lbl("text", 622, 518, 610, 74, 22, TEXT, 'valign="top"')
             + '<eLabel position="%s" size="%s" backgroundColor="%s" />\n' % (P(40, 606), P(1200, 3), ACCENT)
             + _lbl("status", 40, 614, 1200, 34, 20, DIM, 'valign="center"', BG)
             + _tasto(40, "#00c02838", "key_red") + _tasto(340, "#0030a040", "key_green")
             + _tasto(640, "#00d0b020", "key_yellow") + _tasto(940, "#003060d0", "key_blue")
             + '</screen>')


# ------------------------------------------------------------------ finestra della lista canali
X0, Y0 = 160, 120
WIN_PIC_W, WIN_PIC_H = 400, 300
WIN_VU = dict(x=X0 + 440, step=30, w=22, base=Y0 + 400, h=90)
WIN_SLIDE_W, WIN_SLIDE_H = s(WIN_PIC_W), s(WIN_PIC_H)

SKIN_FINESTRA = ('<screen name="PantaSatDABRadio" position="0,0" size="%s" flags="wfNoBorder" backgroundColor="#ff000000">\n'
                 % P(1280, 720)
                 + '<eLabel position="%s" size="%s" backgroundColor="%s" />\n' % (P(X0, Y0), P(960, 420), PANEL)
                 + '<eLabel position="%s" size="%s" backgroundColor="%s" />\n' % (P(X0, Y0), P(6, 420), ACCENT)
                 + _cornice(X0 + 20, Y0 + 60, WIN_PIC_W, WIN_PIC_H)
                 + _lbl("band", X0 + 20, Y0 + 14, 600, 36, 24, ACCENT)
                 + _lbl("name", X0 + 440, Y0 + 56, 500, 50, 34, AMBER, 'valign="center"')
                 + _lbl("where", X0 + 440, Y0 + 110, 500, 56, 20, DIM, 'valign="top"')
                 + _lbl("text", X0 + 440, Y0 + 172, 500, 128, 24, TEXT, 'valign="top"')
                 + _barre(**dict((k, WIN_VU[k]) for k in ("x", "step", "w", "base")))
                 + '</screen>')


# ------------------------------------------------------------------ barre
class Barre(object):
    """16 barre (widget vu0..vu15 della schermata). vu(): livelli veri 0-100 dal motore (FAAD2).
    dati(n): contatore dei byte audio del motore; se cresce, barre di attivita'. tick() ogni 120 ms."""

    def __init__(self, screen, geo):
        self.sc = screen
        self.g = geo
        self.mostrate = [0] * NBAR
        self.veri = None
        self.t_veri = 0.0
        self.ultimo_n = None
        self.t_dati = 0.0
        self.finto = [40] * NBAR
        self.timer = eTimer()
        self.timer.callback.append(self.tick)

    def avvia(self):
        self.timer.start(120, False)

    def ferma(self):
        self.timer.stop()
        self.azzera()

    def azzera(self):
        self.veri, self.ultimo_n, self.t_dati, self.t_veri = None, None, 0.0, 0.0
        self.disegna([0] * NBAR)

    def vu(self, livelli):
        if livelli and len(livelli) == NBAR:
            self.veri = livelli
            self.t_veri = time.time()

    def dati(self, n):
        # byte audio passati al lettore: se aumentano, la radio e' viva
        if n is None:
            return
        if self.ultimo_n is not None and n > self.ultimo_n:
            self.t_dati = time.time()
        self.ultimo_n = n

    def tick(self):
        ora = time.time()
        if self.veri is not None and ora - self.t_veri < 0.6:
            self.disegna(self.veri)
        elif ora - self.t_dati < 2.5:
            # attivita': ogni barra cammina a caso tra 20 e 85
            self.finto = [max(20, min(85, v + random.randint(-18, 18))) for v in self.finto]
            self.disegna(self.finto)
        else:
            self.disegna([0] * NBAR)

    def disegna(self, lv):
        g = self.g
        for k in range(NBAR):
            target = lv[k] if k < len(lv) else 0
            cur = self.mostrate[k]
            new = target if target > cur else max(0, cur - 8)
            if new == cur:
                continue
            self.mostrate[k] = new
            h = max(2, s(g["h"]) * new // 100)
            try:
                w = self.sc["vu%d" % k].instance
                w.resize(eSize(s(g["w"]), h))
                w.move(ePoint(s(g["x"] + k * g["step"]), s(g["base"]) - h))
            except Exception:
                pass


def dove(file_json, e, s_):
    """Riga "dove": satellite e frequenza (dal nome del JSON), ensemble, tipo e kbps."""
    parti = []
    base = os.path.splitext(os.path.basename(str(file_json or "")))[0]
    if base:
        parti.append(base.replace("_", "  "))
    if e and e.get("label") and e.get("dest") != "ip-radio":
        parti.append(e.get("label"))
    tipo = (s_ or {}).get("kind") or ""
    if e and e.get("dest") == "ip-radio":
        tipo = tr("MPE radio")
    if (s_ or {}).get("kbps"):
        tipo = ("%s %s kbps" % (tipo, s_["kbps"])).strip()
    if tipo:
        parti.append(tipo)
    return "  -  ".join(parti)
