# -*- coding: utf-8 -*-
"""
PantaSat DAB - plugin Enigma2 (prima versione di prova, 10 nov 2026)

Elenco radio dai file JSON (uno per transponder) nella cartella del plugin.
OK = ascolto: motore DAB (edi:// via DVB-NET del kernel) -> AAC -> dvbaudiosink (hardware).
Se la radio e' su un altro transponder e il JSON ha il canale collegato ("sref"),
il plugin cambia canale da solo prima di partire.
GIALLO = collega il canale in visione al transponder della radio selezionata.
Testi dell'interfaccia in inglese, commenti e log in italiano.
"""
from ..i18n import tr
import fcntl
import glob
import json
import os
import re
import queue
import shutil
import signal
import struct
import subprocess
import threading
import time

from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.MenuList import MenuList
from Components.Pixmap import Pixmap
from Plugins.Plugin import PluginDescriptor
from Screens.Screen import Screen
from Screens.ChoiceBox import ChoiceBox
from Screens.MessageBox import MessageBox
from Screens.InputBox import InputBox
from Components.Input import Input
from enigma import eDVBDB, eDVBVolumecontrol, ePicLoad, eServiceReference, eTimer, iPlayableService, getDesktop

QUI = os.path.dirname(os.path.abspath(__file__))
FIFO = "/tmp/vhretrodab_dab_audio"
ELENCHI = os.path.join(QUI, "elenchi")                   # elenchi radio (un JSON per transponder)
SLIDES = "/tmp/vhretrodab_slides"                           # immagini dello slideshow (in RAM, si cancellano)
import sys as _sys
if QUI not in _sys.path:
    _sys.path.insert(0, QUI)
from .. import online_lists
from . import manual_tuning
from . import vista                                              # grafica delle schermate e barre (vista.py)
SLIDE_W, SLIDE_H = vista.SLIDE_W, vista.SLIDE_H           # immagine grande nella schermata nuova
PYTHON = shutil.which("python3") or "/usr/bin/python3"
NET_ADD_IF = 0xC0066F34                                   # _IOWR('o', 52, struct dvb_net_if)
NET_REMOVE_IF = 0x00006F35                                # _IO('o', 53)
NET_DEV = "/dev/dvb/adapter0/net0"
PID_DAB = 101                                             # PID DAB per la scansione (7.0E 12567 V); ricerca automatica: piu' avanti


TOLLERANZA_MHZ = 4                                        # stesso transponder anche se l'aggancio differisce di qualche MHz


def trova_elenco(cartella_elenchi, sat, freq, pol):
    """Elenco JSON gia' esistente per lo stesso satellite e polarita' (con lo stream MIS) e frequenza entro
    +-TOLLERANZA_MHZ: (percorso, frequenza dell'elenco), oppure None."""
    import glob as _glob
    migliore = None
    for fj in _glob.glob(os.path.join(cartella_elenchi, "*.json")):
        try:
            with open(fj, "r", encoding="utf-8") as f:
                t = json.load(f).get("transponder", {})
            if str(t.get("sat")) != str(sat) or str(t.get("pol")).upper() != str(pol).upper():
                continue
            scarto = abs(float(t.get("freq")) - float(freq))
        except Exception:
            continue
        if scarto <= TOLLERANZA_MHZ and (migliore is None or scarto < migliore[0]):
            migliore = (scarto, fj, t.get("freq"))
    return (migliore[1], migliore[2]) if migliore else None


FREQUENZE = os.path.join(QUI, "frequenze.cache")           # frequenze per la sintonia dal plugin (canali_dab.prepara_frequenze)


def prepara_frequenze(forza=False):
    """Transponder e segnaposto in lamedb per le frequenze di transponder_dab.txt (fuori dal bouquet).
    Si rifa' solo se manca frequenze.json o se transponder_dab.txt / radio_ip.txt sono piu' nuovi."""
    try:
        fatto = os.path.getmtime(FREQUENZE)
        sorgenti = max(os.path.getmtime(n) for n in (os.path.join(QUI, "transponder_dab.txt"),
                       os.path.join(QUI, "radio_ip.txt"), online_lists.CACHE, manual_tuning.PATH) if os.path.exists(n))
        if not forza and fatto >= sorgenti:
            return
    except (OSError, ValueError):
        pass
    import sys
    if QUI not in sys.path:
        sys.path.insert(0, QUI)
    from . import canali_dab
    db = eDVBDB.getInstance()
    try:
        db.saveServicelist()                              # prima la lista in memoria su file
    except Exception as ex:
        log("saveServicelist: %s" % ex)
    r = canali_dab.prepara_frequenze()
    if not r.get("ok"):
        raise RuntimeError(r.get("msg","Frequenties niet voorbereid"))
    db.reloadServicelist()
    log("frequenze per la sintonia: %s" % {k: v for k, v in r.items() if k not in ("dettagli", "righe")})


def leggi_frequenze():
    try:
        with open(FREQUENZE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def tuning_for_transponder(transponder, rows=None):
    """Match a scanned package to its closest known tuning definition.
    Exact satellite and polarization/ISI are required; never guess tied references.
    """
    if not isinstance(transponder, dict):
        return None
    try:
        sat = str(transponder["sat"]).upper()
        pol = str(transponder["pol"]).upper()
        khz = int(round(float(transponder["freq"]) * 1000))
        if khz <= 0 or not re.fullmatch(r"[HVLR](?:-IS[0-9]+)?", pol):
            return None
    except (KeyError, ValueError, TypeError, OverflowError):
        return None
    candidates = []
    for row in leggi_frequenze() if rows is None else rows:
        try:
            if str(row["sat"]).upper() != sat or str(row["pol"]).upper() != pol:
                continue
            distance = abs(int(row["khz"]) - khz)
            if distance <= TOLLERANZA_MHZ * 1000 and str(row.get("sref") or "").startswith("1:0:"):
                candidates.append((distance, row))
        except (KeyError, ValueError, TypeError, OverflowError):
            continue
    if not candidates:
        return None
    best = min(distance for distance, row in candidates)
    nearest = [row for distance, row in candidates if distance == best]
    if len({sref_corto(row["sref"]) for row in nearest}) != 1:
        return None
    return nearest[0]


def frontend_locked(session):
    """True/False if the driver reports lock, None if it supplies no status."""
    try:
        service = session.nav.getCurrentService()
        frontend = service and service.frontendInfo()
        status = frontend and frontend.getFrontendStatus()
        if isinstance(status, dict) and "tuner_locked" in status:
            return bool(status["tuner_locked"])
    except Exception:
        pass
    return None


def active_demux(session):
    try:
        service = session.nav.getCurrentService()
        stream = service and service.stream()
        data = stream and stream.getStreamingData()
        number = int(data.get("demux", -1))
        if 0 <= number <= 63 and os.path.exists("/dev/dvb/adapter0/demux%d" % number):
            return number
    except Exception:
        pass
    return 0


def log(msg):
    print("[PantaSatDAB] %s" % msg)                       # finisce nel log di Enigma2


# ----------------------------------------------------------------------------
# DVB-NET: il kernel spacchetta l'MPE del PID DAB (provato con dvbnet_prova.py)
# ----------------------------------------------------------------------------

def _sh(c):
    subprocess.call(c, shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def senza_dvbnet():
    return True

def interfacce_dvb():
    return []

def dvbnet_pulisci():
    # Embedded mode reads from its own demux bridge; no system network changes.
    return


def dvbnet_crea(pid):
    """Crea e accende l'interfaccia DVB-NET sul PID. Restituisce il nome (es. dvb0_0)."""
    fd = os.open(NET_DEV, os.O_RDWR)
    buf = bytearray(struct.pack("<HHBx", pid, 0, 0))  # feedtype 0 = MPE
    try:
        fcntl.ioctl(fd, NET_ADD_IF, buf, True)
    finally:
        os.close(fd)
    num = struct.unpack("<HHBx", buf)[1]
    nomi = [n for n in interfacce_dvb() if n.endswith("_%d" % num)]
    ifc = nomi[0] if nomi else "dvb0_%d" % num
    _sh("ip link set %s address 02:00:00:00:00:01" % ifc)   # senza MAC non si accende
    _sh("ip link set %s up" % ifc)
    _sh("ip addr add 10.99.0.1/24 dev %s" % ifc)
    _sh("ip link set %s promisc on" % ifc)
    _sh("echo 0 > /proc/sys/net/ipv4/conf/all/rp_filter")
    _sh("echo 0 > /proc/sys/net/ipv4/conf/%s/rp_filter" % ifc)
    log("interfaccia DVB-NET %s creata sul PID %d" % (ifc, pid))
    return ifc


def pulisci_processi_vecchi():
    """Ferma i programmi del plugin rimasti accesi (es. dopo il riavvio della grafica restano orfani:
    11 nov, due ponti sullo stesso PID = pacchetti doppi = audio a scatti). SIGTERM: il ponte libera i filtri."""
    nomi = ("ponte_demux.py", "dab_service.py", "scansiona.py", "trova_pid.py")
    fermati = []
    for d in os.listdir("/proc"):
        if not d.isdigit() or int(d) == os.getpid():
            continue
        try:
            with open("/proc/%s/cmdline" % d, "rb") as f:
                cmd = f.read().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        nostro_gst = ("gst-launch-1.0" in cmd and "fdsrc" in cmd and ("dvbaudiosink" in cmd or "alsasink" in cmd)) \
            or ("ffmpeg" in cmd and "-f loas" in cmd and "pantasat" in cmd)   # lettore audio del plugin
        if (QUI in cmd and any(n in cmd for n in nomi)) or (FIFO in cmd and nostro_gst):
            try:
                os.kill(int(d), signal.SIGTERM)
                fermati.append(d)
            except OSError:
                pass
    if fermati:
        log("processi vecchi fermati: %s" % ", ".join(fermati))
        time.sleep(0.5)                                   # tempo per liberare i filtri del demux
    return fermati


def env_figli():
    """Ambiente per i programmi lanciati dal plugin: senza LD_PRELOAD (libopen.so di Enigma2)."""
    env = dict(os.environ)
    env.pop("LD_PRELOAD", None)
    return env


def sref_corto(s):
    """Confronto dei canali sui primi 10 campi (senza nome)."""
    return ":".join((s or "").split(":")[:10]).upper().rstrip(":")


def stesso_transponder(a, b):
    """True se i due canali sono sullo stesso transponder (campi tsid:onid:namespace)."""
    ca, cb = (a or "").upper().split(":"), (b or "").upper().split(":")
    return len(ca) > 6 and ca[4:7] == cb[4:7]


# ----------------------------------------------------------------------------
# Bouquet "DAB+ Radio": zapping su una radio della lista canali normale = il plugin si apre e la fa sentire
# ----------------------------------------------------------------------------

MAPPA_RADIO = os.path.join(QUI, "bouquet_radio.map")      # canale -> radio (scritta da canali_dab.bouquet_radio)
FINESTRA_RADIO = False                                     # finestra a schermo intero (nome, immagine, testo) nell'ascolto dalla lista canali
_zap = {"session": None, "timer": None, "sref": None, "giri": 0, "ignora": 0.0, "aperto": False, "sfondo": None,
        "mappa": {}, "mtime": None}


def bouquet_radio_presente(etc="/etc/enigma2"):
    """True se il bouquet "DAB+ Radio" c'e' davvero nella lista canali di QUESTO decoder (file del bouquet e
    riga in bouquets.tv). La mappa da sola non basta: sta nella cartella del plugin e viaggia con lui."""
    for ext in ("tv", "radio"):                           # un solo bouquet "DAB+", nella lista TV o Radio
        nome = "userbouquet.vhretrodab_dab." + ext
        try:
            if not os.path.exists(os.path.join(etc, nome)):
                continue
            with open(os.path.join(etc, "bouquets." + ext), "r", encoding="utf-8", errors="replace") as f:
                if nome in f.read():
                    return True
        except OSError:
            continue
    return False


def mappa_radio():
    """La mappa si rilegge solo se il file e' cambiato. Senza il bouquet vero la mappa non vale (vuota)."""
    if not bouquet_radio_presente():
        _zap["mappa"], _zap["mtime"] = {}, None
        return _zap["mappa"]
    try:
        mt = os.path.getmtime(MAPPA_RADIO)
    except OSError:
        _zap["mappa"], _zap["mtime"] = {}, None
        return _zap["mappa"]
    if mt != _zap["mtime"]:
        try:
            with open(MAPPA_RADIO, "r", encoding="utf-8") as f:
                _zap["mappa"] = json.load(f)
            log("bouquet radio: %d canali nella mappa" % len(_zap["mappa"]))
        except Exception as ex:
            log("bouquet_radio.map non leggibile: %s" % ex)
            _zap["mappa"] = {}
        _zap["mtime"] = mt
    return _zap["mappa"]


def _standby():
    try:
        from Screens import Standby
        return bool(Standby.inStandby)
    except Exception:
        return False


def _current_key():
    if _zap["session"] is None or _standby():
        return ""
    ref = _zap["session"].nav.getCurrentlyPlayingServiceReference()
    return sref_corto(ref.toString()) if ref else ""


def _zap_monitor():
    # A placeholder DVB radio may not emit evStart on every image.
    # Check only our map, never start or tune an ordinary service.
    try:
        if _zap["aperto"]:
            return
        key = _current_key()
        key = key if key in mappa_radio() else None
        if key != _zap["sref"]:
            _zap_controlla()
    except Exception as ex:
        log("DAB monitor: %s" % ex)


def _zap_evento(ev):
    """Cambio canale di Enigma2. Radio del bouquet "DAB+ Radio": l'ascolto parte in sottofondo, senza aprire
    il plugin (i tasti restano quelli normali di Enigma2). Qualsiasi altro canale: l'ascolto si ferma."""
    if _zap["session"] is None or _zap["aperto"]:
        return
    try:
        if ev in (iPlayableService.evEnd, getattr(iPlayableService, "evStopped", -99)):
            _zap["timer"].stop()
            if _zap["sfondo"] is not None:
                _zap["sfondo"].ferma()
            _zap["sref"] = None
        elif ev == iPlayableService.evStart:
            _zap_controlla()
    except Exception as ex:
        log("DAB zapping: %s" % ex)


def _zap_controlla():
    if _zap["aperto"] or _zap["session"] is None:
        return
    chiave = _current_key()
    radio = mappa_radio().get(chiave)
    key = chiave if radio else None
    if key == _zap["sref"]:
        return
    vicino = stesso_transponder(key, _zap["sref"])
    _zap["timer"].stop()
    if _zap["sfondo"] is not None:
        _zap["sfondo"].ferma()
    _zap["sref"] = key
    if radio:
        _zap["timer"].start(800 if vicino else 2500, True)
        diario("DAB gekozen: %s" % radio.get("name"))


def _zap_apri():
    """Timer dopo lo zapping: se si e' ancora sulla stessa radio, parte l'ascolto in sottofondo."""
    try:
        s = _zap["session"]
        chiave = _current_key()
        if _zap["aperto"]:
            return
        radio = mappa_radio().get(chiave) if (chiave and chiave == _zap["sref"]) else None
        if not radio:
            if _zap["sfondo"] is not None:
                _zap["sfondo"].nascondi()                 # non si e' (piu') su una radio: via la finestra
            return
        try:
            if s.nav.getRecordings():
                diario("DAB achtergrondaudio niet gestart: opname actief")
                return
        except (AttributeError, TypeError):
            pass
        if _zap["sfondo"] is None:
            _zap["sfondo"] = AscoltoSfondo(s)
        old = _zap["sfondo"].chiusura
        if old is not None and old.is_alive():
            _zap["timer"].start(250, True)
            return
        _zap["sfondo"].avvia(radio, chiave)
    except Exception as ex:
        log("ascolto dallo zapping non riuscito: %s" % ex)


_AUDIO = {"loas": None, "modo": None}


def _gst_ha(elemento):
    try:
        return subprocess.run(["gst-inspect-1.0", elemento], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              env=env_figli(), timeout=10).returncode == 0
    except Exception:
        return False


def modo_dabplus():
    from .audio import choose_mode
    if _AUDIO["modo"] is None:
        _AUDIO["modo"] = choose_mode(_gst_ha)
    return _AUDIO["modo"]

def comando_audio(parser, adts=False):
    from .audio import make_command
    return make_command(parser, adts, FIFO, _gst_ha, modo_dabplus())


def decoder_motore(s, ip_radio):
    # FAAD2 nel motore solo per il DAB+ quando l'immagine lo richiede (vedi modo_dabplus)
    if s.get("kind") != "DAB" and not ip_radio and modo_dabplus() == "faad":
        return "faad"
    return "ffmpeg"


def diario(msg):
    """Diario dell'ascolto dalla lista canali (per le prove): /tmp/vhretrodab_sfondo.log, con l'ora."""
    try:
        f = "/tmp/vhretrodab_sfondo.log"
        modo = "w" if (os.path.exists(f) and os.path.getsize(f) > 300000) else "a"
        with open(f, modo, encoding="utf-8") as d:
            d.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    except OSError:
        pass


def schermo_libero(session):
    """True se sullo schermo c'e' solo la TV (InfoBar), senza menu, lista canali o altre schermate."""
    try:
        from Screens.InfoBar import InfoBar
        return InfoBar.instance is not None and session.current_dialog is InfoBar.instance
    except Exception:
        return True


class FinestraRadio(Screen):
    """Finestra passiva a schermo intero durante l'ascolto dalla lista canali: nome della radio, immagine
    (slideshow) e testo (DLS). Non prende i tasti; sta sotto alle altre schermate (barra info, lista canali)."""

    skin = vista.SKIN_FINESTRA

    def __init__(self, session):
        Screen.__init__(self, session)
        self.sw, self.sh = vista.WIN_SLIDE_W, vista.WIN_SLIDE_H
        self["band"] = Label("")
        self["name"] = Label("")
        self["where"] = Label("")
        self["text"] = Label("")
        self["slide"] = Pixmap()
        for k in range(vista.NBAR):
            self["vu%d" % k] = Label("")
        self.barre = vista.Barre(self, vista.WIN_VU)
        self.corrente = None
        self.picload = ePicLoad()
        self.picload.PictureData.get().append(self.pronta)
        self.onHide.append(self.barre.ferma)
        self.onShow.append(self.barre.avvia)

    def dettagli(self, dove, banda):
        self["where"].setText(dove or "")
        self["band"].setText(banda or "")

    def logo(self):
        try:
            self.picload.setPara((self.sw, self.sh, 1, 1, False, 1, vista.PANEL))
            self.picload.startDecode(vista.LOGO)
        except Exception as ex:
            log("logo non mostrato: %s" % ex)

    def radio(self, nome):
        self["name"].setText(nome or "")
        self["text"].setText("")
        self["where"].setText("")
        self.corrente = None
        self.logo()                                       # finche' non arriva l'immagine della radio
        self.barre.azzera()
        if schermo_libero(self.session):                  # con menu o lista canali aperti si mostra dopo
            self.show()

    def testo(self, t):
        self["text"].setText(t or "")

    def immagine(self, path):
        if not os.path.exists(path):
            return
        vecchia, self.corrente = self.corrente, path
        if vecchia and vecchia != path:
            try:
                os.remove(vecchia)                        # si tiene solo l'immagine in mostra
            except OSError:
                pass
        try:
            self.picload.setPara((self.sw, self.sh, 1, 1, False, 1, vista.PANEL))
            self.picload.startDecode(path)
        except Exception as ex:
            log("immagine non mostrata %s: %s" % (path, ex))

    def pronta(self, info=None):
        ptr = self.picload.getData()
        diario("immagine pronta per lo schermo: %s (%s)" % (self.corrente, "ok" if ptr is not None else "NON decodificata"))
        if ptr is not None:
            self["slide"].instance.setPixmap(ptr)
            self["slide"].show()


class AscoltoSfondo:
    """Ascolto di una radio scelta dalla lista canali di Enigma2: motore e audio in sottofondo, senza la
    schermata del plugin (stessa catena di PantaSatDAB.avvia). Uno solo per volta, e mai insieme al plugin."""

    def __init__(self, session):
        self.session = session
        self.pm = self.pp = self.pg = None                # motore, ponte demux -> UDP, GStreamer
        self.ifc = None                                   # (transponder, PID) dell'interfaccia DVB-NET accesa
        self.sref = None                                  # canale della radio in ascolto
        self.nome = ""
        self.play_attesa = None
        self.eventi = queue.Queue()
        self.chiusura = None                              # thread che sta fermando i programmi di prima
        self.finestra = None
        self.timer = eTimer()
        self.timer.callback.append(self.leggi_eventi)
        self.timer_vol = eTimer()
        self.timer_vol.callback.append(self.volume)

    def annuncia(self, nome):
        """Cambio radio: subito la cornice col logo e il nome nuovo (la finestra non si chiude tra due radio)."""
        if FINESTRA_RADIO:
            try:
                if self.finestra is None:
                    self.finestra = self.session.instantiateDialog(FinestraRadio)
                self.finestra.radio(nome)
            except Exception as ex:
                log("finestra radio non mostrata: %s" % ex)

    def nascondi(self):
        if self.finestra is not None:
            try:
                self.finestra.hide()
            except Exception:
                pass

    @staticmethod
    def trova(radio):
        """(ensemble, radio) dell'elenco JSON che corrispondono alla voce della mappa."""
        with open(os.path.join(ELENCHI, str(radio.get("file"))), "r", encoding="utf-8") as f:
            d = json.load(f)
        for e in d.get("ensembles", []):
            if str(e.get("dest")) != str(radio.get("dest")):
                continue
            for s in e.get("services", []):
                if radio.get("src"):
                    uguale = s.get("src") == radio["src"]
                else:
                    uguale = s.get("subch") == radio.get("subch") and s.get("sid") == radio.get("sid")
                if uguale:
                    return e, s
        return None, None

    def avvia(self, radio, sref):
        self.ferma(tieni_finestra=True)                   # la cornice resta a schermo: niente sparizione al cambio radio
        if self.chiusura is not None:                     # i programmi di prima devono aver liberato tubo e filtri
            self.chiusura.join(4)
            self.chiusura = None
        try:
            e, s = self.trova(radio)
            if s is None:
                log("sottofondo: %s non e' piu' negli elenchi (rifare il bouquet radio)" % radio.get("name"))
                return
            ip_radio = e.get("dest") == "ip-radio"            # radio IP (AAC in MPE): ogni radio ha il suo PID
            pid = int((s.get("pid") if ip_radio else None) or e.get("pid") or 101)
            eti = str(e.get("dest", "")).startswith("pid:")   # ETI nel PID: ponte demux -> UDP, niente DVB-NET
            via_ts = eti or ip_radio or e.get("via") == "ts" or senza_dvbnet()
            tp = ":".join(sref.split(":")[4:7])
            if via_ts:
                if interfacce_dvb():
                    dvbnet_pulisci()
                self.ifc = None
            elif self.ifc != (tp, pid) or not interfacce_dvb():
                dvbnet_pulisci()
                dvbnet_crea(pid)
                self.ifc = (tp, pid)
            env = env_figli()                             # senza LD_PRELOAD (libopen.so di Enigma2)
            if os.path.exists(FIFO):
                os.remove(FIFO)
            os.mkfifo(FIFO)
            parser = "mpegaudioparse" if s.get("kind") == "DAB" else "aacparse"
            gst = comando_audio(parser, adts=ip_radio)
            glog = open("/tmp/vhretrodab_gst.log", "wb")
            self.pg = subprocess.Popen(gst, shell=True, preexec_fn=os.setsid, stdout=glog, stderr=glog, env=env)
            sorgente = ("udp://@127.0.0.1:5567") if via_ts else ("edi://@%s?pid=%d" % (e["dest"], pid))
            cmd = [PYTHON, "-u", os.path.join(QUI, "dab_service.py"), "--source", sorgente,
                   "--dump", FIFO, "--decoder", decoder_motore(s, ip_radio), "--slides", SLIDES, "--no-slide-cache"]
            if eti:
                cmd += ["--eti", "%d:%s" % (pid, e.get("eti") or "ni")]
            if via_ts:
                self.pp = subprocess.Popen([PYTHON, "-u", os.path.join(QUI, "ponte_demux.py"), "--pid", str(pid),
                                            "--porta", "5567", "--demux", str(active_demux(self.session))], cwd=QUI, stdout=subprocess.DEVNULL,
                                           stderr=open("/tmp/vhretrodab_ponte.log", "wb"), env=env)
            self.pm = subprocess.Popen(cmd, cwd=QUI, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=open("/tmp/vhretrodab_engine.log", "wb"), env=env)
            play = {"cmd": "play", "dest": e["dest"], "subch": s["subch"], "name": s["name"], "sid": s.get("sid")}
            if ip_radio:
                play["src"] = s.get("src")                # il "play" parte all'evento "ensembles"
                self.play_attesa = play
            elif s.get("kind") == "DAB":
                self.play_attesa = play                   # DAB classico: prima il motore legge l'ensemble
            else:
                self.pm.stdin.write((json.dumps(play) + "\n").encode())
                self.pm.stdin.flush()
            threading.Thread(target=self._lettore, args=(self.pm, self.eventi), daemon=True).start()
            self.sref, self.nome = sref, s["name"]
            self.timer.start(500, False)
            log("sottofondo: ascolto di %s (%s)" % (s["name"], sorgente))
            diario("==== ascolto di %s (%s)" % (s["name"], sorgente))
            if FINESTRA_RADIO:
                try:
                    if self.finestra is None:
                        self.finestra = self.session.instantiateDialog(FinestraRadio)
                    self.finestra.radio(s["name"])
                    self.finestra.dettagli(vista.dove(radio.get("file"), e, s),
                                           "MPE radio via satellite" if ip_radio else "DAB+ via satellite")
                except Exception as ex:
                    log("finestra radio non mostrata: %s" % ex)
        except Exception as ex:
            log("sottofondo: errore di avvio: %s" % ex)
            self.ferma()

    @staticmethod
    def _lettore(p, coda):
        """Thread: legge gli eventi JSON del motore (la GUI li prende col timer)."""
        for riga in iter(p.stdout.readline, b""):
            try:
                coda.put(json.loads(riga.decode("utf-8", "replace")))
            except ValueError:
                continue

    def leggi_eventi(self):
        try:
            ref = self.session.nav.getCurrentlyPlayingServiceReference()
            if _zap["aperto"] or sref_corto(ref.toString() if ref else "") != self.sref:
                self.ferma()                              # canale cambiato o spento (es. standby): stop
                return
        except Exception:
            pass
        if self.finestra is not None and FINESTRA_RADIO:
            # come in PantaSat SDR Radio: la finestra si vede solo con la TV libera (niente menu, lista canali...)
            try:
                libero = schermo_libero(self.session)
                if libero and not self.finestra.shown:
                    self.finestra.show()
                elif not libero and self.finestra.shown:
                    self.finestra.hide()
            except Exception as ex:
                log("finestra radio: %s" % ex)
        while True:
            try:
                ev = self.eventi.get_nowait()
            except queue.Empty:
                break
            tipo = ev.get("ev")
            if tipo in ("dls", "slide", "audio", "error", "playing", "stopped"):
                diario("%s %s" % (tipo, ev.get("text") or ev.get("path") or ev.get("info") or ev.get("msg") or ev.get("name") or ""))
            if tipo == "dls":
                if self.finestra is not None:
                    self.finestra.testo(ev.get("text"))
            elif tipo == "slide" and ev.get("path"):
                if self.finestra is not None and FINESTRA_RADIO:
                    self.finestra.immagine(ev["path"])
                else:
                    try:
                        os.remove(ev["path"])             # senza finestra le immagini non servono
                    except OSError:
                        pass
            elif tipo == "audio":
                self.timer_vol.start(1000, True)          # volume di Enigma2 al decodificatore appena partito
                log("sottofondo: audio partito (%s)" % ev.get("info"))
                if self.finestra is not None and ev.get("info"):
                    self.finestra["where"].setText(self.finestra["where"].getText() + "\n" + str(ev.get("info")))
            elif tipo == "vu":
                if self.finestra is not None:
                    self.finestra.barre.vu(ev.get("l"))
            elif tipo == "stats":
                if self.finestra is not None:
                    self.finestra.barre.dati(ev.get("audio_bytes"))
            elif tipo == "ensembles" and self.play_attesa is not None and self.pm is not None:
                pa = self.play_attesa
                for en in ev.get("list", []):
                    if pa.get("src") and en.get("dest") == "ip-radio":     # radio IP: si cerca l'indirizzo
                        trovata = [sv for sv in en.get("services", []) if sv.get("src") == pa["src"]]
                        if not trovata:
                            continue
                        pa = dict(pa, subch=trovata[0].get("subch"))
                        pa.pop("src", None)
                        self.play_attesa = pa
                    if str(en.get("dest")) == str(pa["dest"]) and any(sv.get("subch") == pa["subch"]
                                                                      for sv in en.get("services", [])):
                        self.play_attesa = None
                        try:
                            self.pm.stdin.write((json.dumps(pa) + "\n").encode())
                            self.pm.stdin.flush()
                        except Exception as ex:
                            log("sottofondo: play non inviato: %s" % ex)
                        break
            elif tipo == "error":
                log("sottofondo: errore del motore: %s" % ev.get("msg"))
        for name, proc in (("engine", self.pm), ("audio", self.pg), ("demux", self.pp)):
            if proc is not None and proc.poll() is not None:
                diario("%s gestopt: code %s" % (name, proc.returncode))
                self.ferma()
                break

    def volume(self):
        try:
            vc = eDVBVolumecontrol.getInstance()
            vol = vc.getVolume()
            try:
                vc.setVolume(vol, vol)
            except TypeError:
                vc.setVolume(vol)
        except Exception as ex:
            log("volume non riapplicato: %s" % ex)

    def ferma(self, aspetta=False, tieni_finestra=False):
        """Ferma tutto senza bloccare lo zapping: i programmi si chiudono in un thread a parte."""
        self.timer.stop()
        self.timer_vol.stop()
        pm, pp, pg = self.pm, self.pp, self.pg
        self.pm = self.pp = self.pg = None
        self.sref, self.play_attesa, self.eventi = None, None, queue.Queue()
        if not tieni_finestra:
            self.nascondi()
        if pm is not None or pp is not None or pg is not None:
            prima = self.chiusura
            if pg is not None:
                try:
                    os.killpg(pg.pid, signal.SIGTERM)
                except OSError:
                    pass
            for proc in (pm, pp):
                if proc is not None:
                    try:
                        proc.terminate()
                    except OSError:
                        pass

            def chiudi():
                if prima is not None:
                    prima.join(5)
                if pm is not None:
                    try:
                        pm.stdin.write(b'{"cmd":"quit"}\n')
                        pm.stdin.flush()
                    except Exception:
                        pass
                    try:
                        pm.wait(timeout=3)
                    except Exception:
                        try:
                            pm.kill()
                        except Exception:
                            pass
                if pp is not None:
                    try:
                        pp.terminate()                    # SIGTERM: il ponte libera i filtri del demux
                        pp.wait(timeout=3)
                    except Exception:
                        try:
                            pp.kill()
                        except Exception:
                            pass
                if pg is not None:
                    try:
                        os.killpg(pg.pid, signal.SIGTERM)
                        pg.wait(timeout=3)
                    except Exception:
                        pass
                try:
                    if os.path.exists(FIFO):
                        os.remove(FIFO)
                except OSError:
                    pass
                shutil.rmtree(SLIDES, ignore_errors=True)

            self.chiusura = threading.Thread(target=chiudi, daemon=True)
            self.chiusura.start()
        if aspetta and self.chiusura is not None:
            self.chiusura.join(6)
            self.chiusura = None


# ----------------------------------------------------------------------------
# Schermata
# ----------------------------------------------------------------------------

class PantaSatDAB(Screen):
    skin = vista.SKIN_MAIN

    def __init__(self, session, diretto=None):
        Screen.__init__(self, session)
        self.session = session
        self.diretto = diretto                            # radio scelta dalla lista canali (bouquet "DAB+ Radio")
        _zap["aperto"] = True
        _zap["sref"] = None
        try:
            _zap["timer"] and _zap["timer"].stop()
            if _zap["sfondo"] is not None:
                _zap["sfondo"].ferma(aspetta=True)        # l'ascolto dalla lista canali si ferma: ora comanda il plugin
        except Exception as ex:
            log("sottofondo non fermato: %s" % ex)
        try:
            pulisci_processi_vecchi()                     # programmi del plugin rimasti da prima (orfani)
        except Exception as ex:
            log("pulizia processi non riuscita: %s" % ex)
        self.voci = []                                    # (testo, dati della voce)
        self.livello = 0                                  # 0 = satelliti, 1 = ensemble, 2 = radio
        self.sel_sat = None                               # satellite aperto
        self.sel_ens = None                               # (file_json, dest) dell'ensemble aperto
        self.pos = {0: 0, 1: 0}                           # posizione del cursore per tornare indietro
        self.tp = {}                                      # file_json -> dati del JSON
        self.pm = None                                    # motore
        self.pp = None                                    # ponte demux -> UDP (solo ETI)
        self.play_attesa = None                           # play del DAB classico, in attesa dell'ensemble
        self.pg = None                                    # GStreamer
        self.ifc_pid = None
        self.attesa = None                                # radio da avviare dopo il cambio canale
        self.eventi = queue.Queue()
        self.in_ascolto = None
        self.canale_iniziale = session.nav.getCurrentlyPlayingServiceReference()   # per tornarci all'uscita
        self.zappato = False
        self["list"] = MenuList([])
        self["status"] = Label("")
        self["text"] = Label("")
        self["slide"] = Pixmap()
        self["titolo"] = Label("PantaSat DAB")
        self["sottotitolo"] = Label(tr("DAB+ & MPE radio from satellite"))
        self["name"] = Label("")
        self["where"] = Label("")
        self["info"] = Label("")
        for k in range(vista.NBAR):
            self["vu%d" % k] = Label("")
        self.barre = vista.Barre(self, vista.MAIN_VU)
        self.slide_corrente = None
        self.picload = ePicLoad()
        self.picload.PictureData.get().append(self.slide_pronta)
        self["key_red"] = Label(tr("Stop"))
        self["key_green"] = Label(tr("Scan"))
        self["key_yellow"] = Label(tr("Delete"))
        self["key_blue"] = Label(tr("Channels"))
        self.ps = None                                    # scansione in corso
        self.pid_coda, self.scan_tot, self.scan_salvati, self.scan_esito = [], 0, 0, ""   # piu' PID DAB
        self.scan_eventi = queue.Queue()
        self.timer_scan = eTimer()
        self.timer_scan.callback.append(self.leggi_scan)
        self["actions"] = ActionMap(["OkCancelActions", "ColorActions"], {
            "ok": self.ok,
            "cancel": self.esci,
            "red": self.ferma_tasto,
            "green": self.scansiona,
            "yellow": self.cancella_chiedi,               # prima: collega_canale ("Link channel"), non serve piu'
            "blue": self.canali_tasto,
        }, -1)
        self.timer_ev = eTimer()
        self.timer_ev.callback.append(self.leggi_eventi)
        self.timer_vol = eTimer()
        self.timer_vol.callback.append(self.riapplica_volume)
        self.timer_zap = eTimer()
        self.timer_zap.callback.append(self.dopo_zap)
        self.timer_tune = eTimer()
        self.timer_tune.callback.append(self.dopo_sintonia)
        self.onLayoutFinish.append(self.logo)
        self.onLayoutFinish.append(self.barre.avvia)
        self.onLayoutFinish.append(self.frequenze_pronte)
        self.onLayoutFinish.append(self.carica)
        self.onLayoutFinish.append(self.avvio_diretto)
        self.onLayoutFinish.append(self.online_start)
        self.onClose.append(self.alla_chiusura)

    def online_start(self):
        if self.diretto is None:
            self["status"].setText(tr("DAB-frequenties online controleren..."))
            online_lists.start(self, self.online_finished)

    def online_finished(self, ok, changed, status):
        log("online: " + status)
        # Do not rebuild tuning services while listening, recording or scanning.
        try:
            recording = bool(self.session.nav.getRecordings())
        except Exception:
            recording = True
        if changed and not recording and self.livello == 0 and not self.zappato and self.ps is None and self.pm is None:
            try:
                prepara_frequenze(forza=True)
                self.carica()
            except Exception as ex:
                log("online frequencies: %s" % ex)
                status = tr("Lijst opgeslagen; heropen de app")
        elif changed:
            status = tr("Lijst opgeslagen; heropen de app")
        if self.livello == 0 and self.in_ascolto is None and self.ps is None:
            self["status"].setText(status)

    # -- elenco ---------------------------------------------------------------
    def frequenze_pronte(self):
        try:
            prepara_frequenze()
        except Exception as ex:
            log("frequenze non preparate: %s" % ex)

    def carica(self):
        try:
            os.makedirs(ELENCHI, exist_ok=True)
            for fj in glob.glob(os.path.join(QUI, "*.json")):     # JSON vecchi nella cartella del plugin
                dest = os.path.join(ELENCHI, os.path.basename(fj))
                if not os.path.exists(dest):
                    shutil.move(fj, dest)
                    log("elenco spostato in %s" % dest)
        except OSError as ex:
            log("cartella elenchi: %s" % ex)
        self.tp = {}
        self.albero = {}                                  # sat -> [(file_json, ensemble)]
        for fj in sorted(glob.glob(os.path.join(ELENCHI, "*.json"))):
            try:
                with open(fj, "r", encoding="utf-8") as f:
                    d = json.load(f)
            except Exception as e:
                log("JSON non leggibile %s: %s" % (fj, e))
                continue
            if not isinstance(d, dict) or "transponder" not in d:
                log("non e' un elenco radio, tolto da elenchi: %s" % fj)   # es. frequenze.json spostato per sbaglio
                try:
                    os.remove(fj)
                except OSError:
                    pass
                continue
            self.tp[fj] = d
            sat = str(d.get("transponder", {}).get("sat", "?"))
            for e in d.get("ensembles", []):
                if not e.get("services"):
                    continue
                self.albero.setdefault(sat, []).append((fj, e))
        self.da_scansionare = {}                          # sat -> frequenze di transponder_dab.txt senza elenco
        for d in leggi_frequenze():
            if not trova_elenco(ELENCHI, d["sat"], d["khz"] / 1000.0, d["pol"]):
                self.da_scansionare.setdefault(d["sat"], []).append(d)
        if self.sel_sat not in self.albero and self.sel_sat not in self.da_scansionare:
            self.livello, self.sel_sat, self.sel_ens = 0, None, None
        elif self.livello == 2 and not self.ensemble_aperto():
            self.livello, self.sel_ens = 1, None
        self.mostra()

    def ensemble_aperto(self):
        for fj, e in self.albero.get(self.sel_sat, []):
            if self.sel_ens == (fj, e.get("dest")):
                return fj, e
        return None

    @staticmethod
    def chiave_sat(sat):
        try:
            v = float(sat[:-1])
            return -v if sat.endswith("W") else v
        except ValueError:
            return 9999.0

    def mostra(self, indice=0):
        self.voci = []
        if self.livello == 0:
            for sat in sorted(set(self.albero) | set(self.da_scansionare), key=self.chiave_sat):
                ens = self.albero.get(sat, [])
                n_rad = sum(len(e.get("services", [])) for fj, e in ens)
                n_new = len(self.da_scansionare.get(sat, []))
                testo = tr("%s   (%d ensembles, %d radios") % (sat, len(ens), n_rad)
                if n_new:
                    testo += tr(", %d to scan") % n_new
                self.voci.append((testo + ")", sat))
            if self.voci:
                riga = tr("%d satellites. OK = open, GREEN = scan") % len(self.voci)
            else:
                riga = tr("No frequencies: check transponder_dab.txt")
        elif self.livello == 1:
            def chiave(x):
                t = self.tp[x[0]].get("transponder", {})
                return (str(t.get("freq")), str(t.get("pol")), str(x[1].get("label") or ""))
            for fj, e in sorted(self.albero.get(self.sel_sat, []), key=chiave):
                t = self.tp[fj].get("transponder", {})
                self.voci.append((tr("%s   [%s %s, %d radios]") % (e.get("label") or e.get("dest"), t.get("freq"),
                                                               t.get("pol"), len(e.get("services", []))), (fj, e)))
            for d in sorted(self.da_scansionare.get(self.sel_sat, []), key=lambda d: d["khz"]):
                corto = d["nome"][len(self.sel_sat) + 1:] if d["nome"].startswith(self.sel_sat + " ") else d["nome"]
                self.voci.append((tr("%s   - not scanned: OK = tune and scan") % corto, ("freq", d)))
            riga = tr("%s: OK = open / tune and scan, EXIT = back") % self.sel_sat
        else:
            fj, e = self.ensemble_aperto()
            for s in sorted(e.get("services", []), key=lambda s: str(s.get("name") or "").lower()):
                self.voci.append(("%s" % s.get("name"), (fj, e, s)))
            riga = tr("%s: %d radios. OK = listen, EXIT = back") % (e.get("label") or e.get("dest"), len(self.voci))
        self["list"].setList(self.voci)
        if self.voci:
            self["list"].moveToIndex(min(indice, len(self.voci) - 1))
        if self.in_ascolto is None:                       # durante l'ascolto la riga di stato resta quella
            self["status"].setText(riga)

    def selezione(self):
        c = self["list"].getCurrent()
        return c[1] if c else None

    def indice(self):
        try:
            return self["list"].getSelectionIndex()
        except Exception:
            return 0

    # -- tasti ----------------------------------------------------------------
    def ok(self):
        v = self.selezione()
        if not v:
            return
        if self.livello == 0:
            self.pos[0], self.sel_sat, self.livello = self.indice(), v, 1
            self.mostra()
            return
        if self.livello == 1 and v[0] == "freq":
            self.sintonizza_e_scansiona(v[1])
            return
        if self.livello == 1:
            self.pos[1], self.sel_ens, self.livello = self.indice(), (v[0], v[1].get("dest")), 2
            self.mostra()
            return
        if self.ps is not None:                           # scansione in corso
            return
        fj, e, s = v
        package = self.tp[fj]
        sref = package.get("sref")
        if not sref:
            tuning = tuning_for_transponder(package.get("transponder", {}))
            if not tuning:
                self["status"].setText(tr("Geen afstemservice voor dit pakket. Druk GROEN om te zoeken."))
                return
            sref = tuning["sref"]
            log("afstemservice uit frequentielijst: %s (%s)" % (tuning.get("nome", ""), sref))
        cur = self.session.nav.getCurrentlyPlayingServiceReference()
        cur_s = cur.toString() if cur else ""
        gia_li = sref_corto(cur_s) in mappa_radio() and stesso_transponder(sref, cur_s)   # canale radio del bouquet
        if sref and sref_corto(sref) != sref_corto(cur_s) and not gia_li:
            self.ferma()                                  # altro transponder: prima il cambio canale
            log("cambio canale: %s" % sref)
            self["status"].setText(tr("Transponder afstemmen..."))
            self["text"].setText("")
            try:
                result = self.session.nav.playService(eServiceReference(str(sref)))
                if isinstance(result, int) and result != 0:
                    raise RuntimeError("playService: %s" % result)
                self.zappato = True
                self.attesa = v
                self.attesa_ref = sref
                self.attesa_deadline = time.monotonic() + 18
                self.timer_zap.start(2500, True)
            except Exception as ex:
                self.attesa = None
                self["status"].setText(tr("Afstemmen mislukt: %s") % ex)
            return
        self.avvia(v)

    def sintonizza_e_scansiona(self, d):
        """Frequenza non ancora scansionata: il plugin sintonizza il suo segnaposto e parte la ricerca Auto."""
        if self.ps is not None:
            return
        self.ferma()
        log("sintonia per la scansione: %s (%s)" % (d["nome"], d["sref"]))
        self["status"].setText(tr("Afstemmen op %s ...") % d["nome"])
        self["text"].setText("")
        self.session.nav.playService(eServiceReference(str(d["sref"])))
        self.zappato = True
        self.timer_tune.start(3000, True)                 # tempo per agganciare il segnale

    def dopo_sintonia(self):
        self.avvia_ricerca()

    def dopo_zap(self):
        v = self.attesa
        if not v:
            return
        try:
            recording = bool(self.session.nav.getRecordings())
        except Exception:
            recording = True
        if recording:
            self.attesa = None
            self["status"].setText(tr("Afstemmen gestopt: opname actief."))
            return
        cur = self.session.nav.getCurrentlyPlayingServiceReference()
        cur_s = cur.toString() if cur else ""
        if sref_corto(cur_s) == sref_corto(self.attesa_ref) and frontend_locked(self.session) is not False:
            self.attesa = None
            self.avvia(v)
        elif time.monotonic() < self.attesa_deadline:
            self.timer_zap.start(1000, True)
        else:
            self.attesa = None
            self["status"].setText(tr("Afstemmen mislukt: geen juiste afstemservice of tunerlock."))

    def collega_canale(self):
        v = self.selezione()
        cur = self.session.nav.getCurrentlyPlayingServiceReference()
        if not v or not cur or self.livello == 0:
            return
        fj = v[0]
        d = self.tp[fj]
        d["sref"] = cur.toString()
        try:
            tmp = fj + ".tmp"                             # scrittura sicura: prima .tmp, poi rinomina
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=1)
            os.replace(tmp, fj)
            log("canale collegato a %s: %s" % (os.path.basename(fj), d["sref"]))
            self["status"].setText(tr("Channel linked to %s") % os.path.basename(fj))
        except Exception as e:
            self["status"].setText(tr("Cannot save: %s") % e)

    # -- BLU: canali segnaposto + bouquet "DAB+" (canali_dab.py, frequenze da transponder_dab.txt) ------
    def avvio_diretto(self):
        """Aperto dallo zapping su una radio del bouquet "DAB+ Radio": si va sulla radio e parte l'ascolto."""
        d, self.diretto = self.diretto, None
        if not d:
            return
        fj = os.path.join(ELENCHI, str(d.get("file")))
        dati = self.tp.get(fj)
        if dati:
            sat = str(dati.get("transponder", {}).get("sat", "?"))
            for fj2, e in self.albero.get(sat, []):
                if fj2 != fj or str(e.get("dest")) != str(d.get("dest")):
                    continue
                for s in e.get("services", []):
                    if d.get("src"):
                        uguale = s.get("src") == d["src"]
                    else:
                        uguale = s.get("subch") == d.get("subch") and s.get("sid") == d.get("sid")
                    if not uguale:
                        continue
                    self.sel_sat, self.sel_ens, self.livello = sat, (fj, e.get("dest")), 2
                    self.mostra()
                    for i, voce in enumerate(self.voci):
                        if voce[1][2] is s:
                            self["list"].moveToIndex(i)
                            break
                    self.avvia((fj, e, s))
                    return
        self["status"].setText(tr("%s is not in the lists any more: BLUE > Update DAB+ bouquet") % d.get("name"))

    def canali_tasto(self):
        if self.ps is not None:
            return
        voci = [("Update DAB+ bouquet", "stazioni"),
                ("Install MPE radios", "mpe")]
        try:
            import sys
            if QUI not in sys.path:
                sys.path.insert(0, QUI)
            from . import canali_dab
            if canali_dab.lista_canali() == "radio":
                voci.append(("DAB+ bouquet in: Radio list (switch to TV list)", "lista"))
            else:
                voci.append(("DAB+ bouquet in: TV list (switch to Radio list)", "lista"))
        except Exception as ex:
            log("lista canali: %s" % ex)
        if bouquet_radio_presente() and os.path.exists(MAPPA_RADIO):
            voci.append(("Remove stations", "togli_radio"))
        # la cancellazione ora e' sul tasto GIALLO (cancella_chiedi)
        self.session.openWithCallback(self.scelta_blu, ChoiceBox, title="Channels and station lists", list=voci)

    def scelta_blu(self, scelta):
        if not scelta:
            return
        if scelta[1] == "canali":
            self.canali_chiedi()
        elif scelta[1] == "stazioni":
            self.stazioni_chiedi()
        elif scelta[1] == "mpe":
            self.installa_mpe()
        elif scelta[1] == "lista":
            self.cambia_lista()
        elif scelta[1] == "cancella":
            self.cancella_chiedi()
        elif scelta[1] == "togli_radio":
            self.session.openWithCallback(self.togli_radio_conferma, MessageBox,
                                          "Remove the stations from the 'DAB+' bouquet?\n"
                                          "(Frequencies and the station lists of the plugin are kept.)", MessageBox.TYPE_YESNO)
        else:
            n = sum(len(e.get("services", [])) for ens in self.albero.values() for fj, e in ens)
            self.session.openWithCallback(self.radio_conferma, MessageBox,
                                          "Create the 'DAB+ Radio' bouquet with the %d stations of the lists?\n"
                                          "Zapping to a station starts PantaSat DAB by itself.\n"
                                          "(A backup of the channel list is made first.)" % n, MessageBox.TYPE_YESNO)

    def cambia_lista(self):
        """Bouquet DAB+ nella lista TV o nella lista Radio (immagini che vogliono il video nei canali TV)."""
        try:
            import sys
            if QUI not in sys.path:
                sys.path.insert(0, QUI)
            from . import canali_dab
            nuova = "tv" if canali_dab.lista_canali() == "radio" else "radio"
            canali_dab.imposta_lista(nuova)
            log("bouquet DAB+ nella lista %s" % nuova)
        except Exception as ex:
            log("lista canali non cambiata: %s" % ex)
            self["status"].setText("List not changed: %s" % ex)
            return
        if bouquet_radio_presente():                      # bouquet gia' fatto: si sposta subito nell'altra lista
            self.modo_canali = "stazioni"
            self.canali_conferma(True)
        else:
            self["status"].setText("DAB+ bouquet will go in the %s list: BLUE > Update DAB+ bouquet"
                                   % ("Radio" if nuova == "radio" else "TV"))

    def installa_mpe(self):
        """Elenchi delle radio MPE da radio_ip.txt (crea_precompilati.py), senza PuTTY."""
        try:
            r = subprocess.run([PYTHON, os.path.join(QUI, "crea_precompilati.py")], cwd=QUI, env=env_figli(),
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
            righe = r.stdout.decode("utf-8", "replace").splitlines()
            for x in righe:
                log("precompilati: %s" % x)
            n = freq = 0
            for x in righe:
                if x.startswith("RADIO IP"):
                    freq += 1
                    try:
                        n += int(x.rsplit(":", 1)[1].split()[0])
                    except (IndexError, ValueError):
                        pass
            if r.returncode == 0:
                st = "MPE radios installed: %d radios on %d frequencies" % (n, freq)
            else:
                st = "MPE radios not installed (see the Enigma2 log)"
        except Exception as ex:
            log("radio MPE non installate: %s" % ex)
            st = "MPE radios not installed: %s" % ex
        self.carica()
        if st.startswith("MPE radios installed"):
            st += ". Then BLUE > Update DAB+ bouquet"    # le radio entrano nel bouquet solo col BLU
        self["status"].setText(st)

    def radio_conferma(self, si):
        if not si:
            return
        try:
            import sys
            if QUI not in sys.path:
                sys.path.insert(0, QUI)
            from . import canali_dab
            db = eDVBDB.getInstance()
            try:
                db.saveServicelist()                      # prima si salva la lista in memoria su file
            except Exception as ex:
                log("saveServicelist: %s" % ex)
            r0 = canali_dab.inietta()                     # prima i segnaposto: ogni elenco ha il suo canale
            log("canali DAB: %s" % {k: v for k, v in r0.items() if k != "dettagli"})
            r = canali_dab.bouquet_radio()
            for x in r.get("dettagli", []):
                log("bouquet radio: %s" % x)
            db.reloadServicelist()
            db.reloadBouquets()
            log("bouquet radio: %s" % {k: v for k, v in r.items() if k != "dettagli"})
            if r.get("ok"):
                st = "DAB+ Radio bouquet: %d stations" % r["radio"]
                if r.get("saltati"):
                    st += " (%d lists skipped: no channel linked, use 'Add channels')" % r["saltati"]
            else:
                st = "Radio bouquet not created: %s" % r.get("msg")
        except Exception as ex:
            log("bouquet radio non creato: %s" % ex)
            st = "Radio bouquet not created: %s" % ex
        self["status"].setText(st)
        if st.startswith("DAB+ Radio bouquet"):
            self.session.openWithCallback(self.riavvio_grafica, MessageBox,
                                          st + "\n\nRestart the GUI now, so the 'DAB+ Radio' bouquet appears in the channel list?",
                                          MessageBox.TYPE_YESNO)

    def togli_radio_conferma(self, si):
        if not si:
            return
        try:
            import sys
            if QUI not in sys.path:
                sys.path.insert(0, QUI)
            from . import canali_dab
            db = eDVBDB.getInstance()
            try:
                db.saveServicelist()
            except Exception as ex:
                log("saveServicelist: %s" % ex)
            r = canali_dab.aggiorna_bouquet(solo_frequenze=True)
            db.reloadServicelist()
            db.reloadBouquets()
            log("radio tolte dal bouquet DAB+: %s" % {k: v for k, v in r.items() if k not in ("dettagli", "righe")})
            st = "Stations removed from the channel list"
        except Exception as ex:
            log("bouquet radio non tolto: %s" % ex)
            st = "Radio bouquet not removed: %s" % ex
        self["status"].setText(st)
        if st.startswith("DAB+ Radio bouquet removed"):
            self.session.openWithCallback(self.riavvio_grafica, MessageBox,
                                          st + "\n\nRestart the GUI now, so the channel list is updated?",
                                          MessageBox.TYPE_YESNO)

    def cancella_chiedi(self):
        """Cancella dagli elenchi il satellite, l'ensemble o la radio selezionati (dopo la conferma)."""
        v = self.selezione()
        if not v or self.ps is not None or (self.livello == 1 and v[0] == "freq"):
            return
        if self.livello == 0:
            testo = "Delete all the station lists of %s?" % v
        elif self.livello == 1:
            testo = "Delete the ensemble '%s'?" % (v[1].get("label") or v[1].get("dest"))
        else:
            testo = "Delete the station '%s'?" % v[2].get("name")
        self.da_cancellare = (self.livello, v)
        self.session.openWithCallback(self.cancella_conferma, MessageBox,
                                      testo + "\n(A new scan, or 'Install MPE radios', brings it back.)",
                                      MessageBox.TYPE_YESNO)

    def cancella_conferma(self, si):
        if not si:
            return
        livello, v = self.da_cancellare
        self.ferma()
        try:
            if livello == 0:
                for fj, d in list(self.tp.items()):
                    if str(d.get("transponder", {}).get("sat", "?")) == v:
                        os.remove(fj)
                        log("elenco cancellato: %s" % fj)
            else:
                fj, e = v[0], v[1]
                d = self.tp[fj]
                if livello == 2:
                    e["services"] = [x for x in e.get("services", []) if x is not v[2]]
                if livello == 1 or not e.get("services"):
                    d["ensembles"] = [x for x in d.get("ensembles", []) if x is not e]
                if d.get("ensembles"):
                    with open(fj + ".tmp", "w", encoding="utf-8") as f:
                        json.dump(d, f, ensure_ascii=False, indent=1)
                    os.replace(fj + ".tmp", fj)
                    log("elenco aggiornato: %s" % fj)
                else:
                    os.remove(fj)                         # era l'ultimo ensemble: via tutto l'elenco
                    log("elenco cancellato: %s" % fj)
            st = "Deleted"
            if bouquet_radio_presente():
                st += ". To update the channel list: BLUE > Update DAB+ bouquet"
        except Exception as ex:
            log("cancellazione non riuscita: %s" % ex)
            st = "Cannot delete: %s" % ex
        self.carica()
        self["status"].setText(st)

    def canali_chiedi(self):
        self.modo_canali = "frequenze"
        self.session.openWithCallback(self.canali_conferma, MessageBox,
                                      "Install the 'DAB+' bouquet?\n"
                                      "One folder per satellite with the frequencies of transponder_dab.txt "
                                      "(to tune and scan).\n"
                                      "(A backup of the channel list is made first.)", MessageBox.TYPE_YESNO)

    def stazioni_chiedi(self):
        """Passo 2: ensemble e radio scansionati nelle cartelle del bouquet DAB+ (che deve gia' esserci)."""
        self.modo_canali = "stazioni"
        n = sum(len(e.get("services", [])) for ens in self.albero.values() for fj, e in ens)
        self.session.openWithCallback(self.canali_conferma, MessageBox,
                                      "Add the %d scanned stations to the 'DAB+' bouquet?\n"
                                      "They go in the satellite folders, below their frequency.\n"
                                      "(A backup of the channel list is made first.)" % n, MessageBox.TYPE_YESNO)

    def canali_conferma(self, si):
        if not si:
            return
        try:
            import sys
            if QUI not in sys.path:
                sys.path.insert(0, QUI)
            from . import canali_dab
            db = eDVBDB.getInstance()
            try:
                db.saveServicelist()                      # prima si salva la lista in memoria su file
            except Exception as ex:
                log("saveServicelist: %s" % ex)
            stazioni = getattr(self, "modo_canali", "frequenze") == "stazioni"
            if not stazioni and os.path.exists(MAPPA_RADIO) and bouquet_radio_presente():
                stazioni = True                           # radio gia' aggiunte prima: restano (si aggiornano)
            log("bouquet DAB+: %s" % ("frequenze + stazioni" if stazioni else "solo frequenze"))
            r = canali_dab.aggiorna_bouquet(solo_frequenze=not stazioni)
            for x in r.get("dettagli", []):
                log("canali: %s" % x)
            db.reloadServicelist()                        # Enigma2 rilegge lamedb5/lamedb e i bouquet
            db.reloadBouquets()
            log("canali DAB: %s" % {k: v for k, v in r.items() if k not in ("dettagli", "righe")})
            if r.get("ok"):
                st = "DAB+ bouquet: %d satellites, %d frequencies, %d stations" % (
                    r.get("satelliti", 0), r["canali"], r.get("radio", 0))
                st = "DAB+ bouquet: %d satellites, %d stations" % (r.get("satelliti", 0), r.get("radio", 0))
            else:
                st = "Channels not added: %s" % r.get("msg")
        except Exception as ex:
            log("canali DAB non aggiunti: %s" % ex)
            st = "Channels not added: %s" % ex
        self.carica()                                     # elenchi con i canali appena collegati
        self["status"].setText(st)
        if st.startswith("DAB+ bouquet"):
            # la lista canali sullo schermo si aggiorna del tutto solo col riavvio della grafica (come powerstate 3)
            self.session.openWithCallback(self.riavvio_grafica, MessageBox,
                                          st + "\n\nRestart the GUI now, so the 'DAB+' bouquet appears in the channel list?",
                                          MessageBox.TYPE_YESNO)

    def riavvio_grafica(self, si):
        if si:
            from Screens.Standby import TryQuitMainloop
            self.session.open(TryQuitMainloop, 3)        # 3 = riavvio della grafica, salva le impostazioni

    def ferma_tasto(self):
        self.ferma()
        self["status"].setText(tr("Stopped"))
        self["text"].setText("")

    def esci(self):
        if self.livello > 0:
            self.livello -= 1
            self.mostra(self.pos.get(self.livello, 0))
            return
        self.close()

    def alla_chiusura(self):
        _zap["aperto"] = False
        self.barre.ferma()
        self.timer_zap.stop()
        self.timer_tune.stop()
        self.timer_scan.stop()
        if self.ps is not None:
            try:
                self.ps.kill()
            except Exception:
                pass
            self.ps = None
        self.ferma()
        dvbnet_pulisci()
        if self.zappato and self.canale_iniziale is not None:   # si torna al canale che si guardava prima
            try:
                self.session.nav.playService(self.canale_iniziale)
                log("ritorno al canale iniziale: %s" % self.canale_iniziale.toString())
            except Exception as ex:
                log("ritorno al canale iniziale non riuscito: %s" % ex)
        try:
            if _zap["session"] is not None:
                _zap_controlla()                          # su una radio del bouquet: riparte l'ascolto in sottofondo
        except Exception as ex:
            log("controllo del canale all'uscita: %s" % ex)

    # -- ascolto --------------------------------------------------------------
    def avvia(self, v):
        fj, e, s = v
        log("avvia() chiamata: %s" % s.get("name"))
        self.ferma()
        try:
            ip_radio = e.get("dest") == "ip-radio"            # radio IP (AAC in MPE): ogni radio ha il suo PID
            pid = int((s.get("pid") if ip_radio else None) or e.get("pid") or 101)
            eti = str(e.get("dest", "")).startswith("pid:")   # ETI nel PID: ponte demux -> UDP, niente DVB-NET
            via_ts = eti or ip_radio or e.get("via") == "ts" or senza_dvbnet()   # anche gli EDI che DVB-NET scarta
            if via_ts:
                if interfacce_dvb():
                    dvbnet_pulisci()
                    self.ifc_pid = None
            elif self.ifc_pid != pid or not interfacce_dvb():
                dvbnet_pulisci()
                dvbnet_crea(pid)
                self.ifc_pid = pid
            # Enigma2 gira con LD_PRELOAD=libopen.so, che cambia open() anche nei programmi figli
            # (il tubo FIFO si apriva male e GStreamer non leggeva): ai figli si toglie
            env_pulito = dict(os.environ)
            env_pulito.pop("LD_PRELOAD", None)
            if os.path.exists(FIFO):
                os.remove(FIFO)
            os.mkfifo(FIFO)
            # GStreamer prima del motore (il motore apre il tubo in scrittura)
            # DAB classico = MP2 (mpegaudioparse), DAB+ e radio IP = AAC (aacparse); stesso dvbaudiosink hardware
            parser = "mpegaudioparse" if s.get("kind") == "DAB" else "aacparse"
            gst = comando_audio(parser, adts=ip_radio)
            glog = open("/tmp/vhretrodab_gst.log", "wb")    # messaggi ed errori di GStreamer (anche EOS)
            self.pg = subprocess.Popen(gst, shell=True, preexec_fn=os.setsid, stdout=glog, stderr=glog,
                                       env=env_pulito)
            sorgente = ("udp://@127.0.0.1:5567") if via_ts else ("edi://@%s?pid=%d" % (e["dest"], pid))
            cmd = [PYTHON, "-u", os.path.join(QUI, "dab_service.py"), "--source", sorgente,
                   "--dump", FIFO, "--decoder", decoder_motore(s, ip_radio), "--slides", SLIDES, "--no-slide-cache"]
            if eti:
                cmd += ["--eti", "%d:%s" % (pid, e.get("eti") or "ni")]
            if via_ts:
                self.pp = subprocess.Popen([PYTHON, "-u", os.path.join(QUI, "ponte_demux.py"), "--pid", str(pid),
                                            "--porta", "5567", "--demux", str(active_demux(self.session))], cwd=QUI, stdout=subprocess.DEVNULL,
                                           stderr=open("/tmp/vhretrodab_ponte.log", "wb"), env=env_pulito)
                log("ponte ETI: PID %d -> UDP 5567" % pid)
            self.pm = subprocess.Popen(cmd, cwd=QUI, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=open("/tmp/vhretrodab_engine.log", "wb"),   # errori del motore
                                       env=env_pulito)
            log("motore: %s" % " ".join(cmd))
            play = {"cmd": "play", "dest": e["dest"], "subch": s["subch"], "name": s["name"], "sid": s.get("sid")}
            if ip_radio:
                # il motore numera le radio IP man mano che le riconosce: il "play" parte all'evento "ensembles"
                play["src"] = s.get("src")
                self.play_attesa = play
            elif s.get("kind") == "DAB":
                # DAB classico (MP2): il motore deve prima leggere l'ensemble (FIC), altrimenti tratta la radio
                # come DAB+ e non esce audio -> il "play" parte all'evento "ensembles" (leggi_eventi)
                self.play_attesa = play
            else:
                self.pm.stdin.write((json.dumps(play) + "\n").encode())
                self.pm.stdin.flush()
            threading.Thread(target=self._lettore, args=(self.pm,), daemon=True).start()
            self.in_ascolto = s["name"]
            self["status"].setText(tr("Verbinden met %s ...") % s["name"])
            self["text"].setText("")
            self["name"].setText(s["name"])
            self["where"].setText(vista.dove(fj, e, s))
            self["info"].setText("")
            self.barre.azzera()
            self.logo()
            self.timer_ev.start(500, False)
            log("ascolto: %s (%s, subch %s)" % (s["name"], sorgente, s["subch"]))
        except Exception as ex:
            log("errore avvio: %s" % ex)
            self["status"].setText(tr("Fout: %s") % ex)
            self.ferma()

    def _lettore(self, p):
        """Thread: legge gli eventi JSON del motore (la GUI li prende col timer)."""
        try:
            flog = open("/tmp/vhretrodab_events.log", "w")  # messaggi del motore (log/errori), per le prove
        except OSError:
            flog = None
        for riga in iter(p.stdout.readline, b""):
            try:
                ev = json.loads(riga.decode("utf-8", "replace"))
            except ValueError:
                continue
            self.eventi.put(ev)
            if flog is not None and ev.get("ev") in ("log", "error", "source", "playing", "audio"):
                flog.write("%s %s\n" % (ev.get("ev"), ev.get("msg") or ev.get("info") or ev.get("state") or ev.get("name") or ""))
                flog.flush()

    def leggi_eventi(self):
        while True:
            try:
                ev = self.eventi.get_nowait()
            except queue.Empty:
                break
            tipo = ev.get("ev")
            if tipo == "dls":
                self["text"].setText(ev.get("text") or "")
                if hasattr(self, "track_art"):
                    self.track_art(ev)
            elif tipo == "dlplus":
                if hasattr(self, "track_art"):
                    self.track_art(ev)
            elif tipo == "slide" and ev.get("path"):
                self.mostra_slide(ev["path"])
            elif tipo == "audio":
                self.timer_vol.start(1000, True)          # volume di Enigma2 al decodificatore appena partito
                self["status"].setText(tr("Luistert naar: %s") % self.in_ascolto)
                self["info"].setText(str(ev.get("info") or "").replace(", ", "\n"))
            elif tipo == "vu":
                self.barre.vu(ev.get("l"))
            elif tipo == "stats":
                self.barre.dati(ev.get("audio_bytes"))
                if ev.get("playing") and not ev.get("au"):
                    self["status"].setText(tr("Wachten op DAB-data: %s") % self.in_ascolto)
            elif tipo == "ensembles" and self.play_attesa is not None and self.pm is not None:
                pa = self.play_attesa
                for en in ev.get("list", []):
                    if pa.get("src") and en.get("dest") == "ip-radio":     # radio IP: si cerca l'indirizzo
                        trovata = [sv for sv in en.get("services", []) if sv.get("src") == pa["src"]]
                        if not trovata:
                            continue
                        pa = dict(pa, subch=trovata[0].get("subch"))
                        pa.pop("src", None)
                        self.play_attesa = pa
                    if str(en.get("dest")) == str(pa["dest"]) and any(sv.get("subch") == pa["subch"]
                                                                      for sv in en.get("services", [])):
                        self.play_attesa = None
                        try:
                            self.pm.stdin.write((json.dumps(pa) + "\n").encode())
                            self.pm.stdin.flush()
                            log("play DAB classico dopo la lettura dell'ensemble: %s" % pa.get("name"))
                        except Exception as ex:
                            log("play non inviato: %s" % ex)
                        break
            elif tipo == "error":
                self["status"].setText(tr("Fout: %s") % ev.get("msg"))
        if self.pg is not None and self.pg.poll() is not None and self.in_ascolto:
            self["status"].setText(tr("Audio-uitvoer gestopt (code %s). Zie /tmp/vhretrodab_gst.log") % self.pg.returncode)
            self.ferma()
            return
        if self.pm is not None and self.pm.poll() is not None:
            gcod = self.pg.poll() if self.pg is not None else None
            self["status"].setText(tr("Ontvangst gestopt (code %s), audiocode %s") % (self.pm.returncode, gcod))
            log("motore fermo (codice %s), GStreamer codice %s" % (self.pm.returncode, gcod))
            self.ferma()

    def riapplica_volume(self):
        """Il decodificatore audio parte senza il volume di Enigma2 (prova 10 nov: muto finche' non
        si toccava il volume): si rimanda il volume attuale, senza cambiare il muto scelto dall'utente."""
        try:
            vc = eDVBVolumecontrol.getInstance()
            vol = vc.getVolume()
            try:
                vc.setVolume(vol, vol)                    # immagini con (sinistra, destra)
            except TypeError:
                vc.setVolume(vol)                         # immagini piu' nuove: un solo valore
            log("volume riapplicato: %s (muto: %s)" % (vol, vc.isMuted()))
        except Exception as ex:
            log("volume non riapplicato: %s" % ex)

    # -- scansione (VERDE) ----------------------------------------------------
    def info_transponder(self):
        """(sat, freq MHz, pol, sref) del canale in visione, oppure None."""
        ref = self.session.nav.getCurrentlyPlayingServiceReference()
        sref = ref.toString() if ref else ""
        op = freq = pol = None
        try:
            svc = self.session.nav.getCurrentService()
            fe = svc and svc.frontendInfo()
            fd = fe.getAll(False) if fe else {}
            log("dati del sintonizzatore: %s" % fd)
            if fd and "orbital_position" in fd:
                op = int(fd["orbital_position"]) % 3600
                freq = (int(fd.get("frequency", 0)) + 500) // 1000      # kHz -> MHz
                pol = {0: "H", 1: "V", 2: "L", 3: "R"}.get(int(fd.get("polarization", -1)), "X")
                isi = int(fd.get("is_id", -1))            # multistream (MIS): uno stream = un elenco a parte
                if 0 <= isi < 256:
                    pol += "-IS%d" % isi
        except Exception as ex:
            log("dati del sintonizzatore non letti: %s" % ex)
        if op is None and sref:                           # di riserva: dal namespace del canale
            try:
                ns = int(sref.split(":")[6], 16)
                op, freq, pol = (ns >> 16) & 0xFFFF, ns & 0x7FFF, "V" if ns & 0x8000 else "H"
            except (IndexError, ValueError):
                pass
        if op is None:
            return None
        sat = "%.1f%s" % ((op if op <= 1800 else 3600 - op) / 10.0, "E" if op <= 1800 else "W")
        return sat, freq, pol, sref

    def scansiona(self):
        if self.ps is not None:
            return
        self.session.openWithCallback(self.scelta_scan, ChoiceBox, title=tr("Scan this transponder"),
                                      list=[(tr("Auto (find DAB PID)"), "auto"), (tr("Manual PID"), "manual")])

    def scelta_scan(self, scelta):
        if not scelta:
            return
        if scelta[1] == "auto":
            self.avvia_ricerca()
        else:
            self.session.openWithCallback(self.pid_scritto, InputBox, title=tr("DAB PID (e.g. from the PMT or KingOfSat)"),
                                          text="", maxSize=False, type=Input.NUMBER)

    def pid_scritto(self, testo):
        try:
            pid = int((testo or "").strip())
        except ValueError:
            return
        if 0 < pid < 0x1FFF:
            self.avvia_ricerca(pid)
        else:
            self["status"].setText(tr("Invalid PID: %s") % testo)

    def avvia_ricerca(self, pid_manuale=None):
        if self.ps is not None:
            return
        t = self.info_transponder()
        if not t:
            self["status"].setText(tr("Transponder niet gevonden. Kies eerst een satellietfrequentie."))
            return
        sat, freq, pol, sref = t
        self.ferma()
        self.scan_info = (sat, freq, pol, sref)
        # Preserve other Astra 2 ensembles during a selected-PID scan.
        self.scan_keep_existing = bool(pid_manuale and sat == "28.2E")
        self.scan_tp = "%s %s %s" % (sat, freq, pol)
        self.scan_eventi = queue.Queue()
        try:
            self.scan_demux = active_demux(self.session)
            cmd = [PYTHON, "-u", os.path.join(QUI, "trova_pid.py"), "--demux", str(self.scan_demux)]       # fase 1: ricerca del PID DAB
            if isinstance(pid_manuale, tuple):
                cmd += ["--pids", ",".join(map(str, pid_manuale))]
            elif pid_manuale:
                cmd += ["--pid", str(pid_manuale)]                        # PID scritto a mano: solo controllo
            self.ps = subprocess.Popen(cmd, cwd=QUI, stdout=subprocess.PIPE,
                                       stderr=open("/tmp/vhretrodab_pid.log", "wb"), env=env_figli())
            log("ricerca PID DAB: %s" % " ".join(cmd))
        except Exception as ex:
            log("ricerca PID non avviata: %s" % ex)
            self["status"].setText(tr("Zoekfout: %s") % ex)
            self.ps = None
            return
        threading.Thread(target=self._lettore_scan, args=(self.ps,), daemon=True).start()
        if isinstance(pid_manuale, tuple):
            self["status"].setText(tr("Bekende DAB-PID's controleren op %s ...") % self.scan_tp)
        else:
            self["status"].setText((tr("Checking PID %d on %s ...") % (pid_manuale, self.scan_tp)) if pid_manuale
                                   else (tr("DAB-PID zoeken op %s ...") % self.scan_tp))
        self["text"].setText("")
        self.timer_scan.start(500, False)

    def avvia_scansione(self, pid, unisci=False, eti=None, ponte=False):
        """Fase 2-3: DVB-NET sul PID trovato e scansione degli ensemble (unisci = PID successivi)."""
        sat, freq, pol, sref = self.scan_info
        if senza_dvbnet():
            ponte = True                                  # immagine senza DVB-NET: scansione col ponte
        try:
            dvbnet_pulisci()
            if eti or ponte:                              # ETI / riserva: niente DVB-NET, ci pensa ponte_demux.py
                ifc, self.ifc_pid = "none", None
            else:
                ifc = dvbnet_crea(pid)
                self.ifc_pid = pid
            gia = trova_elenco(ELENCHI, sat, freq, pol)   # elenco gia' fatto (anche con qualche MHz di scarto)
            if gia:
                uscita, freq_el = gia
                if str(freq_el) != str(freq):
                    log("scansione: %s %s %s = elenco gia' esistente %s (scarto di aggancio)" % (sat, freq, pol,
                                                                                         os.path.basename(uscita)))
            else:
                uscita, freq_el = os.path.join(ELENCHI, "%s_%s%s.json" % (sat, freq, pol)), freq
            cmd = [PYTHON, "-u", os.path.join(QUI, "scansiona.py"), "--sat", sat, "--freq", str(freq_el),
                   "--pol", pol, "--pid", str(pid), "--ifc", ifc, "--sref", sref,
                   "--out", uscita, "--demux", str(getattr(self, "scan_demux", 0))]
            if unisci or getattr(self, "scan_keep_existing", False):
                cmd.append("--unisci")
            if eti:
                cmd += ["--eti", eti]
            if ponte:
                cmd.append("--ponte")
            self.ps = subprocess.Popen(cmd, cwd=QUI, stdout=subprocess.PIPE,
                                       stderr=open("/tmp/vhretrodab_scan.log", "ab" if unisci else "wb"), env=env_figli())
            log("scansione: %s" % " ".join(cmd))
        except Exception as ex:
            log("scansione non avviata: %s" % ex)
            self["status"].setText(tr("Zoekfout: %s") % ex)
            self.ps = None
            return False
        threading.Thread(target=self._lettore_scan, args=(self.ps,), daemon=True).start()
        n = self.scan_tot - len(self.pid_coda)
        self["status"].setText(tr("Zoeken %s (%s%s) ...") % (self.scan_tp,
                               ("ETI PID " + ",".join(x.split(":")[0] for x in eti.split(","))) if eti
                               else ("PID %d%s" % (pid, " via TS" if ponte else "")),
                               (", %d/%d" % (n, self.scan_tot)) if self.scan_tot > 1 else ""))
        return True

    def prossimo_pid(self):
        """Avvia il PID successivo in coda. True = avviato, False = coda finita (o errore)."""
        while self.pid_coda:
            tipo, val = self.pid_coda.pop(0)
            self.scan_corrente = (tipo, val)
            if tipo == "ponte":
                ok = self.avvia_scansione(val, unisci=self.scan_salvati > 0, ponte=True)
            elif tipo == "eti":
                ok = self.avvia_scansione(int(val.split(":")[0]), unisci=self.scan_salvati > 0, eti=val)
            else:
                ok = self.avvia_scansione(val, unisci=self.scan_salvati > 0)
            if ok:
                return True
        return False

    def _lettore_scan(self, p):
        eventi = self.scan_eventi
        for riga in iter(p.stdout.readline, b""):
            try:
                eventi.put(json.loads(riga.decode("utf-8", "replace")))
            except ValueError:
                log("scan: %s" % riga.decode("utf-8", "replace").rstrip())
        eventi.put({"ev": "_fine", "p": p, "rc": p.wait()})

    def leggi_scan(self):
        finito = False
        while True:
            try:
                ev = self.scan_eventi.get_nowait()
            except queue.Empty:
                break
            tipo = ev.get("ev")
            if tipo == "scan":
                self["status"].setText(tr("Zoeken %s: %d pakketten, %d zenders (%d s)") % (
                    self.scan_tp, ev.get("ensembles", 0), ev.get("radios", 0), ev.get("secs", 0)))
            elif tipo == "done":
                log("scansione finita: %s" % ev)
                self.scan_salvati += 1
                self.scan_esito = tr("Zoeken voltooid: %d pakketten, %d zenders opgeslagen (%s)") % (
                    ev.get("ensembles", 0), ev.get("radios", 0), ev.get("file"))
                if not self.prossimo_pid():               # piu' PID DAB: si va avanti col successivo
                    self["status"].setText(self.scan_esito)
                    finito = True
            elif tipo == "fail":
                log("scansione fallita: %s" % ev)
                c = getattr(self, "scan_corrente", None)
                if c and c[0] == "edi":                   # DVB-NET non riceve: si riprova col ponte dal demux
                    log("riprovo il PID %d col ponte dal demux" % c[1])
                    self.pid_coda.insert(0, ("ponte", c[1]))
                if not self.prossimo_pid():
                    self["status"].setText(self.scan_esito if self.scan_salvati else (tr("Zoeken mislukt: %s") % ev.get("msg")))
                    finito = True
            elif tipo == "pid":
                dab = ev.get("dab") or []
                log("PID DAB trovati: %s (MPE: %s)" % (dab, ev.get("mpe")))
                eti = ev.get("eti") or []
                if not dab and not eti:
                    ip = ev.get("ip") or []
                    if ip:
                        elenco = ("%d-%d (%d PIDs)" % (ip[0], ip[-1], len(ip))) if len(ip) > 2 else ", ".join(map(str, ip))
                        self["status"].setText(tr("No DAB: IP radios on PID %s, not supported yet") % elenco)
                    else:
                        self["status"].setText(tr("Geen DAB gevonden: probeer GROEN > PID handmatig"))
                    finito = True
                else:
                    self.pid_coda = [("edi", int(x)) for x in dab]     # tutti i PID DAB, uno dopo l'altro
                    if eti:                                   # ETI: tutti i PID in una sola passata
                        self.pid_coda.append(("eti", ",".join("%d:%s:%d" % (x["pid"], x["modo"], x.get("off", 0))
                                                              for x in eti)))
                    log("da scansionare: %s" % self.pid_coda)
                    self.scan_tot, self.scan_salvati, self.scan_esito = len(self.pid_coda), 0, ""
                    if not self.prossimo_pid():
                        finito = True
            elif tipo == "_fine":
                if ev.get("p") is self.ps and not finito:  # il processo in corso e' finito senza done/fail
                    self["status"].setText(tr("Zoeken gestopt (code %s), zie /tmp/vhretrodab_scan.log") % ev.get("rc"))
                    finito = True
        if finito:
            self.timer_scan.stop()
            self.ps = None
            st = self["status"].getText()
            self.carica()                                 # elenco aggiornato con il nuovo JSON
            self["status"].setText(st)                    # (carica() riscrive la riga di stato)

    # -- slideshow ------------------------------------------------------------
    def mostra_slide(self, path):
        if not os.path.exists(path):
            return
        vecchia, self.slide_corrente = self.slide_corrente, path
        if vecchia and vecchia != path:
            try:
                os.remove(vecchia)                        # si tiene solo l'immagine in mostra
            except OSError:
                pass
        try:
            self.picload.setPara((SLIDE_W, SLIDE_H, 1, 1, False, 1, vista.PANEL))
            self.picload.startDecode(path)
        except Exception as ex:
            log("immagine non mostrata %s: %s" % (path, ex))

    def logo(self):
        """Logo del plugin nel riquadro dell'immagine (finche' la radio non manda la sua)."""
        try:
            self.slide_corrente = None
            self.picload.setPara((SLIDE_W, SLIDE_H, 1, 1, False, 1, vista.PANEL))
            self.picload.startDecode(vista.LOGO)
        except Exception as ex:
            log("logo non mostrato: %s" % ex)

    def slide_pronta(self, info=None):
        ptr = self.picload.getData()
        if ptr is not None:
            self["slide"].instance.setPixmap(ptr)
            self["slide"].show()

    def ferma(self):
        self.timer_ev.stop()
        if self.pm is not None:
            try:
                self.pm.stdin.write(b'{"cmd":"quit"}\n')
                self.pm.stdin.flush()
            except Exception:
                pass
            try:
                self.pm.wait(timeout=3)
            except Exception:
                try:
                    self.pm.kill()
                except Exception:
                    pass
            self.pm = None
        if self.pp is not None:
            try:
                self.pp.terminate()
                self.pp.wait(timeout=3)
            except Exception:
                try:
                    self.pp.kill()
                except Exception:
                    pass
            self.pp = None
        if self.pg is not None:
            try:
                os.killpg(self.pg.pid, signal.SIGTERM)
                self.pg.wait(timeout=3)
            except Exception:
                pass
            self.pg = None
        try:
            if os.path.exists(FIFO):
                os.remove(FIFO)
        except OSError:
            pass
        self.eventi = queue.Queue()
        self.play_attesa = None
        self.in_ascolto = None
        self.slide_corrente = None
        try:
            self["slide"].hide()
        except Exception:
            pass
        shutil.rmtree(SLIDES, ignore_errors=True)        # niente accumulo di immagini in /tmp (RAM)


def main(session, **kwargs):
    session.open(PantaSatDAB)


def zittisci_avviso_rete():
    """OpenATV 8.1: Components.NetworkManager mostra "Network cable connected/disconnected (dvb0_0)" ogni volta
    che il plugin crea o toglie la scheda DVB-NET. Si mette un filtro davanti a showToast: gli avvisi delle
    schede "dvb..." si saltano, gli altri (cavo di rete vero, WiFi) restano. Immagini senza quel modulo: niente."""
    try:
        import Components.NetworkManager as nm
    except Exception:
        return
    try:
        cls = getattr(nm, "NetworkManager", None)
        if cls is None or getattr(cls, "_pantasat_filtro", False):
            return
        grezzo = cls.__dict__.get("showToast")
        if grezzo is None or isinstance(grezzo, classmethod):
            log("avviso di rete: showToast non trovato, nessun filtro")
            return
        statico = isinstance(grezzo, staticmethod)
        originale = grezzo.__func__ if statico else grezzo

        def filtro(*a, **k):
            nome = next((x for x in a if isinstance(x, str)), "") or str(k.get("interface", ""))
            if nome.startswith("dvb"):
                return None                               # scheda DVB-NET del plugin: nessun avviso
            return originale(*a, **k)

        cls.showToast = staticmethod(filtro) if statico else filtro
        cls._pantasat_filtro = True
        log("avviso di rete: filtro per le schede dvb attivo")
    except Exception as ex:
        log("avviso di rete: filtro non messo: %s" % ex)


def avvio_enigma2(reason, **kwargs):
    """All'avvio di Enigma2 (anche dopo il riavvio della grafica): si fermano i programmi del plugin rimasti
    orfani e si tolgono le interfacce DVB-NET rimaste, senza dover aprire il plugin."""
    if reason != 0:
        return
    zittisci_avviso_rete()
    try:
        session = kwargs.get("session")                   # zapping sulle radio del bouquet "DAB+ Radio"
        if session is not None and _zap["session"] is None:
            _zap["session"] = session
            _zap["timer"] = eTimer()
            _zap["timer"].callback.append(_zap_apri)
            session.nav.event.append(_zap_evento)
            _zap_controlla()                              # Enigma2 riparte gia' su una radio del bouquet
    except Exception as ex:
        log("aggancio dello zapping non riuscito: %s" % ex)
    try:
        pulisci_processi_vecchi()
        if interfacce_dvb():
            dvbnet_pulisci()
    except Exception as ex:
        log("pulizia all'avvio non riuscita: %s" % ex)




def attach_zapping(session):
    if session is None or _zap["session"] is not None:
        return
    _zap["session"] = session
    _zap["timer"] = eTimer()
    _zap["timer"].callback.append(_zap_apri)
    _zap["monitor"] = eTimer()
    _zap["monitor"].callback.append(_zap_monitor)
    session.nav.event.append(_zap_evento)
    _zap["monitor"].start(1000, False)
    _zap_monitor()


def detach_zapping():
    session = _zap.get("session")
    if session is None:
        return
    try:
        session.nav.event.remove(_zap_evento)
    except (ValueError, AttributeError):
        pass
    for name in ("timer", "monitor"):
        t = _zap.get(name)
        if t:
            t.stop()
    if _zap.get("sfondo") is not None:
        _zap["sfondo"].ferma()
    _zap.update(session=None, timer=None, monitor=None, sref=None, sfondo=None, aperto=False)
