# -*- coding: utf-8 -*-
"""
dab_service.py - Processo DAB/DAB+ per la GUI (PantaSat DAB Studio, tab "DAB (Python)").

Usa il motore dab_engine.py cosi' com'e' (nessuna modifica) e parla con la GUI a righe JSON,
come flute_receiver.py nel PantaReader:
  - stdout: un evento JSON per riga (ensemble, radio, testo DLS, DL Plus, immagini, statistiche, log)
  - stdin : un comando JSON per riga

Comandi (stdin):
  {"cmd": "play", "dest": "239.132.1.50:5004", "subch": 4, "name": "SWR3", "sid": "D3C3"}
  {"cmd": "stop"}                      ferma solo l'audio, la ricezione continua
  {"cmd": "scan_all", "on": true}      aggiorna tutti gli ensemble anche durante l'ascolto (piu' CPU)
  {"cmd": "list"}                      rimanda subito l'elenco completo
  {"cmd": "quit"}

Eventi (stdout, campo "ev"):
  hello, log, decoder, source, ensembles, playing, audio, dls, dlplus, slide, stats, stopped, error, bye
  I campi "msg" degli eventi "error" sono in inglese (si vedono nella GUI); i "log" sono in italiano.

Prova da riga di comando (poi si scrivono i comandi a mano):
  python dab_service.py --source tcp://192.168.1.16:8080 --slides E:\\Temp\\dab_test\\slides
"""

import argparse
import collections
import json
import os
import queue
import socket
import struct
import subprocess
import sys
import shutil
import threading
import time

_here = os.path.dirname(os.path.abspath(__file__))
if _here not in sys.path:
    sys.path.insert(0, _here)
# [PantaSat] lanciato da solo ma con import "from . import ..." (pacchetti ripreparati da altri):
# mi presento come parte del pacchetto del plugin, cosi' gli import relativi funzionano lo stesso.
# Con gli import normali non cambia nulla.
if __name__ == "__main__" and not __package__:
    import types as _types
    _qui_pkg = os.path.dirname(os.path.abspath(__file__))
    _nome_pkg = "pantasat_pkg"                              # pacchetto "finto": niente __init__.py eseguito
    if _nome_pkg not in sys.modules:
        _m = _types.ModuleType(_nome_pkg)
        _m.__path__ = [_qui_pkg]
        sys.modules[_nome_pkg] = _m
    __package__ = _nome_pkg
import dab_engine as de                                   # noqa: E402  (motore: EDI, FIC, DAB+, PAD)
import mpe_probe as mp                                    # noqa: E402  (socket, IP/UDP)
import dab_eti_ts as et                                   # noqa: E402  (ETI dentro un PID: ETI-NA / ETI-NI)
import dab_rs                                             # noqa: E402  (correzione Reed-Solomon)
import dab_bbframe as bbf                                 # noqa: E402  (BBFrame DVB-S2 + GSE, es. NRK)

VERSION = "1.9.0"
TS = de.TS
FFPLAY_DEFAULT = r"C:\Feed_Scanner_Suite\ffmpeg\bin\ffplay.exe"


def _ffplay_da_cfg():
    """Percorso di ffplay da signal_analyzer.cfg ([PATHS] ffplay_path), come il resto della suite.
    Se manca: percorso standard della suite, altrimenti 'ffplay' dal PATH."""
    cfg = os.path.join(os.path.dirname(_here), "signal_analyzer.cfg")
    try:
        import configparser
        c = configparser.RawConfigParser()
        c.read(cfg, encoding="utf-8")
        v = c.get("PATHS", "ffplay_path", fallback="").strip().strip('"')
        if v and os.path.exists(v):
            return v
    except Exception:
        pass
    return FFPLAY_DEFAULT if os.path.exists(FFPLAY_DEFAULT) else "ffplay"

# Tipi di contenuto DL Plus (ETSI TS 102 980, tabella 2)
DLP_TYPES = {
    1: "ITEM.TITLE", 2: "ITEM.ALBUM", 3: "ITEM.TRACKNUMBER", 4: "ITEM.ARTIST", 5: "ITEM.COMPOSITION",
    6: "ITEM.MOVEMENT", 7: "ITEM.CONDUCTOR", 8: "ITEM.COMPOSER", 9: "ITEM.BAND", 10: "ITEM.COMMENT",
    11: "ITEM.GENRE", 12: "INFO.NEWS", 13: "INFO.NEWS.LOCAL", 14: "INFO.STOCKMARKET", 15: "INFO.SPORT",
    16: "INFO.LOTTERY", 17: "INFO.HOROSCOPE", 18: "INFO.DAILY_DIVERSION", 19: "INFO.HEALTH", 20: "INFO.EVENT",
    21: "INFO.SCENE", 22: "INFO.CINEMA", 23: "INFO.STUPIDITY_MACHINE", 24: "INFO.DATE_TIME", 25: "INFO.WEATHER",
    26: "INFO.TRAFFIC", 27: "INFO.ALARM", 28: "INFO.ADVERTISEMENT", 29: "INFO.URL", 30: "INFO.OTHER",
    31: "STATIONNAME.SHORT", 32: "STATIONNAME.LONG", 33: "PROGRAMME.NOW", 34: "PROGRAMME.NEXT",
    35: "PROGRAMME.PART", 36: "PROGRAMME.HOST", 37: "PROGRAMME.EDITORIAL_STAFF", 38: "PROGRAMME.FREQUENCY",
    39: "PROGRAMME.HOMEPAGE", 40: "PROGRAMME.SUBCHANNEL", 41: "PHONE.HOTLINE", 42: "PHONE.STUDIO",
    43: "PHONE.OTHER", 44: "SMS.STUDIO", 45: "SMS.OTHER", 46: "EMAIL.HOTLINE", 47: "EMAIL.STUDIO",
    48: "EMAIL.OTHER", 49: "MMS.OTHER", 50: "CHAT", 51: "CHAT.CENTER", 52: "VOTE.QUESTION", 53: "VOTE.CENTRE",
    56: "PRIVATE.1", 57: "PRIVATE.2", 58: "PRIVATE.3", 59: "DESCRIPTOR.PLACE", 60: "DESCRIPTOR.APPOINTMENT",
    61: "DESCRIPTOR.IDENTIFIER", 62: "DESCRIPTOR.PURCHASE", 63: "DESCRIPTOR.GET_DATA",
}


# ----------------------------------------------------------------------------
# Uscita JSON verso la GUI (una riga per evento, UTF-8, sempre con flush)
# ----------------------------------------------------------------------------

class Uscita(object):
    def __init__(self):
        self.lock = threading.Lock()
        self.out = sys.stdout.buffer

    def ev(self, nome, **campi):
        d = {"ev": nome, "t": round(time.time(), 3)}
        d.update(campi)
        riga = (json.dumps(d, ensure_ascii=False) + "\n").encode("utf-8")
        with self.lock:
            try:
                self.out.write(riga)
                self.out.flush()
            except (OSError, ValueError):                 # GUI chiusa: non c'e' piu' nessuno che legge
                pass

    def log(self, msg):
        self.ev("log", msg=msg)


# ----------------------------------------------------------------------------
# PAD con DL Plus: il motore gestisce gia' testo DLS e immagini, qui si aggiungono i tag DL Plus
# ----------------------------------------------------------------------------

class PadConDlPlus(de.PadDecoder):
    def __init__(self, slides_dir, on_text, on_image, on_dlplus):
        de.PadDecoder.__init__(self, slides_dir, self._testo_completo, on_image)
        self.on_text_gui = on_text
        self.on_dlplus = on_dlplus
        self.dlp_last = None
        self.xpad_sizes = collections.deque(maxlen=8)     # dimensioni X-PAD dai blocchi con CI (ultimi 8)
        self.text_toggle = None                           # toggle del testo DLS completo attuale
        self.dlp_attesa = None                            # (toggle, campo) di un DL Plus arrivato prima del testo

    def _testo_completo(self, t):
        """Il motore ha finito un testo DLS: si ricorda il suo toggle e si applica un DL Plus in attesa."""
        self.text_toggle = self.dls_toggle
        if self.on_text_gui:
            self.on_text_gui(t)
        if self.dlp_attesa is not None and self.dlp_attesa[0] == self.text_toggle:
            f = self.dlp_attesa[1]
            self.dlp_attesa = None
            self._dlplus(f, self.text_toggle)

    def push(self, f):
        """X-PAD variabile senza lista CI: continua l'ultima applicazione per tutta la dimensione dell'X-PAD.

        Il motore usava la somma dei sotto-campi del blocco con CI precedente, ma la dimensione vera
        dell'X-PAD puo' essere piu' grande (es. RTL: CI da 76 byte in un X-PAD da 80) e cosi' i gruppi MOT
        dello slideshow restavano incompleti. Prendere tutto il PAD non va bene lo stesso: alcuni encoder
        (es. Virgin, R101) aggiungono un byte di riempimento in coda. La dimensione dell'X-PAD si ricava
        quindi dai blocchi con CI (sotto-campi + byte CI + fine lista) e si tiene il massimo recente."""
        n = len(f)
        if n >= 3:
            l1, l0 = f[n - 2], f[n - 1]
            if not (l1 >> 6) and ((l1 >> 4) & 3) == 2:   # X-PAD di lunghezza variabile
                xb = f[:n - 2][::-1]                      # l'X-PAD sta prima dell'F-PAD, al contrario
                if l0 & 0x02:                             # con lista CI: se ne ricava la dimensione
                    tot = 0
                    k = 0
                    for k in range(4):
                        if k >= len(xb):
                            break
                        b = xb[k]
                        if b & 31 == 0:                   # fine lista (occupa un byte)
                            tot += 1
                            break
                        tot += 1 + de._XPAD_LEN[b >> 5]
                    if tot:
                        self.xpad_sizes.append(min(tot, len(xb)))
                    de.PadDecoder.push(self, f)
                    return
                if self.last_app:                         # senza CI: continuazione
                    size = max(self.xpad_sizes) if self.xpad_sizes else len(xb)
                    app = self._cont()
                    self._sub(app, bytes(xb[:min(size, len(xb))]))
                    self.last_app = app
                return
        de.PadDecoder.push(self, f)

    def _try_dls(self):
        b = self.dls_buf
        if len(b) >= 2 and (b[0] & 0x10) and (b[0] & 0x0F) == 2:   # segmento di comando 0010 = DL Plus
            need = 2 + (b[1] & 0x0F) + 1 + 2
            if len(b) < need:
                return
            g = bytes(b[:need])
            self.dls_buf = bytearray()
            if not de.crc_ok(g):
                self.stats["dls_crc"] += 1
                return
            self.stats["dlplus"] += 1
            self._dlplus(g[2:-2], g[1] >> 7)             # link bit = toggle del testo a cui si riferisce
            return
        de.PadDecoder._try_dls(self)                      # testo normale e altri comandi: motore

    def _dlplus(self, f, toggle):
        if len(f) < 1 or (f[0] >> 4) != 0:                # CId 0 = comando "tag DL Plus"
            return
        if toggle != self.text_toggle:                    # il testo a cui si riferisce non e' ancora arrivato
            self.dlp_attesa = (toggle, f)
            return
        it, ir, nt = (f[0] >> 3) & 1, (f[0] >> 2) & 1, (f[0] & 3) + 1
        tags = []
        for k in range(nt):
            p = 1 + 3 * k
            if p + 3 > len(f):
                break
            ct, start, ln = f[p] & 0x7F, f[p + 1] & 0x7F, (f[p + 2] & 0x7F) + 1
            if ct == 0:                                   # DUMMY: nessun contenuto
                continue
            testo = self.text[start:start + ln].strip() if self.text else ""
            if not testo:                                 # tag fuori dal testo: si scarta
                continue
            tags.append({"type": DLP_TYPES.get(ct, "TYPE_%d" % ct), "code": ct, "text": testo})
        firma = (it, ir, tuple((t["code"], t["text"]) for t in tags))
        if firma == self.dlp_last:                        # stesso contenuto ripetuto: non si rimanda
            return
        self.dlp_last = firma
        if self.on_dlplus:
            self.on_dlplus(tags, it, ir)


class DabPlusAudioRS(de.DabPlusAudio):
    """DAB+ con correzione Reed-Solomon RS(120,110) di ogni superframe (TS 102 563).
    Se il controllo Fire fallisce quando eravamo agganciati, si prova prima a correggere."""

    def __init__(self, pad=None, faad=None):
        de.DabPlusAudio.__init__(self, pad, faad)
        self.agganciato = False

    def push(self, block):
        self.frames.append(bytes(block))
        if len(self.frames) < 5:
            return b""
        sf = b"".join(self.frames[:5])
        corretto = None
        ok = de.fire_ok(sf)
        if not ok and self.agganciato:                    # era in sincronia: forse sono solo errori
            corretto = dab_rs.correggi_superframe(sf)
            ok = de.fire_ok(bytes(corretto[0]))
        if not ok:
            self.frames.pop(0)
            self.stats["sync_skip"] += 1
            self.agganciato = False
            return b""
        if corretto is None:
            corretto = dab_rs.correggi_superframe(sf)
        buf, n, rotte = corretto
        self.stats["rs_corr"] += n
        self.stats["rs_fail"] += rotte
        self.frames = []
        self.agganciato = True
        return self._superframe(bytes(buf))


class Mp2Audio(object):
    """Sottocanale DAB classico: frame MPEG-1/2 Layer II. L'audio va a ffplay cosi' com'e';
    dalla coda di ogni frame si prende il PAD (testo DLS, DL Plus, immagini) per lo stesso decodificatore del DAB+.
    Fine del frame: [... audio][X-PAD][ScF-CRC 2 o 4 byte][F-PAD 2 byte]."""

    BR1 = (0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384)   # MPEG-1 Layer II, kbit/s
    BR2 = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)        # MPEG-2 (24/48 kHz) Layer II

    def __init__(self, pad=None):
        self.pad = pad
        self.buf = bytearray()
        self.stats = collections.Counter()
        self.info = None
        self.pcm_sr = self.pcm_ch = 0                     # (per compatibilita' con DabPlusAudio)

    def push(self, block):
        """Byte del sottocanale di un frame ETI -> frame MP2 completi (per ffplay)."""
        self.buf += block
        out = bytearray()
        while len(self.buf) >= 4:
            b = self.buf
            if b[0] != 0xFF or (b[1] & 0xE6) != 0xE4:     # sincronismo + Layer II
                j = self.buf.find(b"\xff", 1)
                self.stats["sync_skip"] += 1
                del self.buf[:(j if j > 0 else len(self.buf))]
                continue
            mpeg1 = (b[1] >> 3) & 1
            bri, sri, padbit, mode = b[2] >> 4, (b[2] >> 2) & 3, (b[2] >> 1) & 1, b[3] >> 6
            if bri in (0, 15) or sri == 3:                # intestazione non valida
                self.stats["sync_skip"] += 1
                del self.buf[:1]
                continue
            sr = (44100, 48000, 32000)[sri] if mpeg1 else (22050, 24000, 16000)[sri]
            br = (self.BR1 if mpeg1 else self.BR2)[bri]
            fl = 144000 * br // sr + padbit               # lunghezza del frame Layer II
            if len(self.buf) < fl:
                break
            fr = bytes(self.buf[:fl])
            del self.buf[:fl]
            self.stats["au"] += 1
            self.stats["superframes"] += 1
            if self.info is None:
                self.info = "DAB MP2 %s Layer II, %d Hz %s, %d kbit/s" % (
                    "MPEG-1" if mpeg1 else "MPEG-2", sr, ("stereo", "joint stereo", "dual", "mono")[mode], br)
            if self.pad is not None:
                ch = 1 if mode == 3 else 2
                scf = 2 if (sr == 48000 and br // ch < 56) else 4      # ScF-CRC: 2 byte solo a 48 kHz e bitrate basso
                end = fl - 2 - scf
                if end > 0:
                    self.pad.push(fr[max(0, end - 196):end] + fr[-2:])
            out += fr
        return bytes(out)


class SoloPad(de.DabPlusAudio):
    """Sottocanale DAB+ letto solo per il PAD (immagini dello slideshow): niente audio da preparare."""

    @staticmethod
    def _loas(asc, payload):
        return b""


# ----------------------------------------------------------------------------
# Ricevitore: come DabReceiver, ma l'audio esce solo dall'ensemble scelto e la radio si cambia al volo
# ----------------------------------------------------------------------------

def livelli_vu(data, barre=16):
    """Barre che ballano (plugin Enigma2): il blocco PCM S16 diviso in 16 fette di tempo,
    per ognuna il picco (un campione ogni 8: leggero). Valori 0-100."""
    import array
    n = len(data) - (len(data) % 2)
    if n < barre * 16:
        return None
    a = array.array("h")
    a.frombytes(data[:n])
    seg = len(a) // barre
    out = []
    for b in range(barre):
        part = a[b * seg:(b + 1) * seg:8]
        pk = max(abs(min(part)), max(part)) if len(part) else 0
        out.append(int(100 * (pk / 32768.0) ** 0.5))
    return out


class RicevitoreServizio(de.DabReceiver):
    def __init__(self, pid=None):
        de.DabReceiver.__init__(self, pid=pid)
        self.play_key = None                              # (ip, porta) dell'ensemble in ascolto
        self.scan_all = False                             # False: durante l'ascolto gli altri si saltano
        self.audio_err = None
        self.eti = {}                                     # pid -> (modo, scostamento) per l'ETI nel PID
        # raccolta in sottofondo delle immagini di tutte le radio degli ensemble letti
        self.cache_dir = None                             # cartella della cache (None = niente raccolta)
        self.on_slide_bg = None                           # funzione(dst, subch, nome, byte, percorso)
        self.raccolta = {}                                # (dst, subch) -> SoloPad
        # radio IP: AAC (ADTS) in RTP dentro l'MPE, come i preset mpe2aac (una radio per flusso UDP)
        self.ipr = {}                                     # (ip, porta) -> {idx, pid, pkt, byte, t0, info, ok}
        self.ip_nomi = {}                                 # (ip, porta) -> nome dagli annunci SAP/SDP del mux
        self.ipr_idx = {}                                 # indice -> (ip, porta)
        self.eti_dec = {}                                 # pid -> EtiNaDecoder / EtiNiTsDecoder
        self.sniffer = None                               # fiuto automatico dell'ETI (EtiSniffer) o None
        self.bbf = {}                                     # pid pseudo-TS -> BbframeTs (BBFrame + GSE)
        self.on_bbf_trovato = None                        # funzione(pid)
        self.on_eti_trovato = None                        # funzione(pid, modo, scostamento)

    def imposta_eti(self, spec):
        """spec = {pid: (modo, scostamento)}: questi PID portano ETI direttamente (niente MPE/EDI)."""
        self.eti = dict(spec)
        self.eti_dec = dict((pid, et.EtiNaDecoder() if m == "na" else et.EtiNiTsDecoder())
                            for pid, (m, o) in spec.items())

    def feed_ts(self, pkt):
        if pkt[0] == 0x47:
            pid = ((pkt[1] & 0x1F) << 8) | pkt[2]
            if pid in self.eti:
                self._feed_eti(pid, pkt)
                return
            if pid in bbf.PIDS:                           # BBFrame DVB-S2 in pseudo-TS (es. NRK, MIS 171)
                d = self.bbf.get(pid)
                if d is None:
                    d = self.bbf[pid] = bbf.BbframeTs(lambda dg, pid=pid: self.feed_ip(dg, pid))
                    self.mpe_pids.add(pid)                # (cosi' compare tra i PID usati)
                    if self.on_bbf_trovato:
                        self.on_bbf_trovato(pid)
                d.push_ts(pkt)
                return
            if self.sniffer is not None and 0x20 <= pid < 0x1FFF and pid not in self.mpe_pids:
                r = self.sniffer.feed(pid, pkt)           # PID sconosciuto: e' ETI?
                if r is not None:
                    modo, off, dec = r
                    self.eti[pid] = (modo, off)
                    self.eti_dec[pid] = dec               # il decoder del fiuto e' gia' agganciato
                    if self.on_eti_trovato:
                        self.on_eti_trovato(pid, modo, off)
                    return
        de.DabReceiver.feed_ts(self, pkt)

    def _feed_eti(self, pid, pkt):
        dst = ("pid", pid)
        key = ("pid", pid, pid)
        if self.play_key is not None and not self.scan_all and dst != self.play_key and key in self.edi:
            return                                        # ensemble gia' noto e non in ascolto: si risparmia CPU
        modo, off = self.eti[pid]
        dec = self.eti_dec[pid]
        if key not in self.edi:
            self.edi[key] = dec                           # (per le statistiche: dec.stats)
            self.fic[key] = de.FicDecoder()
        out = []
        if modo == "na":
            afc = (pkt[3] >> 4) & 3
            if not afc & 1:
                return
            start = 4 + (1 + pkt[4] if afc & 2 else 0) + off
            if start < TS:
                dec.push(pkt[start:], out)
        else:
            dec.push_ts(pkt, out)
        for fr in out:
            self._frame(key, dst, fr)

    @staticmethod
    def _sap(p):
        """Annuncio SAP (RFC 2974) con SDP -> (ip, porta, nome) oppure None."""
        p = bytes(p)
        if len(p) < 8 or (p[0] >> 5) != 1:
            return None
        pos = 4 + (16 if p[0] & 0x10 else 4) + 4 * p[1]   # origine IPv4/IPv6 + autenticazione
        corpo = p[pos:]
        if not corpo.startswith(b"v=0"):
            z = corpo.find(b"\0")                        # tipo del contenuto (application/sdp)
            corpo = corpo[z + 1:] if z >= 0 else corpo
        nome, ip, porta = "", None, None
        for riga in corpo.decode("utf-8", "replace").replace("\r", "\n").split("\n"):
            riga = riga.strip()
            if riga.startswith("s="):
                nome = riga[2:].strip()
            elif riga.startswith("c=") and ip is None:
                v = riga[2:].split()
                if len(v) >= 3:
                    ip = v[2].split("/")[0]
            elif riga.startswith("m=") and porta is None:
                v = riga[2:].split()
                if len(v) >= 2 and v[1].split("/")[0].isdigit():
                    porta = int(v[1].split("/")[0])
        if not nome or ip is None or porta is None:
            return None
        return ip, porta, nome

    @staticmethod
    def _aac_rtp(p):
        """Payload UDP -> frame AAC ADTS (RTP v2 con eventuale estensione, oppure ADTS diretto), o None."""
        pos = 0
        if len(p) > 12 and (p[0] >> 6) == 2:              # RTP versione 2
            pos = 12 + 4 * (p[0] & 15)                    # + CSRC
            if p[0] & 0x10 and len(p) >= pos + 4:         # estensione dell'header (es. RDS UECP)
                pos += 4 + 4 * int.from_bytes(p[pos + 2:pos + 4], "big")
            if (p[1] & 0x7F) == 14:                       # RTP MPA (RFC 2250, es. Polskie Radio):
                pos += 4                                  # 4 byte (MBZ + offset del frammento) prima dell'audio
        a = p[pos:]
        if len(a) > 7 and a[0] == 0xFF and (a[1] & 0xF6) == 0xF0:   # sincronismo ADTS, layer 0
            return a
        return None

    @staticmethod
    def _adts_info(a):
        sr = (48000, 44100, 32000, 24000, 22050, 16000)
        prof = ("AAC Main", "AAC-LC", "AAC SSR", "AAC LTP")[a[2] >> 6]
        i = (a[2] >> 2) & 15
        ch = ((a[2] & 1) << 2) | (a[3] >> 6)
        return "%s %s Hz %s" % (prof, (sr[i - 3] if 3 <= i < 9 else "?"), {1: "mono", 2: "stereo"}.get(ch, "%d ch" % ch))

    def _radio_ip(self, dst, pid, p):
        a = self._aac_rtp(p)
        r = self.ipr.get(dst)
        if a is None:
            if r is not None and not r["ok"]:
                r["fila"] = 0
            return
        if r is None:
            r = self.ipr[dst] = {"idx": None, "pid": pid, "pkt": 0, "byte": 0, "t0": None, "info": "", "ok": False,
                                 "fila": 0}
        r["fila"] += 1
        if not r["ok"]:
            if r["fila"] < 3:                             # 3 pacchetti AAC di fila: e' una radio
                return
            r["ok"] = True
            r["idx"] = len(self.ipr_idx)
            self.ipr_idx[r["idx"]] = dst
            r["info"] = self._adts_info(a)
            r["breve"] = r["info"].split(" ", 1)[1].replace("000 Hz", " kHz") if " " in r["info"] else r["info"]
            r["t0"] = time.time()
        r["pkt"] += 1
        r["byte"] += len(a)
        if self.play_key == ("ip-radio", r["idx"]) and self.audio_fh is not None and not self.audio_err:
            try:
                self.audio_fh.write(a)
                self.audio_fh.flush()
                self.audio_bytes += len(a)
            except (OSError, ValueError) as e:            # ffplay chiuso o pipe rotta
                self.audio_err = str(e)

    def imposta_audio_ip(self, idx, fh):
        """Ascolto di una radio IP: l'AAC passa diretto a ffplay (niente DAB+)."""
        self.play_key = ("ip-radio", idx)
        self.subch = None
        self.audio = None
        self.audio_fh = fh
        self.wav = None
        self.audio_bytes = 0
        self.audio_err = None

    def imposta_audio(self, play_key, subch, pad, faad, fh):
        """play_key None = nessun audio. fh = stdin di ffplay (o un file di prova)."""
        self.play_key = play_key
        self.subch = subch
        self.audio = DabPlusAudioRS(pad, faad) if play_key is not None else None   # con Reed-Solomon
        self.audio_fh = fh
        self.wav = de.WavOut(fh) if (faad is not None and fh is not None) else None
        self.audio_bytes = 0
        self.audio_err = None
        self.t_vu = 0.0

    def feed_ip(self, dg, pid):
        ip = mp.parse_ip_udp(dg)
        if ip is None or ip["proto"] != 17 or ip["frag"]:
            return
        dst = (ip["dst"], ip["dport"])
        if self.play_key is not None and not self.scan_all and dst != self.play_key and \
                (ip["dst"], ip["dport"], pid) in self.edi:
            return                                        # ensemble gia' noto e non in ascolto: si risparmia CPU
        p = ip["payload"]
        if ip["dport"] == 9875:                           # 📛 annuncio SAP/SDP: nome vero di una radio IP
            sap = self._sap(p)
            if sap:
                self.ip_nomi[(sap[0], sap[1])] = sap[2]
            return
        if p[:2] not in (b"PF", b"AF"):
            self._radio_ip(dst, pid, p)                   # non e' EDI: forse una radio AAC in RTP
            return
        key = (ip["dst"], ip["dport"], pid)
        dec = self.edi.get(key)
        if dec is None:
            dec = self.edi[key] = de.EdiDecoder()
            self.fic[key] = de.FicDecoder()
        out = []
        dec.push(bytes(p), out)
        for fr in out:
            self._frame(key, dst, fr)

    def feed_edi(self, dst, pid, p):
        """[DVB-NET edi://] payload UDP gia' estratto dal kernel: come feed_ip, ma senza TS/MPE/IP."""
        if p[:2] not in (b"PF", b"AF"):
            return
        key = (dst[0], dst[1], pid)
        dec = self.edi.get(key)
        if dec is None:
            dec = self.edi[key] = de.EdiDecoder()
            self.fic[key] = de.FicDecoder()
            self.mpe_pids.add(pid)
        out = []
        dec.push(bytes(p), out)
        for fr in out:
            self._frame(key, dst, fr)

    def _nuova_raccolta(self, dst, sc):
        nome = "".join(ch if ch.isalnum() else "_" for ch in "%s_%s_%d" % (dst[0], dst[1], sc))
        cartella = os.path.join(self.cache_dir, nome)
        cb = (lambda n, size, path, dst=dst, sc=sc: self.on_slide_bg(dst, sc, n, size, path)) if self.on_slide_bg else None
        return SoloPad(PadConDlPlus(cartella, None, cb, None), None)

    def _frame(self, key, dst, fr):
        """Un frame ETI-NI (da EDI o da ETI nel PID): FIC, sottocanali e audio della radio in ascolto."""
        self.frames[key] += 1
        fic, subs = de.eti_parts(fr)
        self.fic[key].feed(fic)
        self.subch_bytes[key] = dict((k, len(v)) for k, v in subs.items())
        if self.cache_dir:                                # immagini di tutte le radio, in sottofondo
            for sc, b in subs.items():
                r = self.raccolta.get((dst, sc))
                if r is None:
                    r = self.raccolta[(dst, sc)] = self._nuova_raccolta(dst, sc)
                r.push(b)
        if self.audio is None or dst != self.play_key or self.subch not in subs:
            return
        data = self.audio.push(subs[self.subch])
        if not data or self.audio_fh is None or self.audio_err:
            return
        try:
            if self.wav is not None:                      # PCM da FAAD2 -> WAV
                if not self.wav.started and "v2" in (getattr(self.audio, "info", None) or ""):
                    self.wav.prebuf = 1.5                 # [PantaSat] riserva di audio solo per le HE-AAC v2
                self.audio_bytes += self.wav.write(data, self.audio.pcm_sr, self.audio.pcm_ch)
                cb = getattr(self, "vu_cb", None)
                if cb is not None and time.time() - getattr(self, "t_vu", 0.0) >= 0.12:
                    self.t_vu = time.time()
                    lv = livelli_vu(data)
                    if lv:
                        cb(lv)                            # barre vere nel plugin
            else:                                         # LOAS/LATM per ffmpeg
                self.audio_fh.write(data)
                self.audio_bytes += len(data)
            self.audio_fh.flush()
        except (OSError, ValueError) as e:                # ffplay chiuso o pipe rotta
            self.audio_err = str(e)


# ----------------------------------------------------------------------------
# Lettore audio: ffplay senza finestra, legge da stdin
# ----------------------------------------------------------------------------

class Lettore(object):
    # Livelli audio da ffplay stesso: astats ogni 1024 campioni, stampati su stdout da ametadata.
    # Cosi' i livelli sono quelli dell'audio che si sente, nello stesso momento.
    FILTRO_LIVELLI = ("asetnsamples=n=1024:p=0,"
                      "astats=metadata=1:reset=1:measure_perchannel=Peak_level+RMS_level:measure_overall=none,"
                      "ametadata=mode=print:file=-:direct=1")      # direct=1: righe subito, non a blocchi

    def __init__(self, ffplay, uscita, on_level=None):
        self.ffplay = ffplay
        self.u = uscita
        self.proc = None
        self.on_level = on_level
        self.usa_filtro = on_level is not None
        self.canale = "stereo"                            # "stereo", "L", "R" (dual mono) o "M" (mono)
        self.fx = dict(self.FX_BASE)                      # 🎚️ regolazioni audio dal tab "Audio" della GUI
        self.filtro_rotto = False                         # ffplay uscito senza mai dare livelli
        self.livelli_visti = False

    FX_BASE = {"volume": 100, "mute": False, "balance": 0, "bass": 0, "treble": 0, "norm": False}

    def fx_attivi(self):
        return self.fx != self.FX_BASE

    def filtri_audio(self):
        """Catena dei filtri di ffplay per canale e regolazioni (lista, vuota = audio cosi' com'e')."""
        af = []
        fx = self.fx
        sx, dx = "c0", "c1"
        if self.canale == "L":
            dx = "c0"                                     # un solo lato su tutte e due le casse
        elif self.canale == "R":
            sx = "c1"
        elif self.canale == "M":
            sx = dx = "0.5*c0+0.5*c1"                     # mono: i due lati mescolati
        b = max(-100, min(100, int(fx.get("balance", 0)))) / 100.0
        gs, gd = min(1.0, 1.0 - b), min(1.0, 1.0 + b)     # bilanciamento: si abbassa solo il lato opposto
        if (sx, dx) != ("c0", "c1") or b:
            def lato(g, c):
                return c if g >= 0.999 else "%.3f*%s" % (g, c) if "+" not in c else \
                    "+".join("%.3f*%s" % (g * 0.5, x) for x in ("c0", "c1"))
            af.append("aformat=channel_layouts=stereo,pan=stereo|c0=%s|c1=%s" % (lato(gs, sx), lato(gd, dx)))
        bass, treble = int(fx.get("bass", 0)), int(fx.get("treble", 0))
        if bass:
            af.append("bass=g=%d:f=100" % bass)
        if treble:
            af.append("treble=g=%d:f=8000" % treble)
        if fx.get("norm"):
            af.append("dynaudnorm=f=250:g=15")            # volume uguale fra radio diverse
        vol = 0.0 if fx.get("mute") else max(0, min(200, int(fx.get("volume", 100)))) / 100.0
        if vol != 1.0:
            af.append("volume=%.2f" % vol)
        if vol > 1.0 or bass > 0 or treble > 0 or fx.get("norm"):
            af.append("alimiter=limit=0.95:level=0")      # niente distorsione quando si alza
        return af

    def avvia(self, formato, udp=None):
        """formato: 'wav' (FAAD2) oppure 'loas' (ffmpeg). Restituisce lo stdin di ffplay.
        [Superdish 7nov] se 'udp' e' dato (es. '127.0.0.1:6300') l'audio NON va a ffplay ma a ffmpeg,
        che lo rimanda come AAC in MPEG-TS su quella UDP: lo suona il mosaico DAB col suo mpv+IPC
        (rotella volume, pausa, L/R dal vivo). ffplay+mixer restano il default del pannello.
        In UDP niente mixer qui: volume/canale li fa mpv. I livelli VU restano dal ramo astats di ffmpeg.
        (L'update del mixer di PantaSat aveva tolto questa uscita: senza, il mosaico apriva mpv muto e la
        rotella non agiva. Rimessa additiva. STRADA INDIETRO: non passare 'udp' -> tutto come il pannello.)"""
        self.ferma()
        _ffm = getattr(self, 'ffmpeg', None) or ffmpeg_vicino(self.ffplay)
        if udp and _ffm:
            flags = 0x08000000 if os.name == "nt" else 0
            self.filtro_rotto = False
            self.livelli_visti = False
            nulldev = "NUL" if os.name == "nt" else "/dev/null"
            cmd = [_ffm, "-hide_banner", "-loglevel", "quiet", "-probesize", "32", "-analyzeduration", "0",
                   "-f", formato, "-i", "-",
                   "-map", "0:a", "-c:a", "aac", "-b:a", "192k", "-f", "mpegts", "-flush_packets", "1",
                   "udp://%s?pkt_size=1316" % udp]
            if self.usa_filtro:                            # VU: livelli dal ramo astats (come con ffplay)
                cmd += ["-map", "0:a", "-af", self.FILTRO_LIVELLI, "-f", "null", nulldev]
            try:
                self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                             stdout=subprocess.PIPE if self.usa_filtro else subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL, creationflags=flags)
            except OSError as e:
                self.u.log("impossibile avviare ffmpeg->UDP (%s): %s" % (_ffm, e))
                self.u.ev("error", code="ffmpeg", msg="Cannot start ffmpeg->UDP: %s" % _ffm)
                self.proc = None
                return None
            if self.usa_filtro:
                threading.Thread(target=self._leggi_livelli, args=(self.proc,), daemon=True).start()
            self.u.log("ffmpeg->UDP avviato (%s -> AAC/TS su %s%s)"
                       % (formato, udp, ", con livelli" if self.usa_filtro else ""))
            return self.proc.stdin
        # -probesize/-analyzeduration minimi: ffplay parte subito invece di "studiare" l'audio per ~2 s
        # (il formato si legge gia' dal primo pacchetto: LOAS con configurazione dentro, oppure WAV)
        cmd = [self.ffplay, "-nodisp", "-autoexit", "-loglevel", "quiet", "-probesize", "32", "-analyzeduration", "0",
               "-f", formato, "-i", "-"]
        af = self.filtri_audio()                          # 🎚️ canale + regolazioni del tab "Audio"
        if self.usa_filtro:
            af.append(self.FILTRO_LIVELLI)
        if af:
            cmd[-4:-4] = ["-af", ",".join(af)]
        flags = 0x08000000 if os.name == "nt" else 0       # CREATE_NO_WINDOW: niente finestra nera
        self.filtro_rotto = False
        self.livelli_visti = False
        try:
            self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE if self.usa_filtro else subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, creationflags=flags)
        except OSError as e:
            self.u.log("impossibile avviare ffplay (%s): %s" % (self.ffplay, e))
            self.u.ev("error", code="ffplay", msg="Cannot start ffplay: %s" % self.ffplay)
            self.proc = None
            return None
        if self.usa_filtro:
            threading.Thread(target=self._leggi_livelli, args=(self.proc,), daemon=True).start()
        self.u.log("ffplay avviato (%s%s)" % (formato, ", con livelli audio" if self.usa_filtro else ""))
        return self.proc.stdin

    def _leggi_livelli(self, proc):
        """Thread: righe di ametadata -> livelli L/R (dB), inviati al massimo ~25 volte al secondo."""
        cur = {}
        t_last = 0.0
        try:
            for raw in iter(proc.stdout.readline, b""):
                line = raw.decode("ascii", "replace").strip()
                if line.startswith("frame:"):
                    if cur and time.time() - t_last >= 0.035:
                        t_last = time.time()
                        self.livelli_visti = True
                        self._invia(cur)
                    cur = {}
                elif line.startswith("lavfi.astats.") and "=" in line:
                    k, v = line[13:].split("=", 1)        # es. "1.Peak_level", "-12.3"
                    try:
                        cur[k] = float(v)
                    except ValueError:
                        cur[k] = -90.0                    # "-inf": silenzio
        except (OSError, ValueError):
            pass
        if proc is self.proc and not self.livelli_visti:
            self.filtro_rotto = True                      # ffplay uscito senza livelli: filtro non supportato?

    def _invia(self, cur):
        def db(k):
            v = cur.get(k, -90.0)
            return round(max(-90.0, v), 1) if v == v else -90.0   # NaN -> silenzio
        pl, rl = db("1.Peak_level"), db("1.RMS_level")
        pr = db("2.Peak_level") if "2.Peak_level" in cur else pl  # mono: stesso livello sui due lati
        rr = db("2.RMS_level") if "2.RMS_level" in cur else rl
        if self.on_level:
            self.on_level(pl, pr, rl, rr)

    def ferma(self):
        p, self.proc = self.proc, None
        if p is None:
            return
        try:
            p.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            p.terminate()
            p.wait(timeout=1.5)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass


# ----------------------------------------------------------------------------
# 🎚️ Lettore con regolazioni in diretta: ffmpeg -> PCM -> motore -> ffplay
# ----------------------------------------------------------------------------

import warnings as _warnings
try:
    with _warnings.catch_warnings():                      # niente avviso "deprecated" nel log della GUI
        _warnings.simplefilter("ignore")
        import audioop as _audioop                        # funzioni audio in C (Python fino al 3.12)
except ImportError:
    _audioop = None
import array as _array


def ffmpeg_vicino(ffplay):
    """ffmpeg.exe nella stessa cartella di ffplay (come nella suite), altrimenti dal PATH, altrimenti None."""
    d = os.path.dirname(ffplay or "")
    for n in ("ffmpeg.exe", "ffmpeg"):
        if d and os.path.isfile(os.path.join(d, n)):
            return os.path.join(d, n)
    return shutil.which("ffmpeg")


class LettoreLive(Lettore):
    """ffmpeg decodifica (e fa bassi/acuti/normalizza), il motore regola volume/bilanciamento/canale
    sul PCM mentre passa, ffplay suona senza ripartire mai."""
    SR = 48000
    FILTRO_PLAY = "volume=2.0,alimiter=limit=0.95:level=0"   # +6 dB (margine tolto da ffmpeg) + limitatore

    def __init__(self, ffplay, ffmpeg, uscita, on_level=None):
        Lettore.__init__(self, ffplay, uscita, on_level)
        self.ffmpeg = ffmpeg
        self.dec = None                                   # processo ffmpeg (decodifica)
        self.formato = None
        self.testa = b""                                  # intestazione WAV (FAAD2) da ridare a ffmpeg se riparte
        self.lock = threading.Lock()                      # scritture verso ffmpeg / cambio di ffmpeg
        self.lock_play = threading.Lock()                 # scritture verso ffplay
        self.mat = (1.0, 0.0, 0.0, 1.0)                   # sinistro = a*L + b*R, destro = c*L + d*R
        self.aggiorna_live()

    # --- regolazioni in diretta
    def aggiorna_live(self):
        fx = self.fx
        if self.canale == "L":
            sx, dx = (1.0, 0.0), (1.0, 0.0)
        elif self.canale == "R":
            sx, dx = (0.0, 1.0), (0.0, 1.0)
        elif self.canale == "M":
            sx = dx = (0.5, 0.5)
        else:
            sx, dx = (1.0, 0.0), (0.0, 1.0)
        b = max(-100, min(100, int(fx.get("balance", 0)))) / 100.0
        v = 0.0 if fx.get("mute") else max(0, min(200, int(fx.get("volume", 100)))) / 100.0
        gs, gd = min(1.0, 1.0 - b) * v, min(1.0, 1.0 + b) * v
        self.mat = (sx[0] * gs, sx[1] * gs, dx[0] * gd, dx[1] * gd)

    def filtri_eq(self):
        fx = self.fx
        af = []
        bass, treble = int(fx.get("bass", 0)), int(fx.get("treble", 0))
        if bass:
            af.append("bass=g=%d:f=100" % bass)
        if treble:
            af.append("treble=g=%d:f=8000" % treble)
        if fx.get("norm"):
            af.append("dynaudnorm=f=250:g=15")
        if bass > 0 or treble > 0 or fx.get("norm"):
            af.append("alimiter=limit=0.95:level=0")
        af.append("volume=0.5")                           # -6 dB di margine: il volume fino al 200% non satura
        return af

    def _regola(self, d):
        a, b, c, e = self.mat
        if (a, b, c, e) == (1.0, 0.0, 0.0, 1.0):
            return d
        if _audioop is not None:
            sx = _audioop.tomono(d, 4, a, b)
            dx = _audioop.tomono(d, 4, c, e)
            return _audioop.add(_audioop.tostereo(sx, 4, 1, 0), _audioop.tostereo(dx, 4, 0, 1), 4)
        x = _array.array("i")
        x.frombytes(d)
        L, R = x[0::2], x[1::2]
        lim = 2147483647
        y = _array.array("i", bytes(len(d)))
        y[0::2] = _array.array("i", (max(-lim, min(lim, int(l * a + r * b))) for l, r in zip(L, R)))
        y[1::2] = _array.array("i", (max(-lim, min(lim, int(l * c + r * e))) for l, r in zip(L, R)))
        return y.tobytes()

    # --- processi
    def _avvia_dec(self):
        cmd = [self.ffmpeg, "-hide_banner", "-loglevel", "quiet", "-probesize", "32", "-analyzeduration", "0",
               "-f", self.formato, "-i", "-", "-af", ",".join(self.filtri_eq()),
               "-ac", "2", "-ar", str(self.SR), "-f", "s32le", "-flush_packets", "1", "-"]
        flags = 0x08000000 if os.name == "nt" else 0
        dec = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               creationflags=flags)
        self.dec = dec
        threading.Thread(target=self._pompa, args=(dec, self.proc), daemon=True).start()
        return dec

    def _pompa(self, dec, play):
        """Thread: PCM da ffmpeg -> regolazioni -> ffplay. Si ferma se questo ffmpeg non e' piu' quello attivo."""
        resto = b""
        lettura = getattr(dec.stdout, "read1", dec.stdout.read)
        try:
            while True:
                d = lettura(16384)
                if not d:
                    break
                d = resto + d
                n = len(d) - len(d) % 8                   # campioni interi: 2 canali x 4 byte
                resto = d[n:]
                if not n:
                    continue
                out = self._regola(d[:n])
                with self.lock_play:
                    if dec is not self.dec or play is not self.proc:
                        break                             # ffmpeg sostituito (bassi/acuti) o lettore fermato
                    play.stdin.write(out)
                    play.stdin.flush()
        except (OSError, ValueError):
            if dec is self.dec and play is self.proc:     # ffplay chiuso: si chiude anche ffmpeg
                try:                                      # cosi' il motore se ne accorge e decide cosa fare
                    dec.stdin.close()
                except (OSError, ValueError):
                    pass

    def avvia(self, formato, udp=None):
        """Come Lettore.avvia, ma restituisce se stesso: il motore scrive qui, l'audio passa da ffmpeg.
        [Superdish 7nov] in UDP (mosaico) si usa l'uscita semplice della base (ffmpeg->UDP per l'mpv):
        niente mixer PCM in diretta, volume/canale li fa mpv. Senza 'udp' tutto come prima (pannello)."""
        if udp:
            return Lettore.avvia(self, formato, udp=udp)
        self.ferma()
        self.formato = formato
        self.testa = b""
        af = [self.FILTRO_PLAY] + ([self.FILTRO_LIVELLI] if self.usa_filtro else [])
        cmd = [self.ffplay, "-nodisp", "-autoexit", "-loglevel", "quiet", "-probesize", "32", "-analyzeduration", "0",
               "-af", ",".join(af), "-f", "wav", "-i", "-"]
        flags = 0x08000000 if os.name == "nt" else 0
        self.filtro_rotto = False
        self.livelli_visti = False
        try:
            self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE if self.usa_filtro else subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, creationflags=flags)
            hdr = (b"RIFF" + (0xFFFFFFFF).to_bytes(4, "little") + b"WAVEfmt " + (16).to_bytes(4, "little") +
                   (1).to_bytes(2, "little") + (2).to_bytes(2, "little") + self.SR.to_bytes(4, "little") +
                   (self.SR * 8).to_bytes(4, "little") + (8).to_bytes(2, "little") + (32).to_bytes(2, "little") +
                   b"data" + (0xFFFFFFFF).to_bytes(4, "little"))
            self.proc.stdin.write(hdr)                    # PCM 32 bit stereo 48 kHz, lunghezza "infinita"
            self.proc.stdin.flush()
            with self.lock:
                self._avvia_dec()
        except OSError as e:
            self.u.log("impossibile avviare ffplay/ffmpeg: %s" % e)
            self.u.ev("error", code="ffplay", msg="Cannot start ffplay/ffmpeg: %s" % e)
            Lettore.ferma(self)
            return None
        if self.usa_filtro:
            threading.Thread(target=self._leggi_livelli, args=(self.proc,), daemon=True).start()
        self.u.log("ffplay avviato (%s, regolazioni in diretta%s)" % (formato, ", con livelli audio" if self.usa_filtro else ""))
        return self

    def riavvia_eq(self):
        """Bassi / acuti / normalizza cambiati: riparte solo ffmpeg, ffplay continua."""
        if self.proc is None or self.dec is None:
            return
        with self.lock:
            vecchio = self.dec
            nuovo = None
            try:
                nuovo = self._avvia_dec()
                if self.testa:
                    nuovo.stdin.write(self.testa)         # WAV di FAAD2: il nuovo ffmpeg vuole l'intestazione
            except OSError as e:
                self.u.log("ffmpeg non ripartito: %s" % e)
                if nuovo is not None:                     # [Superdish 7nov] il nuovo era partito ma l'header no: lo chiudo e torno al vecchio, niente ffmpeg orfano
                    try:
                        nuovo.terminate()
                    except Exception:
                        pass
                    self.dec = vecchio
                return
        for f in (lambda: vecchio.stdin.close(), vecchio.terminate):
            try:
                f()
            except (OSError, ValueError):
                pass
        try:
            vecchio.wait(timeout=1.5)                  # [Superdish 7nov] raccolgo il vecchio ffmpeg come fa ferma(): niente processo non atteso
        except Exception:
            try:
                vecchio.kill()
            except Exception:
                pass

    # --- il motore scrive qui (come nello stdin di ffplay)
    def write(self, data):
        if self.formato == "wav" and not self.testa and data[:4] == b"RIFF":
            self.testa = bytes(data)
        with self.lock:
            dec = self.dec
            if dec is None:
                raise OSError("audio fermo")
            dec.stdin.write(data)
        return len(data)

    def flush(self):
        with self.lock:
            if self.dec is not None:
                self.dec.stdin.flush()

    def ferma(self):
        with self.lock:
            dec, self.dec = self.dec, None
        if dec is not None:
            try:
                dec.stdin.close()
            except (OSError, ValueError):
                pass
            try:
                dec.terminate()
                dec.wait(timeout=1.5)
            except Exception:
                try:
                    dec.kill()
                except Exception:
                    pass
        Lettore.ferma(self)

# ----------------------------------------------------------------------------
# Sorgente del TS: tcp://, udp:// oppure file (con eventuale velocita' reale)
# ----------------------------------------------------------------------------

class Sorgente(object):
    def __init__(self, source, file_path, realtime_mbps, uscita):
        self.source = source
        self.file_path = file_path
        self.rt = realtime_mbps
        self.u = uscita
        self.sock = None
        self.fh = None
        self.buf = b""
        self.riallineamenti = 0
        self.byte_letti = 0
        self.t0 = time.time()
        self.tcp = source.lower().startswith("tcp://")
        self.edi = source.lower().startswith("edi://")    # [DVB-NET edi://] pacchetti EDI gia' estratti dal kernel
        self.edi_dst = None                               # (ip, porta) dell'ensemble
        self.edi_pid = 101                                # PID solo come etichetta (chiave dell'ensemble)
        self.dvbnet = source.lower().startswith("dvbnet://")   # [DVB-NET dvbnet://] tutti gli ensemble (scansione)
        self.dvbnet_pid = 101
        self.ultimo_tentativo = 0.0
        self.finito = False

    def _apri(self):
        if self.file_path:
            self.fh = open(self.file_path, "rb")
            self.u.ev("source", state="connected", kind="file", where=self.file_path)
            self.u.log("lettura dal file %s" % self.file_path)
        elif self.dvbnet:                                 # [DVB-NET dvbnet://] dvbnet://dvb0_0?pid=101
            url, _, opz = self.source[9:].partition("?")
            opz = dict(x.split("=", 1) for x in opz.split("&") if "=" in x)
            self.dvbnet_pid = int(opz.get("pid", 101))
            ifc = url.strip("/@") or "auto"
            if ifc == "auto":
                dvb = sorted(n for n in os.listdir("/sys/class/net") if n.startswith("dvb"))
                if not dvb:
                    raise OSError("nessuna interfaccia dvb* (DVB-NET non creata)")
                ifc = dvb[0]
            s = socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(0x0003))   # ETH_P_ALL, senza intestazione
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 * 1024 * 1024)
            except OSError:
                pass
            s.bind((ifc, 0))
            s.settimeout(0.2)
            self.sock = s
            self.u.ev("source", state="connected", kind="dvbnet", where=ifc)
            self.u.log("scansione DVB-NET su %s (PID %d): tutti gli ensemble" % (ifc, self.dvbnet_pid))
        elif self.edi:                                    # [DVB-NET edi://] edi://@IP:porta?pid=101&if=dvb0_0
            resto = self.source[6:]
            url, _, opz = resto.partition("?")
            opz = dict(x.split("=", 1) for x in opz.split("&") if "=" in x)
            host, port = url.lstrip("@").rsplit(":", 1)
            port = int(port)
            self.edi_pid = int(opz.get("pid", 101))
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
            except OSError:
                pass
            if mp.ipaddress.ip_address(host).is_multicast:
                s.bind(("", port) if os.name == "nt" else (host, port))
                ifc = opz.get("if")
                if not ifc and os.path.isdir("/sys/class/net"):
                    dvb = sorted(n for n in os.listdir("/sys/class/net") if n.startswith("dvb"))
                    ifc = dvb[0] if dvb else None
                if ifc and hasattr(socket, "if_nametoindex"):
                    # struct ip_mreqn: gruppo, indirizzo locale (0), indice dell'interfaccia
                    mreq = socket.inet_aton(host) + socket.inet_aton("0.0.0.0") + struct.pack("@i", socket.if_nametoindex(ifc))
                else:
                    mreq = socket.inet_aton(host) + socket.inet_aton("0.0.0.0")
                s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
            else:
                ifc = None
                s.bind((host, port))
            s.settimeout(0.2)
            self.sock = s
            self.edi_dst = (host, port)
            self.u.ev("source", state="connected", kind="edi", where="%s:%d" % (host, port))
            self.u.log("in ascolto EDI su %s:%d (interfaccia %s, PID %d)" % (host, port, ifc or "predefinita", self.edi_pid))
        elif self.tcp:
            host, port = self.source[6:].split("?")[0].lstrip("@").rsplit(":", 1)
            s = socket.create_connection((host, int(port)), timeout=3)
            s.settimeout(0.2)
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 16 * 1024 * 1024)
            except OSError:
                pass
            self.sock = s
            self.u.ev("source", state="connected", kind="tcp", where="%s:%s" % (host, port))
            self.u.log("collegato al server TCP %s:%s" % (host, port))
        else:
            host, port = mp.parse_source(self.source)
            s = mp._open_socket(host, port, None)
            s.settimeout(0.2)
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 16 * 1024 * 1024)
            except OSError:
                pass
            self.sock = s
            self.u.ev("source", state="connected", kind="udp", where="%s:%d" % (host, port))
            self.u.log("in ascolto UDP su %s:%d" % (host, port))
        self.t0 = time.time()
        self.byte_letti = 0

    def chiudi(self):
        for x in (self.sock, self.fh):
            try:
                if x is not None:
                    x.close()
            except OSError:
                pass
        self.sock = self.fh = None
        self.buf = b""

    def pacchetti(self):
        """Restituisce una lista di pacchetti TS (anche vuota: cosi' il ciclo principale gestisce i comandi)."""
        if self.finito:
            time.sleep(0.2)
            return []
        if self.sock is None and self.fh is None:
            if time.time() - self.ultimo_tentativo < 1.0:   # nuovo tentativo ogni secondo
                time.sleep(0.1)
                return []
            self.ultimo_tentativo = time.time()
            try:
                self._apri()
            except (OSError, ValueError) as e:
                self.u.ev("source", state="waiting", msg="Waiting for the TS source...")
                self.u.log("sorgente non pronta (%s): riprovo" % e)
                self.chiudi()
                return []
        if self.fh is not None:
            if self.rt:                                   # file a velocita' reale (prove)
                atteso = self.byte_letti * 8 / (self.rt * 1e6)
                ritardo = atteso - (time.time() - self.t0)
                if ritardo > 0:
                    time.sleep(min(ritardo, 0.2))
                    if ritardo > 0.2:
                        return []
            d = self.fh.read(TS * 1000)
            if not d:
                self.u.ev("source", state="closed", msg="End of file")
                self.u.log("fine del file")
                self.chiudi()
                self.finito = True
                return []
            self.byte_letti += len(d)
            return [d[i:i + TS] for i in range(0, len(d) - TS + 1, TS)]
        if self.dvbnet:                                   # [DVB-NET dvbnet://] datagrammi IP completi
            out = []
            try:
                d, ind = self.sock.recvfrom(65535)
            except socket.timeout:
                return []
            except OSError as e:
                self.u.log("errore DVB-NET: %s" % e)
                return []
            if d[:1] and d[0] >> 4 == 4 and (len(ind) < 3 or ind[2] != 4):   # IPv4, non in uscita
                out.append(d)
            self.sock.setblocking(False)                  # solo cio' che e' gia' arrivato, senza attese
            try:
                while len(out) < 2000:
                    try:
                        d, ind = self.sock.recvfrom(65535)
                    except (BlockingIOError, socket.timeout, OSError):
                        break
                    if d[:1] and d[0] >> 4 == 4 and (len(ind) < 3 or ind[2] != 4):
                        out.append(d)
            finally:
                self.sock.settimeout(0.2)
            self.byte_letti += sum(len(x) for x in out)
            return out
        if self.edi:                                      # [DVB-NET edi://] ogni datagramma e' gia' un pacchetto EDI
            try:
                d, _ = self.sock.recvfrom(65535)
            except socket.timeout:
                return []
            except OSError as e:
                self.u.log("errore EDI: %s" % e)
                return []
            out = [d]
            self.sock.setblocking(False)                  # [DVB-NET svuota] solo cio' che e' gia' arrivato, senza attese
            try:
                while len(out) < 500:
                    try:
                        d, _ = self.sock.recvfrom(65535)
                    except (BlockingIOError, socket.timeout, OSError):
                        break
                    out.append(d)
            finally:
                self.sock.settimeout(0.2)
            self.byte_letti += sum(len(x) for x in out)
            return out
        if self.tcp:
            try:
                d = self.sock.recv(256 * 1024)
            except socket.timeout:
                return []
            except OSError as e:
                d = b""
                self.u.log("errore TCP: %s" % e)
            if not d:
                self.u.ev("source", state="closed", msg="TCP server closed the connection")
                self.u.log("il server TCP ha chiuso la connessione: riprovo")
                self.chiudi()
                return []
            self.byte_letti += len(d)
            return self._dividi(d)
        try:                                              # UDP
            d, _ = self.sock.recvfrom(65535)
        except socket.timeout:
            return []
        except OSError as e:
            self.u.log("errore UDP: %s" % e)             # Windows: WSAECONNRESET da ICMP port-unreachable, transitorio: salto il ciclo
            return []
        self.byte_letti += len(d)
        return mp.ts_from_datagram(d)

    def _dividi(self, d):
        """TCP non ha confini di pacchetto: si cerca il sync 0x47 (confermato dal pacchetto dopo)."""
        buf = self.buf + d
        n = len(buf)
        i = 0
        out = []
        while i + TS <= n:
            if buf[i] != 0x47 or (i + 2 * TS <= n and buf[i + TS] != 0x47):
                j = i + 1
                while j + TS <= n and not (buf[j] == 0x47 and (j + 2 * TS > n or buf[j + TS] == 0x47)):
                    j += 1
                self.riallineamenti += 1
                i = j
                continue
            out.append(buf[i:i + TS])
            i += TS
        self.buf = buf[i:]
        return out

    def mbps(self):
        dt = time.time() - self.t0
        return round(self.byte_letti * 8 / dt / 1e6, 2) if dt > 0 else 0.0


# ----------------------------------------------------------------------------
# Servizio
# ----------------------------------------------------------------------------

def _dest(s):
    h, p = str(s).strip().rsplit(":", 1)
    return h, int(p)


def _nome_cartella(s):
    return "".join(ch if ch.isalnum() or ch in "._- " else "_" for ch in s).strip() or "radio"


class Servizio(object):
    def __init__(self, a, u):
        self.a = a
        self.u = u
        self.rx = RicevitoreServizio(None if a.pid in ("", "auto") else int(a.pid, 0))
        if a.eti:
            self.rx.imposta_eti(et.parse_spec(a.eti))
        self.rx.on_bbf_trovato = lambda pid: self.u.log("BBFrame (pseudo-TS) sul PID %d: GSE -> IP -> EDI" % pid)
        if not a.no_eti_auto:                             # fiuto automatico: l'ETI si trova anche senza preset
            self.rx.sniffer = et.EtiSniffer()
            self.rx.on_eti_trovato = lambda pid, m, o: self.u.log(
                "ETI riconosciuto da solo: PID %d (%s%s)" % (pid, m.upper(), (", scostamento %d" % o) if m == "na" else ""))
        self.cache = {}                                   # "dest|subch" -> [(nome, percorso)] ultime immagini
        if a.slides and not getattr(a, "no_slide_cache", False):   # [decoder] --no-slide-cache: solo la radio in ascolto
            self.rx.cache_dir = os.path.join(a.slides, "_cache")
            self.rx.on_slide_bg = self.on_slide_bg
        self.src = Sorgente(a.source, a.file, a.realtime, u)
        ffm = ffmpeg_vicino(a.ffplay)                     # 🎚️ con ffmpeg: regolazioni audio in diretta
        if ffm:
            self.lettore = LettoreLive(a.ffplay, ffm, u, self.on_level)
            u.log("audio: regolazioni in diretta (ffmpeg %s)" % ffm)
        else:
            self.lettore = Lettore(a.ffplay, u, self.on_level)
            u.log("audio: ffmpeg non trovato accanto a ffplay, regolazioni con ripartenza")
        self.ultima_richiesta = None                      # ultimo comando play (per ripartire senza livelli)
        self.comandi = queue.Queue()
        self.faad_lib = None
        self.pad = None
        self.faad = None
        self.play = None                                  # dict con dest/subch/name/sid
        self.audio_info_inviata = False
        self.firma_elenco = None
        self.t_elenco = 0.0
        self.t_stats = 0.0
        self.dump_fh = None
        self.attivo = True

    # -- avvio ---------------------------------------------------------------------
    def prepara_decoder(self):
        if self.a.decoder != "ffmpeg":
            lib, where = de.FaadDecoder.find(self.a.faad_lib or None)
            if lib is not None:
                self.faad_lib = lib
                self.u.log("decoder FAAD2: %s" % where)
                self.u.ev("decoder", name="FAAD2", where=where)
                return
            if self.a.decoder == "faad":
                self.u.log("libfaad non trovata: uso ffmpeg")
            else:
                self.u.log("libfaad non trovata: uso ffmpeg (HE-AAC solo parte base)")
        self.u.ev("decoder", name="ffmpeg", where=self.a.ffplay)

    def leggi_stdin(self):
        try:
            for riga in sys.stdin:
                riga = riga.strip()
                if not riga:
                    continue
                try:
                    self.comandi.put(json.loads(riga))
                except ValueError:
                    self.u.log("comando non valido: %s" % riga[:80])
        except (OSError, ValueError):
            pass
        self.comandi.put({"cmd": "quit", "why": "stdin chiuso"})   # GUI chiusa: si esce

    # -- comandi -------------------------------------------------------------------
    def esegui(self, c):
        cmd = str(c.get("cmd", "")).lower()
        if cmd == "play":
            self.cmd_play(c)
        elif cmd == "stop":
            self.cmd_stop(True)
        elif cmd == "scan_all":
            self.rx.scan_all = bool(c.get("on", True))
            self.u.log("aggiornamento di tutti gli ensemble durante l'ascolto: %s" % ("SI" if self.rx.scan_all else "NO"))
        elif cmd == "channel":                            # Stereo / Left / Right
            v = str(c.get("value", "stereo"))
            v = v if v in ("L", "R", "M") else "stereo"
            if v != self.lettore.canale:
                self.lettore.canale = v
                self.u.log("canale audio: %s" % {"L": "solo sinistro", "R": "solo destro", "M": "mono"}.get(v, "stereo"))
                if isinstance(self.lettore, LettoreLive):
                    self.lettore.aggiorna_live()          # 🎚️ subito, senza ripartire
                elif self.play is not None and self.ultima_richiesta:
                    self.cmd_play(self.ultima_richiesta)  # ffplay riparte con il canale scelto
        elif cmd == "audio_fx":                           # 🎚️ regolazioni del tab "Audio"
            nuovo = dict(Lettore.FX_BASE)
            for k, base in Lettore.FX_BASE.items():
                if k in c:
                    try:
                        nuovo[k] = bool(c[k]) if isinstance(base, bool) else int(round(float(c[k])))
                    except (TypeError, ValueError):
                        pass
            if nuovo != self.lettore.fx:
                eq = any(nuovo[k] != self.lettore.fx.get(k) for k in ("bass", "treble", "norm"))
                self.lettore.fx = nuovo
                self.u.log("regolazioni audio: %s" % ", ".join("%s=%s" % kv for kv in sorted(nuovo.items())))
                if isinstance(self.lettore, LettoreLive):
                    self.lettore.aggiorna_live()          # 🎚️ volume, mute, bilanciamento: subito
                    if eq:
                        self.lettore.riavvia_eq()         # bassi / acuti / normalizza: riparte solo ffmpeg
                elif self.play is not None and self.ultima_richiesta:
                    self.cmd_play(self.ultima_richiesta)  # ffplay riparte con le nuove regolazioni
        elif cmd == "list":
            self.firma_elenco = None
            self.invia_elenco(forza=True)
        elif cmd == "quit":
            self.u.log("uscita richiesta (%s)" % c.get("why", "comando quit"))
            self.attivo = False
        else:
            self.u.log("comando sconosciuto: %s" % cmd)

    def _riga_servizio(self, dest, subch):
        for key, f in self.rx.fic.items():
            if (key[0], key[1]) != dest:
                continue
            for name, sid, kind, sc, kb, prot in f.service_rows({}):
                if sc == subch:
                    return {"name": name, "sid": "%04X" % sid, "kind": kind, "ensemble": f.ens_label,
                            "subch_info": f.subch.get(sc, {})}
        return None

    def cmd_play(self, c):
        if str(c.get("dest", "")) == "ip-radio":
            self.cmd_play_ip(c)
            return
        try:
            dest = _dest(c["dest"])
            subch = int(c["subch"])
        except (KeyError, ValueError, TypeError):
            self.u.ev("error", code="bad_play", msg="Play command needs 'dest' (ip:port) and 'subch'")
            return
        info = self._riga_servizio(dest, subch) or {}
        mp2 = info.get("kind") == "DAB"                   # DAB classico: MPEG Layer II
        self.cmd_stop(False)
        self.ultima_richiesta = dict(c)
        name = c.get("name") or info.get("name") or "subch %d" % subch
        slides_dir = None
        if self.a.slides:
            slides_dir = os.path.join(self.a.slides, _nome_cartella(name))
        if self.rx.cache_dir and not mp2:                 # immagini dalla raccolta in sottofondo (solo DAB+)
            self.pad = PadConDlPlus(None, self.on_text, None, self.on_dlplus)
        else:
            self.pad = PadConDlPlus(slides_dir, self.on_text, self.on_image, self.on_dlplus)
        self.faad = de.FaadDecoder(self.faad_lib) if (self.faad_lib is not None and not mp2) else None
        formato = "mp3" if mp2 else ("wav" if self.faad is not None else "loas")   # ffplay: MP2 con il lettore "mp3"
        if self.a.dump:                                   # prove: audio su file invece che ffplay
            self.dump_fh = open(self.a.dump, "wb")
            fh = self.dump_fh
        elif self.a.no_audio:
            fh = None
        else:
            fh = self.lettore.avvia(formato, udp=c.get("udp"))   # [Superdish 7nov] udp -> mpv del mosaico DAB
        self.rx.imposta_audio(dest, subch, self.pad, self.faad, fh)
        self.rx.vu_cb = (lambda lv: self.u.ev("vu", l=lv)) if self.faad is not None else None
        if mp2:
            self.rx.audio = Mp2Audio(self.pad)
        self.play = {"dest": "%s:%d" % dest, "subch": subch, "name": name, "sid": c.get("sid") or info.get("sid"),
                     "ensemble": info.get("ensemble", ""), "slides_dir": slides_dir}
        self.audio_info_inviata = False
        sci = info.get("subch_info") or {}
        self.u.ev("playing", dest=self.play["dest"], subch=subch, name=name, sid=self.play["sid"],
                  ensemble=self.play["ensemble"], decoder="FAAD2" if self.faad else ("ffmpeg (MP2)" if mp2 else "ffmpeg"),
                  start_cu=sci.get("start"), size_cu=sci.get("size"), protection=sci.get("prot"),
                  slides_dir=slides_dir)
        self.u.log("ascolto: %s (%s, subch %d, %s)" % (name, self.play["dest"], subch,
                                                       "FAAD2" if self.faad else ("MP2 con ffmpeg" if mp2 else "ffmpeg")))
        gia = self.cache.get("%s|%d" % (self.play["dest"], subch), [])
        if gia:                                           # immagini gia' raccolte: subito, dalla piu' vecchia
            self.u.log("immagini gia' raccolte per %s: %d" % (name, len(gia)))
            for n, pth in gia:
                self._mostra_slide(n, pth)

    def cmd_play_ip(self, c):
        try:
            idx = int(c["subch"])
            dst = self.rx.ipr_idx[idx]
        except (KeyError, ValueError, TypeError):
            self.u.ev("error", code="bad_play", msg="IP radio not found")
            return
        r = self.rx.ipr[dst]
        self.cmd_stop(False)
        self.ultima_richiesta = dict(c)
        name = self.rx.ip_nomi.get(dst) or c.get("name") or "%s:%d" % dst
        fh = None
        if self.a.dump:                                   # prove: audio su file invece che ffplay
            self.dump_fh = open(self.a.dump, "wb")
            fh = self.dump_fh
        elif not self.a.no_audio:
            fh = self.lettore.avvia("aac", udp=c.get("udp"))  # [Superdish 7nov] ADTS; udp -> mpv del mosaico DAB
        self.rx.imposta_audio_ip(idx, fh)
        self.pad = None
        self.play = {"dest": "ip-radio", "subch": idx, "name": name, "sid": None, "ensemble": "IP radio (MPE)",
                     "slides_dir": None, "ip": True}
        self.audio_info_inviata = True
        self.u.ev("playing", dest="ip-radio", subch=idx, name=name, sid=None, ensemble="IP radio (MPE)",
                  decoder="ffmpeg", start_cu=None, size_cu=None, protection="MPE PID %d, %s:%d" % (r["pid"], dst[0], dst[1]),
                  slides_dir=None)
        self.u.ev("audio", info=r["info"], decoder="ffmpeg")
        self.u.log("ascolto radio IP: %s (%s:%d, PID %d, %s)" % (name, dst[0], dst[1], r["pid"], r["info"]))

    def cmd_stop(self, avvisa):
        era = self.play
        self.rx.imposta_audio(None, None, None, None, None)
        self.lettore.ferma()
        if self.dump_fh is not None:
            try:
                self.dump_fh.close()
            except BrokenPipeError:
                self.u.log("Audio-uitvoer gesloten tijdens stoppen")
            finally:
                self.dump_fh = None
        self.play = None
        self.pad = None
        if avvisa:
            self.u.ev("stopped", name=(era or {}).get("name"))
            self.u.log("audio fermato")

    # -- callback del PAD ----------------------------------------------------------
    def on_text(self, t):
        self.u.ev("dls", text=t)

    def on_slide_bg(self, dst, sc, name, size, path):
        """Immagine completa di una radio qualsiasi (raccolta in sottofondo, thread principale)."""
        if not path or not os.path.exists(path):
            return
        base, ext = os.path.splitext(path)                # nome unico: molte radio usano sempre rapid.jpg
        self.n_slide = getattr(self, "n_slide", 0) + 1
        nuovo = "%s_%s_%03d%s" % (base, time.strftime("%Y%m%d_%H%M%S"), self.n_slide % 1000, ext)
        try:
            os.replace(path, nuovo)
        except OSError:
            return
        k = "%s:%d|%d" % (dst[0], dst[1], sc)
        lista = self.cache.setdefault(k, [])
        lista.append((name, nuovo))
        while len(lista) > 4:                             # nella cache solo le ultime 4 per radio
            vecchia = lista.pop(0)[1]
            try:
                os.remove(vecchia)
            except OSError:
                pass
        if self.play is not None and k == "%s|%d" % (self.play["dest"], self.play["subch"]):
            self._mostra_slide(name, nuovo)

    def _mostra_slide(self, name, cache_path):
        """Copia l'immagine nella cartella della radio in ascolto e la manda alla GUI."""
        path = cache_path
        d = (self.play or {}).get("slides_dir")
        if d:
            try:
                os.makedirs(d, exist_ok=True)
                path = os.path.join(d, os.path.basename(cache_path))
                if not os.path.exists(path):
                    shutil.copy2(cache_path, path)
            except OSError:
                path = cache_path
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
        self.u.ev("slide", name=name, size=size, path=path)
        self.u.log("immagine: %s (%d byte)" % (name, size))

    def on_image(self, name, size, path):
        if path and os.path.exists(path):
            # molte radio usano sempre lo stesso nome (es. rapid.jpg): nome unico con l'ora, per lo storico
            base, ext = os.path.splitext(path)
            self.n_slide = getattr(self, "n_slide", 0) + 1
            nuovo = "%s_%s_%03d%s" % (base, time.strftime("%Y%m%d_%H%M%S"), self.n_slide % 1000, ext)
            try:
                os.replace(path, nuovo)
                path = nuovo
            except OSError:
                pass
        self.u.ev("slide", name=name, size=size, path=path)
        self.u.log("immagine ricevuta: %s (%d byte)" % (name, size))

    def on_dlplus(self, tags, it, ir):
        self.u.ev("dlplus", tags=tags, item_toggle=it, item_running=ir)

    def on_level(self, peak_l, peak_r, rms_l, rms_r):
        """Livelli audio L/R in dB (da ffplay), per il VU-meter della GUI. Chiamato dal thread del lettore."""
        self.u.ev("level", peak=[peak_l, peak_r], rms=[rms_l, rms_r])

    # -- elenco e statistiche ------------------------------------------------------
    def invia_elenco(self, forza=False):
        ens = []
        firma = []
        rx = self.rx
        for key in sorted(rx.edi):
            ip, port, pid = key
            f = rx.fic[key]
            kbps = dict((sc, n * 8 // 24) for sc, n in rx.subch_bytes[key].items())   # byte ogni 24 ms
            svcs = []
            for name, sid, kind, sc, kb, prot in f.service_rows(kbps):
                svcs.append({"name": name, "sid": "%04X" % sid, "kind": kind, "subch": sc, "kbps": kb, "prot": prot})
            ens.append({"dest": "%s:%d" % (ip, port), "pid": pid, "label": f.ens_label,
                        "eid": ("%04X" % f.eid) if f.eid is not None else None,
                        "frames": rx.frames[key], "fib_err": f.fib_err, "services": svcs})
            firma.append((ip, port, pid, f.ens_label, tuple((s["name"], s["sid"], s["kind"], s["subch"], s["kbps"],
                                                            s["prot"]) for s in svcs)))
        radio_ip = [(r["idx"], dst, r) for dst, r in rx.ipr.items() if r["ok"]]
        if radio_ip:                                      # radio AAC in MPE: un gruppo a parte
            svcs = []
            for idx, dst, r in sorted(radio_ip, key=lambda x: x[0]):
                dt = time.time() - r["t0"] if r["t0"] else 0
                kb = int(r["byte"] * 8 / dt / 1000) if dt > 3 else None
                svcs.append({"name": rx.ip_nomi.get(dst) or "%s:%d" % dst, "sid": None, "kind": "AAC", "subch": idx, "kbps": kb,
                             "prot": r.get("breve", r["info"]), "src": "%s:%d" % dst, "pid": r["pid"]})
            ens.append({"dest": "ip-radio", "pid": svcs[0]["pid"], "label": "IP radio (MPE)", "eid": None,
                        "frames": sum(r["pkt"] for _, _, r in radio_ip), "fib_err": 0, "services": svcs})
            firma.append(("ip-radio", tuple((s["name"], s["subch"], s["kbps"] is not None, s["prot"]) for s in svcs)))
        firma = tuple(firma)
        if firma == self.firma_elenco and not forza:
            return
        self.firma_elenco = firma
        n_svc = sum(len(e["services"]) for e in ens)
        self.u.ev("ensembles", list=ens, count=len(ens), services=n_svc, mpe_pids=sorted(rx.mpe_pids))

    def invia_stats(self):
        rx = self.rx
        d = {"ts_mbps": self.src.mbps(), "resync": self.src.riallineamenti, "mpe_pids": sorted(rx.mpe_pids),
             "ensembles": len(rx.edi)}
        if self.play is not None and self.play.get("ip"):
            dst = rx.ipr_idx.get(self.play["subch"])
            r = rx.ipr.get(dst) or {}
            d.update(playing=self.play["name"], au=r.get("pkt", 0), au_crc=0, superframes=0, sync_skip=0,
                     audio_bytes=rx.audio_bytes, audio_info=r.get("info"), decoder="ffmpeg")
        if self.play is not None and rx.audio is not None:
            st = rx.audio.stats
            rs_corr, rs_fail = st["rs_corr"], st["rs_fail"]
            for key in rx.edi:                            # ETI-NA: anche le correzioni del flusso E1
                if "%s:%d" % (key[0], key[1]) == self.play["dest"]:
                    rs_corr += rx.edi[key].stats["rs_corr"]
                    rs_fail += rx.edi[key].stats["rs_fail"]
            d.update(rs_corr=rs_corr, rs_fail=rs_fail)
            d.update(playing=self.play["name"], superframes=st["superframes"], au=st["au"], au_crc=st["au_crc"],
                     au_bad=st["au_bad"], sync_skip=st["sync_skip"], audio_bytes=rx.audio_bytes,
                     audio_info=rx.audio.info, decoder="FAAD2" if self.faad else "ffmpeg")
            if self.faad is not None and self.faad.errors:
                d["faad_errors"] = dict(self.faad.errors)
            if self.pad is not None:
                ps = self.pad.stats
                d.update(dls_seg=ps["dls_seg"], dls_crc=ps["dls_crc"], dlplus=ps["dlplus"],
                         mot_groups=ps["mot_groups"], mot_crc=ps["mot_crc"], slides=ps["mot_objects"])
            for key in rx.edi:
                if "%s:%d" % (key[0], key[1]) == self.play["dest"]:
                    est = rx.edi[key].stats
                    d.update(eti_frames=rx.frames[key], fib_err=rx.fic[key].fib_err,
                             edi_lost=est["pf_crc"] + est["pf_lost"] + est["af_crc"])
                    break
        if d.get("playing"):
            keys = ("rs_fail", "au_crc", "au_bad", "sync_skip", "edi_lost", "resync", "faad_errors")
            diag = {k: d.get(k, 0) for k in keys}
            if diag != getattr(self, "_vh_diag", None):
                self._vh_diag = diag
                print("[DAB DIAG]", diag, file=sys.stderr, flush=True)
        self.u.ev("stats", **d)

    # -- ciclo principale ----------------------------------------------------------
    def run(self):
        self.u.ev("hello", version=VERSION, engine="dab_engine.py", python="%d.%d" % sys.version_info[:2],
                  bits=struct.calcsize("P") * 8)
        self.u.log("servizio DAB v%s avviato (Python %d.%d, %d bit)" % (
            VERSION, sys.version_info[0], sys.version_info[1], struct.calcsize("P") * 8))
        self.prepara_decoder()
        if self.rx.eti:
            self.u.log("ETI nel PID: %s" % ", ".join("%d (%s%s)" % (pid, m.upper(), (", scostamento %d" % o) if m == "na" else "")
                                                       for pid, (m, o) in sorted(self.rx.eti.items())))
        threading.Thread(target=self.leggi_stdin, daemon=True).start()
        try:
            while self.attivo:
                while True:                               # prima i comandi della GUI
                    try:
                        c = self.comandi.get_nowait()
                    except queue.Empty:
                        break
                    self.esegui(c)
                if not self.attivo:
                    break
                if self.src.edi:                          # [DVB-NET edi://]
                    for p in self.src.pacchetti():
                        self.rx.feed_edi(self.src.edi_dst, self.src.edi_pid, p)
                elif self.src.dvbnet:                     # [DVB-NET dvbnet://]
                    for dg in self.src.pacchetti():
                        self.rx.feed_ip(dg, self.src.dvbnet_pid)
                else:
                    for pkt in self.src.pacchetti():
                        self.rx.feed_ts(pkt)
                adesso = time.time()
                if self.rx.audio_err:
                    if isinstance(self.lettore, LettoreLive) and self.lettore.filtro_rotto and self.ultima_richiesta:
                        # 🎚️ il percorso in diretta non funziona su questo PC: lettore di prima (con ripartenza)
                        self.u.log("regolazioni in diretta non disponibili: torno al lettore classico")
                        vecchio = self.lettore
                        vecchio.ferma()
                        self.lettore = Lettore(self.a.ffplay, self.u, self.on_level)
                        self.lettore.canale, self.lettore.fx = vecchio.canale, dict(vecchio.fx)
                        self.cmd_play(self.ultima_richiesta)
                    elif self.lettore.filtro_rotto and self.lettore.fx_attivi() and self.ultima_richiesta:
                        # ffplay non accetta le regolazioni audio: si riparte senza, l'audio e' piu' importante
                        self.u.log("ffplay non accetta le regolazioni audio: riparto senza")
                        self.u.ev("error", code="audio_fx", msg="Audio settings not supported by this ffplay: reset")
                        self.lettore.fx = dict(Lettore.FX_BASE)
                        self.cmd_play(self.ultima_richiesta)
                    elif self.lettore.filtro_rotto and self.lettore.usa_filtro and self.ultima_richiesta:
                        # ffplay non accetta il filtro dei livelli: si riparte senza, l'audio e' piu' importante
                        self.u.log("ffplay senza filtro dei livelli: riparto senza VU-meter")
                        self.lettore.usa_filtro = False
                        self.cmd_play(self.ultima_richiesta)
                    else:
                        self.u.log("uscita audio interrotta: %s" % self.rx.audio_err)
                        self.u.ev("error", code="audio_out", msg="Audio-uitvoer gesloten (zie /tmp/vhretrodab_gst.log)")
                        self.cmd_stop(True)
                if self.play is not None and not self.audio_info_inviata and self.rx.audio is not None \
                        and self.rx.audio.info:
                    self.audio_info_inviata = True
                    self.u.ev("audio", info=self.rx.audio.info, decoder="FAAD2" if self.faad else "ffmpeg")
                if adesso - self.t_elenco >= 1.0:
                    self.t_elenco = adesso
                    self.invia_elenco()
                if adesso - self.t_stats >= 1.0:
                    self.t_stats = adesso
                    self.invia_stats()
        except KeyboardInterrupt:
            pass
        finally:
            self.cmd_stop(False)
            self.src.chiudi()
            self.u.ev("bye")


def main():
    ap = argparse.ArgumentParser(description="DAB/DAB+ service for the GUI (JSON lines on stdin/stdout)")
    ap.add_argument("--source", default="tcp://127.0.0.1:8080", help="tcp://IP:port, udp://@IP:port, edi://@IP:port or dvbnet://dvb0_0?pid=101 (DVB-NET)")
    ap.add_argument("--file", default="", help="read a .ts file instead (tests)")
    ap.add_argument("--realtime", type=float, default=0.0, help="with --file: send at this speed in Mbit/s")
    ap.add_argument("--pid", default="auto", help="MPE PID (default: auto)")
    ap.add_argument("--eti", default="", help="PIDs carrying ETI directly, e.g. 1062:na:12,1063:na:12 or 7031:ni")
    ap.add_argument("--no-eti-auto", action="store_true", help="do not look for ETI PIDs automatically")
    ap.add_argument("--ffplay", default=_ffplay_da_cfg(), help="path of ffplay.exe (default: signal_analyzer.cfg)")
    ap.add_argument("--decoder", default="auto", choices=("auto", "faad", "ffmpeg"))
    ap.add_argument("--faad-lib", default="", help="path of libfaad-2.dll")
    ap.add_argument("--slides", default="", help="base folder for slideshow images (one subfolder per radio)")
    ap.add_argument("--no-slide-cache", action="store_true", help="no background slides of the other radios (set-top box)")
    ap.add_argument("--dump", default="", help="tests: write the audio to this file instead of ffplay")
    ap.add_argument("--no-audio", action="store_true", help="tests: decode without playing")
    a = ap.parse_args()
    from image_profile import use_timed_pcm
    if not a.file and use_timed_pcm():
        try:
            path = "/proc/sys/net/core/rmem_max"
            with open(path) as f:
                old = int(f.read().strip())
            if old < 8388608:
                with open(path, "w") as f:
                    f.write("8388608\n")
                print("[DAB] UDP rmem_max: %d -> 8388608" % old, file=sys.stderr, flush=True)
        except (OSError, ValueError) as error:
            print("[DAB] UDP buffer: %s" % error, file=sys.stderr, flush=True)
    Servizio(a, Uscita()).run()


if __name__ == "__main__":
    main()
