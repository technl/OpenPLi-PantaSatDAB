# -*- coding: utf-8 -*-
"""
trova_pid.py - Trova da solo il PID DAB (MPE con pacchetti EDI) del transponder in visione.
Legge le tabelle dal demux del decoder: PAT -> PMT -> PID "dati" candidati,
poi su ogni candidato cerca sezioni MPE (table_id 0x3E) con dentro UDP che inizia con "PF"/"AF" (EDI = DAB).
Se nelle PMT non c'e' niente, prova a leggere tutto il TS (PID 0x2000) per scoprire PID MPE non dichiarati.

PRIMA: sintonizza su Enigma2 un canale del transponder da provare.
Uso (PuTTY):
    python3 trova_pid.py              -> demux0
    python3 trova_pid.py --demux 1    -> se con demux0 non trova niente
    python3 trova_pid.py --tutti      -> salta le PMT e legge subito tutto il TS
Ultima riga: {"ev":"pid","dab":[101],"mpe":[...]} (servira' al plugin)
"""
import fcntl
import json
import os
import select
import struct
import sys
import time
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


def opzione(nome, predefinito):
    if nome in sys.argv:
        i = sys.argv.index(nome)
        if i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return predefinito


DEMUX = "/dev/dvb/adapter0/demux%d" % int(opzione("--demux", "0"))

# ioctl del kernel (linux/dvb/dmx.h)
DMX_STOP = 0x00006F2A                                     # _IO('o', 42)
DMX_SET_FILTER = 0x403C6F2B                               # _IOW('o', 43, struct dmx_sct_filter_params) = 60 byte
DMX_SET_PES_FILTER = 0x40146F2C                           # _IOW('o', 44, struct dmx_pes_filter_params) = 20 byte
DMX_SET_BUFFER_SIZE = 0x00006F2D                          # _IO('o', 45)
DMX_CHECK_CRC, DMX_IMMEDIATE_START = 1, 4
DMX_START = 0x00006F29                                    # _IO('o', 41)
DMX_ADD_PID = 0x40026F33                                  # _IOW('o', 51, __u16)

# PID noti: file pid_noti.txt accanto a questo script (un PID per riga, dopo # una nota).
# Si provano se le PMT non dichiarano niente. Si aggiungono/tolgono senza toccare il codice.
FILE_PID_NOTI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pid_noti.txt")


def leggi_pid_noti():
    pids = []
    try:
        with open(FILE_PID_NOTI, "r", encoding="utf-8", errors="replace") as f:
            for riga in f:
                riga = riga.split("#", 1)[0].strip()
                if not riga:
                    continue
                try:
                    pid = int(riga, 0)                    # anche 0x65 va bene
                except ValueError:
                    print("pid_noti.txt: riga ignorata: %s" % riga)
                    continue
                if 0 < pid < 0x1FFF and pid not in pids:
                    pids.append(pid)
    except OSError:
        print("pid_noti.txt non trovato: niente PID noti")
    return pids


PID_NOTI = leggi_pid_noti()
TIPI_SOLO_AV = {0x01, 0x02, 0x03, 0x04, 0x0F, 0x10, 0x11, 0x1B, 0x24}   # sicuramente video/audio: niente prova ETI
TIPI_AV = {0x01, 0x02, 0x03, 0x04, 0x06, 0x0F, 0x10, 0x11, 0x1B, 0x24, 0x81, 0x87}   # video/audio/teletext


def filtro_sezioni(pid, table_id=None, crc=True):
    """Apre il demux con un filtro di sezioni sul PID (opzionale: solo un table_id)."""
    fd = os.open(DEMUX, os.O_RDWR | os.O_NONBLOCK)
    filt, mask, mode = bytearray(16), bytearray(16), bytearray(16)
    if table_id is not None:
        filt[0], mask[0] = table_id, 0xFF
    par = struct.pack("<H16s16s16sxxII", pid, bytes(filt), bytes(mask), bytes(mode), 0,
                      (DMX_CHECK_CRC if crc else 0) | DMX_IMMEDIATE_START)
    fcntl.ioctl(fd, DMX_SET_BUFFER_SIZE, 256 * 1024)
    fcntl.ioctl(fd, DMX_SET_FILTER, par)
    return fd


def leggi_sezioni(fd, secondi, massimo=1000):
    """Restituisce le sezioni arrivate entro 'secondi'."""
    out, fine = [], time.time() + secondi
    while len(out) < massimo:
        resto = fine - time.time()
        if resto <= 0:
            break
        r, _, _ = select.select([fd], [], [], resto)
        if not r:
            break
        try:
            s = os.read(fd, 4096)
        except OSError:
            continue                                      # es. overflow del buffer: si va avanti
        if s:
            out.append(s)
    return out


def chiudi(fd):
    try:
        fcntl.ioctl(fd, DMX_STOP)
    except OSError:
        pass
    os.close(fd)


def una_sezione(pid, table_id, secondi=3.0):
    fd = filtro_sezioni(pid, table_id)
    try:
        s = leggi_sezioni(fd, secondi, 1)
    finally:
        chiudi(fd)
    return s[0] if s else None


def leggi_pat():
    s = una_sezione(0, 0x00)
    if not s:
        return {}
    lun = ((s[1] & 0x0F) << 8) | s[2]
    prog = {}
    for i in range(8, 3 + lun - 4, 4):
        num = (s[i] << 8) | s[i + 1]
        pid = ((s[i + 2] & 0x1F) << 8) | s[i + 3]
        if num:
            prog[num] = pid
    return prog


def leggi_pmt(pid_pmt):
    """Restituisce [(pid, stream_type, mpe_dichiarato)]."""
    s = una_sezione(pid_pmt, 0x02, 2.0)
    if not s:
        return []
    lun = ((s[1] & 0x0F) << 8) | s[2]
    fine = 3 + lun - 4
    i = 12 + (((s[10] & 0x0F) << 8) | s[11])
    flussi = []
    while i + 5 <= fine:
        st = s[i]
        pid = ((s[i + 1] & 0x1F) << 8) | s[i + 2]
        es_lun = ((s[i + 3] & 0x0F) << 8) | s[i + 4]
        desc = s[i + 5:i + 5 + es_lun]
        mpe = False
        j = 0
        while j + 2 <= len(desc):                         # data_broadcast_id_descriptor 0x66, id 0x0005 = MPE
            tag, dl = desc[j], desc[j + 1]
            if tag == 0x66 and dl >= 2 and ((desc[j + 2] << 8) | desc[j + 3]) == 0x0005:
                mpe = True
            j += 2 + dl
        flussi.append((pid, st, mpe))
        i += 5 + es_lun
    return flussi


def analizza_mpe(sezioni):
    """Conta le sezioni MPE con UDP che sembra EDI (DAB). Restituisce (n_edi, destinazioni)."""
    n_edi, dest = 0, set()
    analizza_mpe.udp = 0
    analizza_mpe.dest_ip = set()
    for s in sezioni:
        if len(s) < 12 + 28 or s[0] != 0x3E:
            continue
        llc = bool(s[5] & 0x02)
        ip = s[12 + (8 if llc else 0):-4]
        if len(ip) < 28 or (ip[0] >> 4) != 4 or ip[9] != 17:
            continue
        hl = (ip[0] & 0x0F) * 4
        porta = (ip[hl + 2] << 8) | ip[hl + 3]
        dati = ip[hl + 8:hl + 10]
        analizza_mpe.udp += 1
        if dati not in (b"PF", b"AF"):
            analizza_mpe.dest_ip.add("%d.%d.%d.%d:%d" % (ip[16], ip[17], ip[18], ip[19], porta))
        if dati in (b"PF", b"AF"):
            n_edi += 1
            dest.add("%d.%d.%d.%d:%d" % (ip[16], ip[17], ip[18], ip[19], porta))
    return n_edi, dest


def prova_mpe(pid, secondi=2.0):
    fd = filtro_sezioni(pid, 0x3E, crc=False)             # MPE: niente controllo CRC (puo' essere checksum)
    try:
        sez = leggi_sezioni(fd, secondi, 200)
    finally:
        chiudi(fd)
    n_edi, dest = analizza_mpe(sez)
    return len(sez), n_edi, dest


def pid_dal_ts(secondi=3.0):
    """Legge tutto il TS (PID 0x2000) e cerca PID con inizio di sezione MPE (0x3E)."""
    fd = os.open(DEMUX, os.O_RDWR | os.O_NONBLOCK)
    try:
        fcntl.ioctl(fd, DMX_SET_BUFFER_SIZE, 4 * 1024 * 1024)
        fcntl.ioctl(fd, DMX_SET_PES_FILTER, struct.pack("<HxxIIII", 0x2000, 0, 3, 20, DMX_IMMEDIATE_START))
        # input 0 = frontend, output 3 = DMX_OUT_TSDEMUX_TAP (TS dal demux), pes_type 20 = OTHER
    except OSError as ex:
        os.close(fd)
        print("  lettura di tutto il TS non supportata: %s" % ex)
        return [], 0
    conta, mpe, buf, fine, totale = {}, {}, b"", time.time() + secondi, 0
    while time.time() < fine:
        r, _, _ = select.select([fd], [], [], 0.5)
        if not r:
            continue
        try:
            buf += os.read(fd, 188 * 512)
        except OSError:
            continue
        k = buf.find(b"\x47")
        while k >= 0 and k + 188 <= len(buf):
            p = buf[k:k + 188]
            if p[0] != 0x47:
                k = buf.find(b"\x47", k + 1)
                continue
            totale += 1
            pid = ((p[1] & 0x1F) << 8) | p[2]
            conta[pid] = conta.get(pid, 0) + 1
            if p[1] & 0x40:                               # inizio di sezione/PES
                af = (p[3] >> 4) & 3
                q = 4 + (1 + p[4] if af in (2, 3) else 0)
                if af in (1, 3) and q < 187:
                    q += 1 + p[q]                         # pointer_field
                    if q < 188 and p[q] == 0x3E:
                        mpe[pid] = mpe.get(pid, 0) + 1
            k += 188
        buf = buf[k:] if k >= 0 else b""
    chiudi(fd)
    print("  pacchetti letti: %d, PID diversi: %d" % (totale, len(conta)))
    return sorted(p for p, n in mpe.items() if n >= 3), totale


# ----------------------------------------------------------------------------
print("demux: %s" % DEMUX)
t0 = time.time()
candidati = {}                                            # pid -> descrizione
eti_candidati = {}                                        # pid -> stream_type (prova ETI: es. 9.0E 12092 H usa 0x87)
PID_MANUALE = opzione("--pids", "") or opzione("--pid", "")                        # PID scritto a mano: si controlla solo quello
if PID_MANUALE:
    try:
        pids = tuple(dict.fromkeys(int(value) for value in PID_MANUALE.split(",")))
        if not pids or len(pids) > 16 or any(pid <= 0 or pid >= 8191 for pid in pids):
            raise ValueError("invalid PID")
    except ValueError:
        print(json.dumps({"ev": "fail", "msg": "invalid PID"}))
        sys.exit(2)
    for pid in pids:
        candidati[pid] = "manuale"
else:
    prog = leggi_pat()
    print("PAT: %d programmi" % len(prog))
    for num, pmt in sorted(prog.items()):
        flussi = leggi_pmt(pmt)
        print("  PMT programma %d (PID %d): %s" % (num, pmt, ", ".join(
            "%d/0x%02X%s" % (p, t, "/MPE" if m else "") for p, t, m in flussi) or "vuota"))
        for pid, st, mpe in flussi:
            if st not in TIPI_SOLO_AV:
                eti_candidati.setdefault(pid, st)
            if mpe or st not in TIPI_AV:
                candidati.setdefault(pid, "programma %d, stream_type 0x%02X%s" % (num, st, ", MPE dichiarato" if mpe else ""))
    print("PID dati candidati dalle PMT: %s" % (", ".join(str(p) for p in sorted(candidati)) or "nessuno"))

mpe_trovati, dab, ip_radio = [], [], []


def controlla(pid, perche):
    n, n_edi, dest = prova_mpe(pid)
    esito_controllo(pid, perche, n, n_edi, dest, analizza_mpe.udp, analizza_mpe.dest_ip)


def esito_controllo(pid, perche, n, n_edi, dest, n_udp, dest_ip):
    if n:
        mpe_trovati.append(pid)
    if n_edi:
        esito = "DAB (EDI)"
    elif n_udp:
        esito = "radio IP (UDP senza EDI)"
        ip_radio.append(pid)
    else:
        esito = "MPE senza UDP" if n else "niente MPE"
    print("  PID %5d (%s): %d sezioni MPE, %d EDI, %d UDP -> %s" % (pid, perche, n, n_edi, n_udp, esito))
    for d in sorted(dest)[:20]:
        print("        %s" % d)
    for d in sorted(dest_ip)[:10]:
        print("        %s (IP)" % d)
    if n_edi:
        dab.append(pid)


def prova_in_parallelo(pids, secondi=2.5):
    """Apre un filtro MPE per ogni PID insieme (a gruppi), cosi' il tempo resta ~2,5 s per gruppo."""
    for i in range(0, len(pids), 16):
        gruppo, fds = pids[i:i + 16], {}
        for pid in gruppo:
            try:
                fds[pid] = filtro_sezioni(pid, 0x3E, crc=False)
            except OSError as ex:
                print("  PID %d: filtro non aperto (%s)" % (pid, ex))
        sez = {pid: [] for pid in fds}
        fine = time.time() + secondi
        while fds and time.time() < fine:
            r, _, _ = select.select(list(fds.values()), [], [], max(0.0, fine - time.time()))
            for pid, fd in fds.items():
                if fd in r:
                    try:
                        s = os.read(fd, 4096)
                    except OSError:
                        continue
                    if s and len(sez[pid]) < 200:
                        sez[pid].append(s)
        for pid, fd in fds.items():
            chiudi(fd)
        for pid in sorted(sez):
            if sez[pid]:
                n_edi, dest = analizza_mpe(sez[pid])
                esito_controllo(pid, "PID noto", len(sez[pid]), n_edi, dest, analizza_mpe.udp, analizza_mpe.dest_ip)


for pid in sorted(candidati):
    controlla(pid, candidati[pid])

eti = []                                                  # [{"pid", "modo", "off"}]


def _prova_eti_gruppo(pids, secondi=3.0):
    """ETI nel PID (senza MPE): filtro TS sui PID (max 16, come le registrazioni di Enigma2) + fiuto del motore."""
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import dab_eti_ts as et
    except Exception as ex:
        print("  fiuto ETI non disponibile: %s" % ex)
        return
    pids = pids[:16]
    fd = os.open(DEMUX, os.O_RDWR | os.O_NONBLOCK)
    avviato = False
    try:
        for kb in (1024, 512, 256):
            try:
                fcntl.ioctl(fd, DMX_SET_BUFFER_SIZE, kb * 1024)
                break
            except OSError:
                pass
        fcntl.ioctl(fd, DMX_SET_PES_FILTER, struct.pack("<HxxIIII", pids[0], 0, 3, 20, 0))
        for p in pids[1:]:
            fcntl.ioctl(fd, DMX_ADD_PID, struct.pack("<H", p))
        fcntl.ioctl(fd, DMX_START)
        avviato = True
        sn, buf, fine = et.EtiSniffer(), b"", time.time() + secondi
        while time.time() < fine and len(sn.trovati) + len(sn.esclusi) < len(pids):
            r, _, _ = select.select([fd], [], [], 0.3)
            if not r:
                continue
            try:
                buf += os.read(fd, 188 * 256)
            except OSError:
                continue
            k = buf.find(b"\x47")
            if k > 0:
                buf = buf[k:]
            n = (len(buf) // 188) * 188
            for i in range(0, n, 188):
                pk = buf[i:i + 188]
                if pk[0] == 0x47:
                    sn.feed(((pk[1] & 0x1F) << 8) | pk[2], pk)
            buf = buf[n:]
        for pid in pids:
            if pid in sn.trovati:
                modo, off = sn.trovati[pid]
                eti.append({"pid": pid, "modo": modo, "off": off})
                print("  PID %5d: ETI-%s%s -> DAB (ETI)" % (pid, modo.upper(), (", scostamento %d" % off) if modo == "na" else ""))
        n_no = len([p for p in pids if p not in sn.trovati])
        if n_no:
            print("  %d PID senza ETI (%s)" % (n_no, ", ".join(str(p) for p in pids if p not in sn.trovati)))
    except OSError as ex:
        print("  prova ETI non riuscita: %s" % ex)
    finally:
        if avviato:
            try:
                fcntl.ioctl(fd, DMX_STOP)                 # si liberano sempre i filtri
            except OSError:
                pass
        os.close(fd)


def prova_eti_pids(pids):
    for i in range(0, len(pids), 16):                     # a gruppi di 16 (SF8008: max 64 PID avviati insieme)
        _prova_eti_gruppo(pids[i:i + 16])


senza_dab = [p for p in sorted(set(candidati) | set(eti_candidati)) if p not in dab and p not in ip_radio]
if senza_dab:
    print("Provo l'ETI (DAB direttamente nel PID): %s" % ", ".join(map(str, senza_dab)))
    prova_eti_pids(senza_dab)

if not dab and not eti and not PID_MANUALE:
    # (la lettura del TS intero sull'SF8008 non si puo': i tentativi bloccano i filtri fino al riavvio)
    if True:
        resto = [p for p in PID_NOTI if p not in candidati]
        print("Provo i PID noti dal DAB Studio (in parallelo): %s" % ", ".join(map(str, resto)))
        prova_in_parallelo(resto)
        if not dab and not ip_radio:                      # PID noti anche come ETI (es. 39.0E: PID 1010 non dichiarato)
            resto_eti = [p for p in resto if p not in dab and p not in ip_radio]   # anche con un falso "MPE" (es. 1 sezione)
            if resto_eti:
                print("Provo l'ETI sui PID noti: %s" % ", ".join(map(str, resto_eti)))
                prova_eti_pids(resto_eti)

print("Tempo: %.1f s" % (time.time() - t0))
print(json.dumps({"ev": "pid", "dab": dab, "mpe": mpe_trovati, "ip": ip_radio, "eti": eti}))
