# -*- coding: utf-8 -*-
"""
mpe_probe.py - Sonda MPE / IP-MAC Notification / FLUTE per PantaReader.

Python puro (32 e 64 bit), nessuna dipendenza esterna, nessuna chiamata a TSDuck.
Legge un Transport Stream da UDP (unicast o multicast) oppure da file .ts e:

  1. segue PAT -> PMT e trova i PID DSM-CC (stream_type 0x0D = MPE) con
     component_tag e data_broadcast_id;
  2. decodifica le sezioni MPE (table_id 0x3E) fino al datagram IP/UDP:
     sorgente, destinazione:porta, numero di datagram, byte, intervallo;
  3. classifica il payload UDP: FLUTE/ALC (header LCT valido), TS in UDP,
     simile a Protocol Buffers, testo, sconosciuto;
  4. decodifica l'INT (IP/MAC Notification, table_id 0x4C): nome piattaforma,
     range multicast dichiarati e PID associato (via component_tag);
  5. segnala i PID MPE dichiarati nella PMT ma senza traffico;
  6. facoltativo: ispeziona PID "extra" (per esempio non referenziati).

Uso da riga di comando (prova):
    python mpe_probe.py udp://@239.0.0.1:1234 20
    python mpe_probe.py cattura.ts 0 7976445      (file: 3o argomento = bitrate TS)

Uso da codice:
    import mpe_probe
    res = mpe_probe.run("udp://@239.0.0.1:1234", seconds=20)
    print(mpe_probe.format_report(res))
"""

import collections
import datetime
import hashlib
import ipaddress
import os
import socket
import struct
import sys
import time

TS_SIZE = 188
NULL_PID = 0x1FFF
STREAM_TYPE_DSMCC_D = 0x0D          # DSM-CC sezioni (usato per MPE e INT)
TID_PAT, TID_PMT, TID_MPE, TID_INT = 0x00, 0x02, 0x3E, 0x4C
ENTROPY_MAX_PKTS = 1500      # pacchetti per PID usati per stimare l'entropia
INNER_MAX_DG = 400           # datagram TS-in-UDP conservati per analizzare il TS interno
STREAM_TYPES = {0x01: "MPEG-1 video", 0x02: "MPEG-2 video", 0x03: "MPEG-1 audio",
                0x04: "MPEG-2 audio", 0x06: "private PES (subtitles/AC-3...)",
                0x0F: "AAC (ADTS)", 0x11: "AAC (LATM)", 0x1B: "H.264", 0x24: "H.265/HEVC",
                0x81: "AC-3", 0x87: "E-AC-3"}
# table_id DVB-RCS2 (ETSI EN 301 545-2): 0xC0-0xFE sono "user defined"
RCS2_TABLES = {0xA0: "SCT", 0xA3: "SPT", 0xA4: "CMT", 0xAB: "FCT2", 0xAC: "BCT",
               0xAD: "TBTP2", 0xAE: "TMST2", 0xAF: "FAT", 0xB0: "TIM", 0xB1: "LL-FEC parity",
               0xB2: "MMT2", 0xB6: "FCT3", 0xB7: "SCT2", 0xB8: "CMT2", 0xB9: "TBTP3",
               0xBA: "RTMST"}


def tid_name(tid):
    if tid in RCS2_TABLES:
        return "%s, DVB-RCS2" % RCS2_TABLES[tid]
    if tid == TID_MPE:
        return "MPE"
    if tid == TID_INT:
        return "INT"
    if 0xC0 <= tid <= 0xFE:
        return "user defined"
    return ""


RTP_PT = {0: "PCMU", 8: "PCMA", 10: "L16 stereo", 11: "L16 mono", 14: "MPEG audio (MPA)",
          26: "JPEG", 32: "MPEG video", 33: "MPEG-2 TS"}


# ----------------------------------------------------------------------------
# Sorgente: URL UDP -> socket
# ----------------------------------------------------------------------------

def parse_source(url):
    """'udp://@239.0.0.1:1234' | '239.0.0.1:1234' | '1234' -> (host, porta)."""
    u = (url or "").strip()
    for pre in ("udp://", "rtp://"):
        if u.lower().startswith(pre):
            u = u[len(pre):]
    u = u.split("?")[0].lstrip("@")
    if ":" in u:
        host, port = u.rsplit(":", 1)
    else:
        host, port = "", u
    return (host or "0.0.0.0"), int(port)


def _open_socket(host, port, local_ip=None):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
        except OSError:
            pass
        multicast = ipaddress.ip_address(host).is_multicast
        if multicast:
            # Windows non permette il bind sull'indirizzo di gruppo
            s.bind(("", port) if os.name == "nt" else (host, port))
            mreq = socket.inet_aton(host) + socket.inet_aton(local_ip or "0.0.0.0")
            s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        else:
            s.bind((host, port))
        s.settimeout(0.5)
        return s
    except Exception:
        try:
            s.close()                 # niente fd orfani se bind/join falliscono
        except Exception:
            pass
        raise


def ts_from_datagram(d):
    """Estrae i pacchetti TS da un datagram UDP (anche con header RTP)."""
    n = len(d)
    if n >= TS_SIZE and n % TS_SIZE == 0 and d[0] == 0x47:
        off = 0
    elif (n >= 12 + TS_SIZE and (n - 12) % TS_SIZE == 0
          and d[12] == 0x47 and (d[0] >> 6) == 2):
        off = 12                                   # RTP
    else:
        off = -1
        for i in range(min(TS_SIZE, n - TS_SIZE)):
            if d[i] == 0x47 and d[i + TS_SIZE] == 0x47:
                off = i
                break
        if off < 0:
            return []
    return [d[i:i + TS_SIZE] for i in range(off, n - TS_SIZE + 1, TS_SIZE)]


# ----------------------------------------------------------------------------
# Riassemblaggio sezioni
# ----------------------------------------------------------------------------

class SectionAssembler(object):
    def __init__(self):
        self.buf = bytearray()
        self.last_cc = None
        self.started = False
        self.discont = 0
        self.dups = 0

    def feed(self, pusi, cc, payload):
        out = []
        if self.last_cc is not None:
            if cc == self.last_cc:               # pacchetto duplicato
                self.dups += 1
                return out
            if cc != (self.last_cc + 1) & 0xF:   # perdita: scarta il parziale
                self.buf.clear()
                self.started = False
                self.discont += 1
        self.last_cc = cc
        if pusi:
            if not payload:
                return out
            ptr = payload[0]
            if self.buf and ptr:
                self.buf += payload[1:1 + ptr]
                out += self._drain()
            self.buf.clear()
            self.buf += payload[1 + ptr:]
            self.started = True
            out += self._drain()
        elif self.started:
            self.buf += payload
            out += self._drain()
        return out

    def _drain(self):
        out = []
        b = self.buf
        while len(b) >= 3 and b[0] != 0xFF:
            ln = (((b[1] & 0x0F) << 8) | b[2]) + 3
            if len(b) < ln:
                break
            out.append(bytes(b[:ln]))
            del b[:ln]
        if b and b[0] == 0xFF:
            b.clear()
        return out


# ----------------------------------------------------------------------------
# Descrittori / PAT / PMT / INT
# ----------------------------------------------------------------------------

def _descs(b):
    i, out = 0, []
    while i + 2 <= len(b):
        t, ln = b[i], b[i + 1]
        out.append((t, bytes(b[i + 2:i + 2 + ln])))
        i += 2 + ln
    return out


def parse_pat(s):
    progs = {}
    for i in range(8, len(s) - 4, 4):
        num = (s[i] << 8) | s[i + 1]
        pid = ((s[i + 2] & 0x1F) << 8) | s[i + 3]
        if num != 0:
            progs[num] = pid
    return progs


def parse_pmt(s):
    """-> dict(sid, pcr_pid, streams=[{pid, type, component_tag, db_id}])"""
    if len(s) < 16:
        return None
    sid = (s[3] << 8) | s[4]
    pcr = ((s[8] & 0x1F) << 8) | s[9]
    pil = ((s[10] & 0x0F) << 8) | s[11]
    i = 12 + pil
    streams = []
    while i + 5 <= len(s) - 4:
        st = s[i]
        pid = ((s[i + 1] & 0x1F) << 8) | s[i + 2]
        el = ((s[i + 3] & 0x0F) << 8) | s[i + 4]
        tag = None
        db_id = None
        for t, d in _descs(s[i + 5:i + 5 + el]):
            if t == 0x52 and d:
                tag = d[0]
            elif t == 0x66 and len(d) >= 2:
                db_id = (d[0] << 8) | d[1]
        streams.append({"pid": pid, "type": st, "component_tag": tag, "db_id": db_id})
        i += 5 + el
    return {"sid": sid, "pcr_pid": pcr, "streams": streams}


def _txt(d):
    return d[3:].decode("latin-1", "replace") if len(d) > 3 else ""


def parse_int(s):
    """INT (table_id 0x4C) -> piattaforma + regole {targets, sid, tag, ...}"""
    if len(s) < 18:
        return None
    res = {"action_type": s[3], "platform_id": int.from_bytes(s[8:11], "big"),
           "name": "", "provider": "", "rules": []}
    pdl = ((s[12] & 0x0F) << 8) | s[13]
    for t, d in _descs(s[14:14 + pdl]):
        if t == 0x0C:
            res["name"] = _txt(d)
        elif t == 0x0D:
            res["provider"] = _txt(d)
    i, end = 14 + pdl, len(s) - 4
    while i + 2 <= end:
        tl = ((s[i] & 0x0F) << 8) | s[i + 1]
        i += 2
        tdesc = _descs(s[i:i + tl])
        i += tl
        if i + 2 > end:
            break
        ol = ((s[i] & 0x0F) << 8) | s[i + 1]
        i += 2
        odesc = _descs(s[i:i + ol])
        i += ol
        rule = {"targets": [], "sid": None, "tag": None, "tsid": None}
        for t, d in tdesc:
            if t == 0x0F:                          # target_IP_slash
                for j in range(0, len(d) - 4, 5):
                    rule["targets"].append("%s/%d" % (socket.inet_ntoa(d[j:j + 4]), d[j + 4]))
            elif t == 0x09 and len(d) >= 4:        # target_IP_address (mask + indirizzi)
                mask = socket.inet_ntoa(d[:4])
                for j in range(4, len(d) - 3, 4):
                    rule["targets"].append("%s (mask %s)" % (socket.inet_ntoa(d[j:j + 4]), mask))
        for t, d in odesc:
            if t == 0x13 and len(d) >= 9:           # IP/MAC_stream_location
                rule["tsid"] = (d[4] << 8) | d[5]
                rule["sid"] = (d[6] << 8) | d[7]
                rule["tag"] = d[8]
        res["rules"].append(rule)
    return res


def _match_len(ip, target):
    """Lunghezza del prefisso se 'ip' rientra nel target INT, altrimenti -1."""
    try:
        if "(mask" in target:
            return 32 if ip == target.split(" ")[0] else -1
        net = ipaddress.ip_network(target, strict=False)
        return net.prefixlen if ipaddress.ip_address(ip) in net else -1
    except ValueError:
        return -1


# ----------------------------------------------------------------------------
# Datagram: IP / UDP e classificazione payload
# ----------------------------------------------------------------------------

def _ip_header_ok(ip):
    """IPv4 valido: versione 4, IHL>=5, checksum dell'header corretto."""
    if len(ip) < 20 or (ip[0] >> 4) != 4:
        return None
    ihl = (ip[0] & 0x0F) * 4
    if ihl < 20 or len(ip) < ihl:
        return None
    tot = 0
    for i in range(0, ihl, 2):
        tot += (ip[i] << 8) | ip[i + 1]
    while tot >> 16:
        tot = (tot & 0xFFFF) + (tot >> 16)
    return ihl if tot == 0xFFFF else None


def ipsec_check(sec):
    """Sezioni private (table_id 0xC0-0xFE) con: 2 byte di prefisso + datagram IPv4 + 4 byte finali.
    Verifica section_length == lunghezza totale IP + 6 e checksum IPv4. -> datagram o None."""
    if len(sec) < 5 + 20 + 4:
        return None
    sl = ((sec[1] & 0x0F) << 8) | sec[2]
    ip = sec[5:]
    if _ip_header_ok(ip) is None:
        return None
    tot = (ip[2] << 8) | ip[3]
    if tot < 20 or sl != tot + 6 or len(sec) < 3 + sl:   # [Superdish 8nov] tot<20 = IP malformato: non tornare un datagram corto (poi ip[9] andava in IndexError)
        return None
    return bytes(ip[:tot])


def parse_ip_udp(dg):
    """-> dict(ver, src, dst, proto, sport, dport, payload, frag) oppure None."""
    if not dg:
        return None
    ver = dg[0] >> 4
    if ver == 4 and len(dg) >= 20:
        ihl = (dg[0] & 0x0F) * 4
        proto = dg[9]
        frag = bool((dg[6] & 0x20) or (((dg[6] & 0x1F) << 8) | dg[7]))
        total = struct.unpack("!H", dg[2:4])[0]
        info = {"ver": 4, "src": socket.inet_ntoa(dg[12:16]),
                "dst": socket.inet_ntoa(dg[16:20]), "proto": proto,
                "sport": 0, "dport": 0, "payload": dg[ihl:total or len(dg)],
                "frag": frag}
        if proto == 17 and not frag and len(dg) >= ihl + 8:
            sp, dp, ul = struct.unpack("!HHH", dg[ihl:ihl + 6])
            info.update(sport=sp, dport=dp, payload=dg[ihl + 8:ihl + max(ul, 8)])
        return info
    if ver == 6 and len(dg) >= 40:
        nxt = dg[6]
        plen = struct.unpack("!H", dg[4:6])[0]           # payload_length dell'header IPv6
        end6 = min(40 + plen, len(dg)) if plen else len(dg)
        info = {"ver": 6, "src": socket.inet_ntop(socket.AF_INET6, dg[8:24]),
                "dst": socket.inet_ntop(socket.AF_INET6, dg[24:40]), "proto": nxt,
                "sport": 0, "dport": 0, "payload": dg[40:end6], "frag": False}
        if nxt == 17 and len(dg) >= 48:
            sp, dp, ul = struct.unpack("!HHH", dg[40:46])
            info.update(sport=sp, dport=dp, payload=dg[48:min(40 + max(ul, 8), end6)])
        return info
    return None


def parse_lct(p):
    """Controllo dell'header LCT/ALC (RFC 5651). -> dict(tsi, toi, ...) o None."""
    if len(p) < 8:
        return None
    if (p[0] >> 4) != 1:                    # versione LCT deve essere 1
        return None
    c = (p[0] >> 2) & 3
    s_flag = p[1] >> 7
    o_flag = (p[1] >> 5) & 3
    h_flag = (p[1] >> 4) & 1
    hdr_len = p[2] * 4
    tsi_len = 4 * s_flag + 2 * h_flag
    toi_len = 4 * o_flag + 2 * h_flag
    cci_len = 4 * (c + 1)
    need = 4 + cci_len + tsi_len + toi_len
    if hdr_len < need or hdr_len > len(p):
        return None
    o = 4 + cci_len
    tsi = int.from_bytes(p[o:o + tsi_len], "big") if tsi_len else 0
    toi = int.from_bytes(p[o + tsi_len:o + tsi_len + toi_len], "big") if toi_len else 0
    return {"tsi": tsi, "toi": toi, "codepoint": p[3], "hdr_len": hdr_len}


def _rv(b, i):
    v = s = 0
    while True:
        if i >= len(b) or s > 63:
            raise ValueError("varint")
        x = b[i]
        i += 1
        v |= (x & 0x7F) << s
        s += 7
        if not x & 0x80:
            return v, i


def pb_decode(b, depth=0, maxdepth=4):
    """Decodifica 'wire format' Protocol Buffers. Solleva ValueError se non valido."""
    i, out = 0, []
    while i < len(b):
        k, i = _rv(b, i)
        f, w = k >> 3, k & 7
        if f == 0 or f > 4096:
            raise ValueError("campo")
        if w == 0:
            v, i = _rv(b, i)
            out.append((f, "v", v))
        elif w == 2:
            ln, i = _rv(b, i)
            if i + ln > len(b):
                raise ValueError("lunghezza")
            sub = b[i:i + ln]
            i += ln
            if depth < maxdepth and sub:
                try:
                    out.append((f, "m", pb_decode(sub, depth + 1, maxdepth)))
                    continue
                except ValueError:
                    pass
            out.append((f, "b", bytes(sub)))
        elif w == 1:
            if i + 8 > len(b):
                raise ValueError("fixed64")
            out.append((f, "d", bytes(b[i:i + 8])))
            i += 8
        elif w == 5:
            if i + 4 > len(b):
                raise ValueError("fixed32")
            out.append((f, "f", bytes(b[i:i + 4])))
            i += 4
        else:
            raise ValueError("wire type")
    return out


def pb_render(fields, ind=0):
    lines = []
    for f, t, v in fields:
        pad = " " * ind
        if t == "m":
            lines.append("%s%d {" % (pad, f))
            lines += pb_render(v, ind + 2)
            lines.append("%s}" % pad)
        elif t == "v":
            extra = ""
            if 0x01000000 <= v <= 0xFFFFFFFF or (v >> 32) in (0xFFFFFFFF,):
                try:      # valore che potrebbe essere un IPv4 (anche esteso con segno)
                    extra = "   (IPv4? %s)" % socket.inet_ntoa(struct.pack("!I", v & 0xFFFFFFFF))
                except struct.error:
                    pass
            lines.append("%s%d: %d%s" % (pad, f, v, extra))
        else:
            lines.append("%s%d: %s" % (pad, f, v.hex()))
    return lines


def _pb_score(fields):
    """Punteggio di plausibilita': i campi strutturati contano, i blob opachi no."""
    n = 0
    for f, t, v in fields:
        if f > 64:                       # numeri di campo alti: tipico di offset sbagliato
            n -= 3
        if t == "m":
            n += 1 + _pb_score(v)
        elif t in ("v", "d", "f"):
            n += 1
    return n


def try_protobuf(p):
    """Cerca l'offset (0..8) da cui il payload si decodifica per intero come protobuf
    scegliendo quello con piu' campi strutturati (offset spuri danno pochi campi)."""
    best = None
    for off in range(0, 9):
        if len(p) - off < 4:
            break
        try:
            f = pb_decode(p[off:])
        except ValueError:
            continue
        sc = _pb_score(f)
        if sc >= 4 and (best is None or sc > best[0]):
            best = (sc, off, f)
    return (best[1], best[2]) if best else None


def parse_iperf(p):
    """Traffico di test iperf2 (UDP): header con sequenza e timestamp, poi riempimento
    ripetuto '0123456789'. Ritorna dict oppure None."""
    if len(p) < 128:
        return None
    pat = b"0123456789"
    i = p.find(pat)
    if i < 0 or i > 512:
        return None
    tail = p[i:]
    if len(tail) < 64 or sum(1 for k, x in enumerate(tail) if x == pat[k % 10]) < 0.98 * len(tail):
        return None
    info = {"pattern_offset": i}
    seq = int.from_bytes(p[0:4], "big")
    sec = int.from_bytes(p[4:8], "big")
    usec = int.from_bytes(p[8:12], "big")
    if 1000000000 < sec < 2500000000 and usec < 1000000:
        info.update(seq=seq, ts=sec + usec / 1e6)
    return info


def parse_rtp(heads):
    """Riconosce un flusso RTP dai primi header (12 byte): versione 2, SSRC costante,
    payload type costante, numeri di sequenza consecutivi."""
    hs = [h for h in heads if len(h) >= 12]
    if len(hs) < 3 or any((h[0] >> 6) != 2 for h in hs):
        return None
    pts = set(h[1] & 0x7F for h in hs)
    ssrc = set(bytes(h[8:12]) for h in hs)
    if len(pts) != 1 or len(ssrc) != 1:
        return None
    seqs = [int.from_bytes(h[2:4], "big") for h in hs]
    good = sum(1 for a, b in zip(seqs, seqs[1:]) if ((b - a) & 0xFFFF) == 1)
    if good < 0.6 * (len(seqs) - 1):
        return None
    pt = pts.pop()
    return {"pt": pt, "ssrc": int.from_bytes(ssrc.pop(), "big"), "seq": seqs[0],
            "pt_name": RTP_PT.get(pt, "dynamic" if pt >= 96 else "PT %d" % pt)}


def parse_rtcp(p):
    """RTCP: versione 2 e packet type 200..204, lunghezza multipla di 4."""
    if len(p) >= 8 and len(p) % 4 == 0 and (p[0] >> 6) == 2 and 200 <= p[1] <= 204:
        names = {200: "Sender Report", 201: "Receiver Report", 202: "SDES",
                 203: "BYE", 204: "APP"}
        return {"type": names[p[1]], "ssrc": int.from_bytes(p[4:8], "big")}
    return None


def analyze_ts_chunks(chunks):
    """Analizza un TS interno (liste di datagram da 188*n byte): servizi, nomi, stream."""
    asm, watch, pmts, svc, nit = {}, {0: "pat", 0x11: "sdt"}, {}, {}, None
    count = collections.Counter()
    total = 0
    for ch in chunks:
        for i in range(0, len(ch) - TS_SIZE + 1, TS_SIZE):
            p = ch[i:i + TS_SIZE]
            if p[0] != 0x47:
                continue
            total += 1
            pid = ((p[1] & 0x1F) << 8) | p[2]
            count[pid] += 1
            role = watch.get(pid)
            if role is None:
                continue
            afc = (p[3] >> 4) & 3
            if not afc & 1:
                continue
            off = 4 + (1 + p[4] if afc & 2 else 0)
            if off >= TS_SIZE:
                continue
            a = asm.setdefault(pid, SectionAssembler())
            for s in a.feed(bool(p[1] & 0x40), p[3] & 15, p[off:]):
                if role == "pat" and s[0] == 0:
                    for prog, ppid in parse_pat(s).items():
                        watch.setdefault(ppid, "pmt")
                elif role == "pmt" and s[0] == 2:
                    pm = parse_pmt(s)
                    if pm:
                        pmts[pm["sid"]] = (pid, pm)
                elif role == "sdt" and s[0] == 0x42:
                    j = 11
                    while j + 5 <= len(s) - 4:
                        sid = (s[j] << 8) | s[j + 1]
                        dl = ((s[j + 3] & 0x0F) << 8) | s[j + 4]
                        for t, b in _descs(s[j + 5:j + 5 + dl]):
                            if t == 0x48 and len(b) > 2:
                                pl = b[1]
                                if 3 + pl <= len(b):      # [Superdish 7nov] guardia: service_name leggibile (prima b[2+pl] dava IndexError su SDT troncato)
                                    snl = b[2 + pl]
                                    nm = b[3 + pl:3 + pl + snl]
                                    svc[sid] = (b[2:2 + pl].decode("latin-1"), nm.decode("latin-1"))
                        j += 5 + dl
    services = []
    for sid, (ppid, pm) in sorted(pmts.items()):
        prov, name = svc.get(sid, ("", ""))
        services.append({"sid": sid, "name": name, "provider": prov, "pmt_pid": ppid,
                         "pcr_pid": pm["pcr_pid"],
                         "streams": [{"pid": st["pid"], "type": st["type"],
                                      "type_name": STREAM_TYPES.get(st["type"], "type 0x%02X" % st["type"]),
                                      "packets": count.get(st["pid"], 0)} for st in pm["streams"]]})
    return {"packets": total, "services": services}


def entropy_of(counter):
    n = float(sum(counter.values()))
    if n <= 0:
        return None
    import math
    return -sum((c / n) * math.log(c / n, 2) for c in counter.values() if c)


def classify(payload):
    """-> (kind, label, extra)."""
    if len(payload) >= TS_SIZE and len(payload) % TS_SIZE == 0 and payload[0] == 0x47:
        return "ts", "MPEG-TS dentro UDP", {}
    lct = parse_lct(payload)
    if lct:
        what = "FDT" if lct["toi"] == 0 else "object"
        return ("flute", "FLUTE/ALC (LCT v1) TSI=%d TOI=%d [%s]" % (lct["tsi"], lct["toi"], what), lct)
    ip = parse_iperf(payload)
    if ip:
        return "test", "iperf test traffic (0123456789 padding)", ip
    pb = try_protobuf(payload)
    if pb:
        return "protobuf", "Protocol Buffers-like (offset %d)" % pb[0], {"offset": pb[0]}
    if payload:
        printable = sum(1 for x in payload if 32 <= x < 127 or x in (9, 10, 13))
        if printable / float(len(payload)) > 0.9:
            return "text", "text (XML/JSON/SDP?)", {}
    return "unknown", "unknown", {}


def hexdump(b, maxlen=256):
    out = []
    for i in range(0, min(len(b), maxlen), 16):
        c = b[i:i + 16]
        out.append("%04x  %-47s  %s" % (i, " ".join("%02x" % x for x in c),
                                        "".join(chr(x) if 32 <= x < 127 else "." for x in c)))
    if len(b) > maxlen:
        out.append("... (%d bytes total)" % len(b))
    return "\n".join(out)


# ----------------------------------------------------------------------------
# Sonda
# ----------------------------------------------------------------------------

class Probe(object):
    def __init__(self, extra_pids=None):
        self.total = 0
        self.nulls = 0
        self.pid_packets = collections.Counter()
        self.pat = {}                      # program -> pmt pid
        self.pmt = {}                      # pmt pid -> dict
        self.watch = {0: "pat"}            # pid -> ruolo
        self.asm = {}                      # pid -> SectionAssembler
        self.table_ids = collections.defaultdict(collections.Counter)
        self.int_info = None
        self.flows = {}
        self.mpe_stats = collections.Counter()
        self.extra_pids = set(extra_pids or [])
        self.extra = {}
        self.t_first = None
        self.t_last = None
        self.cand = collections.Counter()       # PID candidati MPE (table_id 0x3E consecutivi)
        self.auto_mpe = set()                   # PID MPE non referenziati, autorilevati
        self.int_pids = set()                   # PID che trasportano l'INT
        self.pusi_n = collections.Counter()     # inizi di unita' per PID non noto
        self.rcs2_tids = collections.defaultdict(collections.Counter)
        self.ip_cand = collections.Counter()    # PID candidati "IPv4 in sezioni private"
        self.ipsec = {}                         # pid -> statistiche aggregate
        self.hist = {}                          # pid -> [Counter byte, n pacchetti] per l'entropia

    # -- ingresso pacchetti ---------------------------------------------------
    def feed_packet(self, pkt, t=None):
        if len(pkt) != TS_SIZE or pkt[0] != 0x47:
            return
        self.total += 1
        if t is not None:
            if self.t_first is None:
                self.t_first = t
            self.t_last = t
        pid = ((pkt[1] & 0x1F) << 8) | pkt[2]
        if pid == NULL_PID:
            self.nulls += 1
            return
        self.pid_packets[pid] += 1
        afc = (pkt[3] >> 4) & 3
        if not afc & 1:
            return
        off = 4
        if afc & 2:
            off += 1 + pkt[4]
        if off >= TS_SIZE:
            return
        payload = pkt[off:]
        pusi = bool(pkt[1] & 0x40)
        cc = pkt[3] & 0x0F

        if pid in self.extra_pids:
            e = self.extra.setdefault(pid, {"pusi": 0, "samples": [], "tids": collections.Counter()})
            if pusi:
                e["pusi"] += 1
            if len(e["samples"]) < 3 and payload[:16].hex() not in [x[:32] for x in e["samples"]]:
                e["samples"].append(bytes(payload[:32]).hex())

        h = self.hist.get(pid)
        if h is None:
            h = self.hist[pid] = [collections.Counter(), 0]
        if h[1] < ENTROPY_MAX_PKTS:
            h[0].update(payload)
            h[1] += 1

        role = self.watch.get(pid)
        if role is None and pusi and pid >= 0x20 and len(payload) > 4:
            ptr = payload[0]
            if 1 + ptr + 3 <= len(payload):
                tid = payload[1 + ptr]
                self.pusi_n[pid] += 1
                if tid in RCS2_TABLES:
                    self.rcs2_tids[pid][tid] += 1
                # MPE su PID non referenziati: tre sezioni 0x3E consecutive
                if tid == TID_MPE:
                    self.cand[pid] += 1
                    if self.cand[pid] >= 3:
                        self.watch[pid] = role = "dsmcc"
                        self.auto_mpe.add(pid)
                else:
                    self.cand[pid] = 0
                # IPv4 in sezioni private (user defined): lunghezza + checksum verificati, 3 di fila
                if 0xC0 <= tid <= 0xFE:
                    if ipsec_check(bytes(payload[1 + ptr:])) is not None:
                        self.ip_cand[pid] += 1
                        if self.ip_cand[pid] >= 3:
                            self.watch[pid] = role = "ipsec"
                            self.ipsec[pid] = {"tid": tid, "pkts": 0, "bytes": 0, "invalid": 0,
                                               "protos": collections.Counter(),
                                               "src": set(), "dst": set(), "prefix": set()}
                    else:
                        self.ip_cand[pid] = 0
        if role is None and pid not in self.extra_pids:
            return
        a = self.asm.get(pid)
        if a is None:
            a = self.asm[pid] = SectionAssembler()
        for s in a.feed(pusi, cc, payload):
            if pid in self.extra_pids:
                self.extra[pid]["tids"][s[0]] += 1
            if role is None:
                continue
            self.table_ids[pid][s[0]] += 1
            self._on_section(pid, role, s, t)

    def _on_section(self, pid, role, s, t):
        tid = s[0]
        if role == "pat" and tid == TID_PAT:
            self.pat = parse_pat(s)
            for prog, ppid in self.pat.items():
                self.watch.setdefault(ppid, "pmt")
        elif role == "pmt" and tid == TID_PMT:
            p = parse_pmt(s)
            if p:
                self.pmt[pid] = p
                for st in p["streams"]:
                    if st["type"] == STREAM_TYPE_DSMCC_D:
                        self.watch.setdefault(st["pid"], "dsmcc")
        elif role == "ipsec":
            self._on_ipsec(pid, s)
        elif role == "dsmcc":
            if tid == TID_MPE:
                self._on_mpe(pid, s, t)
            elif tid == TID_INT:
                self.int_pids.add(pid)
                info = parse_int(s)
                if info:
                    self.int_info = info

    def _on_ipsec(self, pid, s):
        st = self.ipsec[pid]
        ip = ipsec_check(s)
        if ip is None:
            st["invalid"] += 1
            return
        st["pkts"] += 1
        st["bytes"] += len(ip)
        st["protos"][ip[9]] += 1
        if len(st["src"]) < 20000:
            st["src"].add(ip[12:16])
        if len(st["dst"]) < 20000:
            st["dst"].add(ip[16:20])
        if len(st["prefix"]) < 5000:
            st["prefix"].add(bytes(s[3:5]))

    def _on_mpe(self, pid, s, t):
        if len(s) < 17:
            return
        flags = s[5]
        if flags & 0x30 or flags & 0x0C:           # scrambling payload / indirizzo
            self.mpe_stats["scrambled"] += 1
            return
        if s[6] != 0 or s[7] != 0:
            self.mpe_stats["fragmented"] += 1     # section_number/last: non gestiti
            return
        dg = s[12:-4]
        if flags & 0x02:                           # LLC/SNAP presente
            dg = dg[8:]
        ip = parse_ip_udp(dg)
        if ip is None:
            self.mpe_stats["non_ip"] += 1
            return
        if ip["ver"] == 4 and _ip_header_ok(dg) is None:   # [Superdish 8nov] ramo MPE: verifica il checksum IPv4 (come il ramo ipsec); una sezione corrotta ma valida in lunghezza fabbricava un flusso con chiave sbagliata
            self.mpe_stats["bad_cksum"] += 1
            return
        if ip["frag"]:
            self.mpe_stats["ip_fragmented"] += 1
        key = (pid, ip["src"], ip["sport"], ip["dst"], ip["dport"], ip["proto"])
        f = self.flows.get(key)
        if f is None:
            if len(self.flows) >= 4096:                   # [Superdish 8nov] tetto ai flussi: un mux ostile con sorgenti/porte random non deve gonfiare la memoria
                return
            f = self.flows[key] = {"count": 0, "bytes": 0, "t_first": t, "t_last": t,
                                   "payloads": set(), "sample": bytes(ip["payload"]),
                                   "ip": ip["ver"], "heads": [], "inner": [],
                                   "pmin": None, "pmax": 0}
        f["count"] += 1
        f["bytes"] += len(dg)
        f["t_last"] = t
        pl = bytes(ip["payload"])
        if len(f["payloads"]) < 50:
            f["payloads"].add(hashlib.md5(pl).hexdigest())
        if len(f["heads"]) < 8:
            f["heads"].append(pl[:12])
        f["pmin"] = len(pl) if f["pmin"] is None else min(f["pmin"], len(pl))
        f["pmax"] = max(f["pmax"], len(pl))
        if (len(pl) >= TS_SIZE and len(pl) % TS_SIZE == 0 and pl[0] == 0x47
                and len(f["inner"]) < INNER_MAX_DG):
            f["inner"].append(pl)

    # -- risultato ------------------------------------------------------------
    def result(self, ts_bitrate=None):
        if self.t_first is not None and self.t_last is not None and self.t_last > self.t_first:
            elapsed = self.t_last - self.t_first
        elif ts_bitrate:
            elapsed = self.total * TS_SIZE * 8.0 / ts_bitrate
        else:
            elapsed = None

        def kbps(nbytes):
            return (nbytes * 8.0 / elapsed / 1000.0) if elapsed else None

        # mappa (sid, tag) -> pid ricavata dalle PMT
        tagmap, declared = {}, {}
        for ppid, p in self.pmt.items():
            for st in p["streams"]:
                if st["type"] == STREAM_TYPE_DSMCC_D:
                    declared[st["pid"]] = {"sid": p["sid"], "tag": st["component_tag"],
                                           "db_id": st["db_id"]}
                    if st["component_tag"] is not None:
                        tagmap[(p["sid"], st["component_tag"])] = st["pid"]

        info = self.int_info
        rules = []
        if info:
            for r in info["rules"]:
                rules.append({"targets": r["targets"], "sid": r["sid"], "tag": r["tag"],
                              "pid": tagmap.get((r["sid"], r["tag"]))})

        flows = []
        for key, f in self.flows.items():
            pid, src, sp, dst, dp, proto = key
            kind, label, extra = classify(f["sample"])
            inner = None
            rtp = parse_rtp(f["heads"]) if proto == 17 else None
            if kind != "ts" and kind != "flute" and rtp:
                kind = "rtp"
                label = "RTP - %s, SSRC 0x%08X" % (rtp["pt_name"], rtp["ssrc"])
                extra = rtp
            elif kind == "unknown" and proto == 17:
                rtcp = parse_rtcp(f["sample"])
                if rtcp:
                    kind, label, extra = "rtcp", "RTCP - %s (SSRC 0x%08X)" % (rtcp["type"], rtcp["ssrc"]), rtcp
            if kind == "ts" and f["inner"]:
                inner = analyze_ts_chunks(f["inner"])
                if inner["services"]:
                    sv = inner["services"][0]
                    codecs = ", ".join(st["type_name"] for st in sv["streams"])
                    label = "Inner TS: %s%s (%s)" % (
                        sv["name"] or "SID %d" % sv["sid"],
                        " +%d services" % (len(inner["services"]) - 1) if len(inner["services"]) > 1 else "",
                        codecs)
            if proto != 17:
                kind, label = "ip", "IP proto %d" % proto
            exp, best = None, -1           # vince la regola piu' specifica (prefisso piu' lungo)
            for r in rules:
                for tg in r["targets"]:
                    m = _match_len(dst, tg)
                    if m > best:
                        best, exp = m, r["pid"]
            interval = None
            if f["count"] > 1 and f["t_first"] is not None and f["t_last"] > f["t_first"]:
                interval = (f["t_last"] - f["t_first"]) / (f["count"] - 1)
            flows.append({"pid": pid, "src": src, "sport": sp, "dst": dst, "dport": dp,
                          "proto": proto, "count": f["count"], "bytes": f["bytes"],
                          "kbps": kbps(f["bytes"]), "interval": interval,
                          "distinct": len(f["payloads"]), "kind": kind, "label": label,
                          "int_pid": exp, "sample": f["sample"], "info": extra,
                          "inner": inner, "plen": (f["pmin"], f["pmax"])})
        flows.sort(key=lambda x: (x["pid"], x["dst"], x["dport"], x["sport"]))
        pnames = {1: "ICMP", 2: "IGMP", 6: "TCP", 17: "UDP", 47: "GRE", 50: "ESP"}
        for pid, st in sorted(self.ipsec.items()):
            if st["pkts"] == 0:
                continue
            n = st["pkts"]
            mix = ", ".join("%s %d%%" % (pnames.get(p, "proto %d" % p), round(100.0 * c / n))
                            for p, c in st["protos"].most_common(4))
            label = "Unicast IP in 0x%02X sections (%s; %d distinct sources, %d distinct destinations)" % (
                st["tid"], mix, len(st["src"]), len(st["dst"]))
            flows.append({"pid": pid, "src": "various", "sport": 0, "dst": "various", "dport": 0,
                          "proto": 0, "count": n, "bytes": st["bytes"], "kbps": kbps(st["bytes"]),
                          "interval": None, "distinct": 0, "kind": "ipsec", "label": label,
                          "int_pid": None, "sample": b"", "inner": None, "plen": (None, None),
                          "info": {"tid": st["tid"], "protos": dict(st["protos"]),
                                   "src_n": len(st["src"]), "dst_n": len(st["dst"]),
                                   "prefix_n": len(st["prefix"]), "invalid": st["invalid"]}})

        pids = {}
        for pid, d in declared.items():
            n = self.pid_packets.get(pid, 0)
            pids[pid] = {"packets": n, "kbps": kbps(n * TS_SIZE), "sid": d["sid"],
                         "tag": d["tag"], "db_id": d["db_id"],
                         "sections": dict(self.table_ids.get(pid, {}))}
        silent = sorted(pid for pid, d in pids.items() if d["packets"] == 0)
        for pid in sorted(self.auto_mpe):
            if pid not in pids:
                n = self.pid_packets.get(pid, 0)
                pids[pid] = {"packets": n, "kbps": kbps(n * TS_SIZE), "sid": None, "tag": None,
                             "db_id": None, "auto": True,
                             "sections": dict(self.table_ids.get(pid, {}))}
        rcs2 = {}
        for pid, tids in self.rcs2_tids.items():
            n = sum(tids.values())
            if n >= 3 and n >= 0.8 * max(1, self.pusi_n.get(pid, 0)):
                pk_ = self.pid_packets.get(pid, 0)
                rcs2[pid] = {"tables": dict(tids), "packets": pk_, "kbps": kbps(pk_ * TS_SIZE)}
        all_pids = []
        for pid, n in self.pid_packets.items():
            hh = self.hist.get(pid)
            role = ("INT (IP/MAC Notification)" if pid in self.int_pids else
                    "declared MPE" if pid in declared else
                    "auto-detected MPE" if pid in self.auto_mpe else
                    "Unicast IP in 0x%02X sections" % self.ipsec[pid]["tid"] if pid in self.ipsec else
                    "DVB-RCS2: " + "/".join(RCS2_TABLES[t] for t in sorted(rcs2[pid]["tables"])) if pid in rcs2 else
                    "PSI/SI" if pid < 0x20 else
                    "PMT" if self.watch.get(pid) == "pmt" else "-")
            all_pids.append({"pid": pid, "packets": n, "pct": 100.0 * n / max(1, self.total),
                             "kbps": kbps(n * TS_SIZE), "role": role,
                             "entropy": entropy_of(hh[0]) if hh and hh[1] >= 20 else None})
        all_pids.sort(key=lambda x: -x["packets"])

        extra = {}
        for pid, e in self.extra.items():
            a = self.asm.get(pid)
            n = self.pid_packets.get(pid, 0)
            extra[pid] = {"packets": n, "kbps": kbps(n * TS_SIZE), "pusi": e["pusi"],
                          "duplicati": a.dups if a else 0, "samples": e["samples"],
                          "table_ids": dict(e["tids"])}
        return {"packets": self.total, "nulls": self.nulls, "elapsed": elapsed,
                "services": {p["sid"]: ppid for ppid, p in self.pmt.items()},
                "pids": pids, "silent": silent, "int": info and dict(info, rules=rules),
                "flows": flows, "mpe_stats": dict(self.mpe_stats), "extra": extra,
                "auto_mpe": sorted(self.auto_mpe), "all_pids": all_pids, "rcs2": rcs2}


# ----------------------------------------------------------------------------
# Esecuzione
# ----------------------------------------------------------------------------

def run(source, seconds=20, local_ip=None, stop_event=None, ts_bitrate=None,
        extra_pids=None, progress=None):
    """Analizza 'source' (URL UDP o percorso file .ts). Ritorna un dict risultato."""
    probe = Probe(extra_pids)
    if os.path.isfile(source):
        with open(source, "rb") as fh:
            idx = 0
            buf = bytearray()
            eof = False
            while not eof:
                chunk = fh.read(TS_SIZE * 1000)
                if chunk:
                    buf += chunk
                else:
                    eof = True
                # Via veloce: file allineato -> passo di 188, zero perdite come prima. Se perde il sync
                #   (file non allineato, M2TS 192B, glitch/CC error) riaggancia al prossimo 0x47 SUBITO,
                #   e all'EOF drena quello che resta: niente coda persa, mai "stream vuoto" per un file valido.
                i, n = 0, len(buf)
                while i + TS_SIZE <= n:
                    if buf[i] != 0x47:
                        j = buf.find(b"\x47", i + 1)
                        if j < 0:
                            i = n
                            break
                        if j + TS_SIZE > n and not eof:   # pacchetto non ancora intero: aspetto altri dati
                            i = j
                            break
                        i = j
                        continue
                    t = (idx * TS_SIZE * 8.0 / ts_bitrate) if ts_bitrate else None
                    probe.feed_packet(bytes(buf[i:i + TS_SIZE]), t)
                    idx += 1
                    i += TS_SIZE
                del buf[:i]
                if stop_event is not None and stop_event.is_set():
                    break
        return probe.result(ts_bitrate)

    host, port = parse_source(source)
    sock = _open_socket(host, port, local_ip)
    deadline = time.time() + max(1, seconds)
    last_prog = 0
    try:
        while time.time() < deadline:
            if stop_event is not None and stop_event.is_set():
                break
            try:
                d, _ = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                continue   # Windows: WSAECONNRESET da ICMP port-unreachable, transitorio
            t = time.monotonic()
            for pkt in ts_from_datagram(d):
                probe.feed_packet(pkt, t)
            if progress and time.time() - last_prog > 0.5:
                last_prog = time.time()
                try:
                    progress(max(0.0, seconds - (deadline - time.time())), probe.total)
                except Exception:
                    pass
    finally:
        sock.close()
    return probe.result()


# ----------------------------------------------------------------------------
# Testo
# ----------------------------------------------------------------------------

def _hx(v, hexmode=True, w=4):
    """Numero in esadecimale (0x07E4) o decimale (2020), come la casella 'HEX values'."""
    if v is None:
        return "-"
    return ("0x%0*X" % (w, v)) if hexmode else str(v)


def _fk(v):
    return "n/a" if v is None else ("%.2f" % v)


def format_report(res, hex_pids=True):
    L = []
    el = res.get("elapsed")
    L.append("TS packets: %d (null %d)   Analyzed duration: %s s"
             % (res["packets"], res["nulls"], "n/a" if el is None else "%.1f" % el))
    info = res.get("int")
    if info:
        L.append("")
        L.append("INT (IP/MAC Notification) - platform 0x%06X  %s  %s"
                 % (info["platform_id"], info["name"], info["provider"]))
        for r in info["rules"]:
            pid = r["pid"]
            L.append("  %-62s -> PID %s  (SID %s, component_tag %s)"
                     % (", ".join(r["targets"]) or "-",
                        _hx(pid, hex_pids) if pid is not None else "?",
                        _hx(r["sid"], hex_pids), r["tag"]))
    L.append("")
    L.append("MPE PIDs (declared in the PMT or auto-detected):")
    for pid, d in sorted(res["pids"].items()):
        if d.get("auto"):
            L.append("  PID %s  not referenced by the PMT, auto-detected MPE  packets %d  %s kb/s"
                     % (_hx(pid, hex_pids), d["packets"], _fk(d["kbps"])))
            continue
        L.append("  PID %s  SID %s tag %s  packets %d  %s kb/s  data_broadcast_id %s"
                 % (_hx(pid, hex_pids), _hx(d["sid"], hex_pids), d["tag"], d["packets"], _fk(d["kbps"]),
                    ("0x%04X" % d["db_id"]) if d["db_id"] is not None else "-"))
    if res["silent"]:
        L.append("  Declared but WITHOUT traffic: " + ", ".join(_hx(p, hex_pids) for p in res["silent"]))
    if res.get("rcs2"):
        L.append("")
        L.append("DVB-RCS2 signalling (table_id per ETSI EN 301 545-2):")
        for pid, d in sorted(res["rcs2"].items()):
            L.append("  PID %s  %s  (%d packets, %s kb/s)" % (
                _hx(pid, hex_pids),
                ", ".join("%s (0x%02X) x%d" % (RCS2_TABLES[t], t, c) for t, c in sorted(d["tables"].items())),
                d["packets"], _fk(d["kbps"])))
    L.append("")
    L.append("IP flows found in MPE: %d" % len(res["flows"]))
    for f in res["flows"]:
        if f["kind"] == "ipsec":
            L.append("  PID %s  %s  n=%d  %d B  %s kb/s"
                     % (_hx(f["pid"], hex_pids), f["label"], f["count"], f["bytes"], _fk(f["kbps"])))
            continue
        ok = ""
        if f["int_pid"] is not None:
            ok = "  [INT: %s]" % ("consistent" if f["int_pid"] == f["pid"] else "expected PID %s" % _hx(f["int_pid"], hex_pids))
        L.append("  PID %s  %s:%d -> %s:%d  n=%d  %d B  %s kb/s  every %s s  distinct payloads %d  => %s%s"
                 % (_hx(f["pid"], hex_pids), f["src"], f["sport"], f["dst"], f["dport"], f["count"], f["bytes"],
                    _fk(f["kbps"]), _fk(f["interval"]), f["distinct"], f["label"], ok))
        inner = f.get("inner")
        if inner and inner["services"]:
            for sv in inner["services"]:
                L.append("      inner service %d '%s' %s  PMT %s  PCR %s: %s" % (
                    sv["sid"], sv["name"], ("(" + sv["provider"] + ")") if sv["provider"] else "",
                    _hx(sv["pmt_pid"], hex_pids), _hx(sv["pcr_pid"], hex_pids),
                    ", ".join("%s %s" % (_hx(st["pid"], hex_pids), st["type_name"]) for st in sv["streams"])))
    if res["mpe_stats"]:
        L.append("  Note MPE: " + ", ".join("%s=%d" % kv for kv in res["mpe_stats"].items()))
    for pid, e in sorted(res.get("extra", {}).items()):
        L.append("")
        L.append("Extra PID %s: packets %d, %s kb/s, unit starts %d, duplicates %d, table_id %s"
                 % (_hx(pid, hex_pids), e["packets"], _fk(e["kbps"]), e["pusi"], e["duplicati"],
                    ", ".join("0x%02X%s x%d" % (t, (" (%s)" % tid_name(t)) if tid_name(t) else "", c)
                              for t, c in e["table_ids"].items()) or "-"))
        for s in e["samples"]:
            L.append("    sample: " + s)
    ap = [p for p in res.get("all_pids", []) if p["pid"] != NULL_PID][:15]
    if ap:
        L.append("")
        L.append("Active PIDs (entropy: ~7.5+ = compressed/encrypted data, <4 = tables or text):")
        for p in ap:
            L.append("  %-8s %6.2f%%  %8s kb/s  entropy %5s  %s" % (
                _hx(p["pid"], hex_pids), p["pct"], _fk(p["kbps"]),
                "n/a" if p["entropy"] is None else "%.2f" % p["entropy"], p["role"]))
    return "\n".join(L)


def flow_detail(f, hex_pids=True):
    """Testo di dettaglio per un flusso (hexdump + decodifica protobuf se possibile)."""
    if f["kind"] == "ipsec":
        i = f["info"]
        pn = {1: "ICMP", 2: "IGMP", 6: "TCP", 17: "UDP", 47: "GRE", 50: "ESP"}
        return "\n".join([
            "PID %s   %s" % (_hx(f["pid"], hex_pids), f["label"]),
            "IP packets: %d   IP bytes: %d   Invalid sections: %d" % (f["count"], f["bytes"], i["invalid"]),
            "Protocols: " + ", ".join("%s %d" % (pn.get(p, "proto %d" % p), c) for p, c in sorted(i["protos"].items())),
            "Distinct 2-byte prefixes: %d" % i["prefix_n"], "",
            "Structure of each section (verified on length and IPv4 checksum):",
            "  table_id 0x%02X | 2 bytes flags+length | 2-byte prefix | IPv4 datagram | 4 trailing bytes" % i["tid"],
            "  section_length = IPv4 total length + 6",
            "Addresses are not listed: this is traffic of the network terminals."])
    L = ["%s:%d -> %s:%d   PID %s   %s" % (f["src"], f["sport"], f["dst"], f["dport"],
                                           _hx(f["pid"], hex_pids), f["label"]),
         "Datagrams: %d   IP bytes: %d   Distinct payloads: %d" % (f["count"], f["bytes"], f["distinct"]),
         "", "UDP payload (first datagram):", hexdump(f["sample"])]
    inner = f.get("inner")
    if inner and inner["services"]:
        L += ["", "Inner TS (%d packets analyzed):" % inner["packets"]]
        for sv in inner["services"]:
            L.append("  service %d '%s' %s  PMT %s  PCR %s" % (
                sv["sid"], sv["name"], sv["provider"], _hx(sv["pmt_pid"], hex_pids),
                _hx(sv["pcr_pid"], hex_pids)))
            for st in sv["streams"]:
                L.append("    %s  %s  (%d packets)" % (_hx(st["pid"], hex_pids), st["type_name"], st["packets"]))
    info = f.get("info") or {}
    if f["kind"] == "rtp":
        L += ["", "RTP: payload type %d (%s), SSRC 0x%08X, first sequence %d, payload length %s-%s bytes"
              % (info["pt"], info["pt_name"], info["ssrc"], info["seq"], f["plen"][0], f["plen"][1])]
    if f["kind"] == "test" and "ts" in info:
        when = datetime.datetime.fromtimestamp(info["ts"], datetime.timezone.utc)
        L += ["", "iperf test: sequence %d, sender timestamp %s UTC"
              % (info["seq"], when.strftime("%Y-%m-%d %H:%M:%S"))]
    pb = try_protobuf(f["sample"]) if f["kind"] == "protobuf" else None
    if pb:
        L += ["", "Protocol Buffers wire-format decoding (offset %d, unknown schema):" % pb[0]]
        L += pb_render(pb[1])
    return "\n".join(L)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    src = sys.argv[1]
    secs = int(sys.argv[2]) if len(sys.argv) > 2 else 20
    br = float(sys.argv[3]) if len(sys.argv) > 3 else None
    r = run(src, secs, ts_bitrate=br)
    print(format_report(r))
