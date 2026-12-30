# -*- coding: utf-8 -*-
"""
canali_dab.py - Canali segnaposto per le frequenze DAB (tasto BLU del plugin) e bouquet "DAB+".

Da transponder_dab.txt, per ogni frequenza:
  - se il transponder c'e' gia' nella lista canali (stessi sat/frequenza +-3 MHz/polarita'/stream) si usa quello,
    con i suoi parametri esatti; altrimenti se ne crea uno (onid 0DAB = "fatto da PantaSat DAB");
  - un canale segnaposto (SID 0DAB, nome es. "7.0E 12567V DAB", provider "PantaSat DAB") su quel transponder;
  - tutti nel bouquet userbouquet.vhretrodab_dab.tv ("DAB+"), aggiunto in fondo a bouquets.tv.
Si aggiornano lamedb5 e lamedb (Enigma2 li tiene allineati), con backup. Ripetendo, i segnaposto si rifanno
da zero (niente doppioni); gli altri canali non si toccano.
Infine tutti gli elenchi JSON di quelle frequenze prendono il loro segnaposto (niente GIALLO, niente TV dietro).

Nel plugin: prima eDVBDB.saveServicelist(), poi inietta(), poi reloadServicelist() + reloadBouquets().
Prova sul PC: python canali_dab.py --etc cartella_con_copie   (lavora sulle copie)
"""
import glob
import zlib
import json
import os
import shutil
import sys
import time

QUI = os.path.dirname(os.path.abspath(__file__))
SID = 0x0DAC
ONID_NOSTRO = "0dac"
PROVIDER = "van HUNEN DAB"
BOUQUET = "userbouquet.vhretrodab_dab.tv"
POL = {"H": 0, "V": 1, "L": 2, "R": 3}
PLS = {"ROOT": 0, "GOLD": 1, "COMBO": 2}
PROVIDER_RADIO = "van HUNEN DAB Radio"                         # canali "una radio = una voce" (bouquet DAB+ Radio)
BOUQUET_RADIO = "userbouquet.vhretrodab_radio.tv"
MAPPA_RADIO = "bouquet_radio.map"                         # canale -> radio, letto dal plugin allo zapping
SID_RADIO = 0xE000                                        # primo SID dei canali radio su ogni transponder
IMPOSTAZIONI = "impostazioni.txt"                         # lista=tv | lista=radio: dove va il bouquet DAB+


def provider_is(line, provider):
    # lamedb4 provider line or trailing lamedb5 provider field, not a prefix.
    return line.split(",p:", 1)[-1].split(",", 1)[0].removeprefix("p:") == provider


def station_key(tp, file, ensemble, station):
    return json.dumps([*tp, file, str(ensemble.get("dest")),
                       str(station.get("src") or station.get("sid") or station.get("subch"))],
                      ensure_ascii=False, separators=(",", ":"))


def lista_canali(cartella=QUI):
    """'tv' (predefinita) o 'radio': in quale lista di Enigma2 va il bouquet DAB+.
    Lista Radio per le immagini che con i canali TV senza video danno errore ("nessuna traccia video nella PMT")."""
    try:
        with open(os.path.join(cartella, IMPOSTAZIONI), "r", encoding="utf-8") as f:
            for r in f:
                if r.strip().lower().startswith("lista="):
                    return "radio" if r.split("=", 1)[1].strip().lower() == "radio" else "tv"
    except OSError:
        pass
    return "tv"


def imposta_lista(valore, cartella=QUI):
    with open(os.path.join(cartella, IMPOSTAZIONI), "w", encoding="utf-8") as f:
        f.write("# PantaSat DAB: bouquet DAB+ nella lista TV o Radio di Enigma2 / DAB+ bouquet in the TV or Radio list\n"
                "lista=%s\n" % ("radio" if valore == "radio" else "tv"))


def orbitale(sat):
    """'7.0E' -> 70, '5.0W' -> -50 (come in lamedb)."""
    v = int(round(float(sat[:-1]) * 10))
    return (3600 - v) if sat.upper().endswith("W") else v


def leggi_righe(percorso):
    righe = []
    with open(percorso, "r", encoding="utf-8", errors="replace") as f:
        for n, r in enumerate(f, 1):
            r = r.split("#", 1)[0].strip()
            if not r:
                continue
            t = r.split()
            try:
                sat, freq, pol, sr = t[0], float(t[1]), t[2].upper(), int(t[3])
                d = {"sat": sat, "orb": orbitale(sat), "khz": int(round(freq * 1000)), "pol": POL[pol[0]],
                     "pol_txt": pol[0], "sr": sr * 1000, "s2": True, "isi": -1, "pls": (0, 1), "mod": 2, "fec": 0}
            except (ValueError, IndexError, KeyError):
                print("transponder_dab.txt riga %d ignorata: %s" % (n, r))
                continue
            for x in t[4:]:
                X = x.upper()
                if X in ("S", "DVB-S"):
                    d["s2"] = False
                elif X in ("S2", "DVB-S2"):
                    d["s2"] = True
                elif X in ("QPSK", "8PSK"):
                    d["mod"] = 1 if X == "QPSK" else 2
                elif X.startswith("FEC"):
                    d["fec"] = {"1/2":1,"2/3":2,"3/4":3,"5/6":4,"7/8":5,"8/9":6,"3/5":7,"4/5":8,"9/10":9}.get(X[3:],0)
                elif X.startswith("IS") and X[2:].isdigit():
                    d["isi"] = int(X[2:])
                else:
                    for nome, modo in PLS.items():
                        if X.startswith(nome) and X[len(nome):].isdigit():
                            d["pls"] = (int(X[len(nome):]), modo)
            mhz = int(round(d["khz"] / 1000.0))
            d["chiave"] = "%s_%d%s%s" % (sat, mhz, d["pol_txt"], ("-IS%d" % d["isi"]) if d["isi"] >= 0 else "")
            d["nome"] = "%s %d%s DAB%s" % (sat, mhz, d["pol_txt"], (" IS%d" % d["isi"]) if d["isi"] >= 0 else "")
            righe.append(d)
    return righe


def _feparm(t):
    """'s:12564000:35300000:1:2:-50:2:0:1:2:0:2,MIS/PLS:11:131070:1' -> (khz, pol, orb, isi)"""
    parti = t.split(",")
    c = parti[0].split(":")
    isi = -1
    for p in parti[1:]:
        if p.startswith("MIS/PLS:"):
            isi = int(p.split(":")[1])
    return int(c[1]), int(c[3]), int(c[5]) % 3600, isi


def nuovo_transponder(d):
    """Riga t: di lamedb5 + blocco di lamedb v4 per un transponder creato da noi."""
    orb_ns = d["orb"] if d["orb"] >= 0 else 3600 + d["orb"]
    mhz = int(round(d["khz"] / 1000.0))
    ns = (orb_ns << 16) | (mhz & 0x7FFF) | ((d["pol"] & 1) << 15)
    tsid = d["isi"] + 1 if d["isi"] >= 0 else 0
    chiave = ("%08x" % ns, "%04x" % tsid, ONID_NOSTRO)
    base = "%d:%d:%d:%d:%d:2:0" % (d["khz"], d["sr"], d["pol"], d["fec"], d["orb"])
    if d["s2"] or d["isi"] >= 0:
        base += ":1:%d:0:2" % d["mod"]                                # DVB-S2, 8PSK (il demodulatore S2 si adatta), roll-off 0.35, pilot auto
    mis5 = (",MIS/PLS:%d:%d:%d" % (d["isi"], d["pls"][0], d["pls"][1])) if d["isi"] >= 0 else ""
    mis4 = (":%d:%d:%d" % (d["isi"], d["pls"][0], d["pls"][1])) if d["isi"] >= 0 else ""
    r5 = "t:%s:%s:%s,s:%s%s" % (chiave + (base, mis5))
    r4 = "%s:%s:%s\n\ts %s%s\n/" % (chiave + (base, mis4))
    return chiave, r5, r4


TOLLERANZA_MHZ = 4                                        # stesso transponder anche se l'aggancio differisce di qualche MHz


def stesso_transponder(d, sat, freq, pol):
    """d = riga di transponder_dab.txt; sat/freq/pol di un elenco JSON (pol con l'eventuale '-ISn')."""
    try:
        pol_d = d["pol_txt"] + (("-IS%d" % d["isi"]) if d["isi"] >= 0 else "")
        return (str(sat) == d["sat"] and str(pol).upper() == pol_d.upper()
                and abs(float(freq) - d["khz"] / 1000.0) <= TOLLERANZA_MHZ)
    except (KeyError, TypeError, ValueError):
        return False


def frequenze_mpe(cartella=QUI):
    """Frequenze delle radio IP (MPE) di radio_ip.txt, come (sat, MHz, polarita')."""
    chiavi = set()
    try:
        with open(os.path.join(cartella, "radio_ip.txt"), "r", encoding="utf-8", errors="replace") as f:
            for r in f:
                r = r.split("#", 1)[0].strip()
                if not r:
                    continue
                try:
                    sat, freq, pol = r.split("|")[0].split()
                    chiavi.add((sat, float(freq), pol.upper()[0]))
                except ValueError:
                    continue
    except OSError:
        pass
    return chiavi


def bouquet_radio(etc="/etc/enigma2", cartella=QUI, scrivi=True, lista=None, posizioni=None):
    """Bouquet "DAB+ Radio": una voce per ogni radio degli elenchi JSON, nella lista canali normale.
    Ogni radio diventa un canale finto (provider "PantaSat Radio", SID da D000) sul transponder del canale
    collegato al suo elenco ("sref": il segnaposto del BLU o il canale del GIALLO). bouquet_radio.map dice
    al plugin quale radio corrisponde a ogni canale. Ripetendo si rifa' tutto da zero (niente doppioni)."""
    f5, f4 = os.path.join(etc, "lamedb5"), os.path.join(etc, "lamedb")
    tipo = 2 if (lista or lista_canali(cartella)) == "radio" else 1   # 1 = canale TV, 2 = canale radio
    esito, letti, saltati = [], [], 0
    for fj in sorted(glob.glob(os.path.join(cartella, "elenchi", "*.json"))):
        try:
            with open(fj, "r", encoding="utf-8") as f:
                dati = json.load(f)
        except Exception as ex:
            esito.append("%s: JSON non leggibile (%s)" % (os.path.basename(fj), ex))
            continue
        t = dati.get("transponder", {})
        c = str(dati.get("sref") or "").split(":")
        try:
            tsid, onid, ns = int(c[4], 16), int(c[5], 16), int(c[6], 16)
        except (IndexError, ValueError):
            saltati += 1
            esito.append("%s: nessun canale collegato (prima 'Add channels')" % os.path.basename(fj))
            continue
        try:
            pos = orbitale(str(t.get("sat")))
        except ValueError:
            pos = 9999
        if posizioni and pos not in posizioni:
            continue
        letti.append((pos, str(t.get("freq")), fj, dati, (ns, tsid, onid)))
    letti.sort(key=lambda x: x[:3])                       # da ovest a est, poi per frequenza
    per_elenco = []                                       # per aggiorna_bouquet: radio di ogni elenco, per ensemble

    # ---- SID gia' usati dagli altri canali (non si toccano) e pulizia dei canali radio vecchi
    l5 = open(f5, "r", encoding="utf-8", errors="replace").read().split("\n") if os.path.exists(f5) else []
    l4 = open(f4, "r", encoding="utf-8", errors="replace").read().split("\n") if os.path.exists(f4) else []
    occupati, tenute = {}, []                             # (ns, tsid, onid) -> SID usati
    for r in l5:
        if r.startswith("s:"):
            if provider_is(r, PROVIDER_RADIO):
                continue                                  # canale radio vecchio
            try:
                c = r[2:].split(",")[0].split(":")
                occupati.setdefault((int(c[1], 16), int(c[2], 16), int(c[3], 16)), set()).add(int(c[0], 16))
            except (IndexError, ValueError):
                pass
        tenute.append(r)
    if not l5:                                            # solo lamedb v4
        sezione = None
        for i, r in enumerate(l4):
            if r == "services":
                sezione = "s"
            elif r == "end":
                sezione = None
            elif sezione == "s" and r.count(":") >= 5 and not r.startswith("p:"):
                if i + 2 < len(l4) and provider_is(l4[i + 2], PROVIDER_RADIO):
                    continue
                try:
                    c = r.split(":")
                    occupati.setdefault((int(c[1], 16), int(c[2], 16), int(c[3], 16)), set()).add(int(c[0], 16))
                except (IndexError, ValueError):
                    pass

    # Keep the DVB SID of previously exported stations stable between scans.
    # Reserve old IDs before allocating new ones, so adding a station does not
    # redirect a previously copied favorite to another station.
    old_ids, reserved = {}, {}
    try:
        old_map = json.load(open(os.path.join(cartella, MAPPA_RADIO), encoding="utf-8"))
        for ref, station in old_map.items():
            c = ref.split(":")
            tp = (int(c[6], 16), int(c[4], 16), int(c[5], 16))
            id_ = int(c[3], 16)
            key = station_key(tp, station.get("file"), station, station)
            if SID_RADIO <= id_ < 0xFFFF:
                old_ids[key] = id_
                reserved.setdefault(tp, set()).add(id_)
    except (OSError, ValueError, TypeError, IndexError, AttributeError):
        pass
    nuovi_s5, nuovi_s4, bouquet, mappa, marcatori = [], [], [], {}, 0
    for pos, freq, fj, dati, tp in letti:
        ns, tsid, onid = tp
        t = dati.get("transponder", {})
        questo = {"file": os.path.basename(fj), "t": t, "sref": dati.get("sref"), "ensembles": []}
        per_elenco.append(questo)
        for e in dati.get("ensembles", []):
            servizi = sorted(e.get("services") or [], key=lambda s: str(s.get("name") or "").lower())
            if not servizi:
                continue
            gruppo = (str(e.get("label") or e.get("dest")).replace('"', "'").replace("\n", " ").replace("\r", " "), [])
            questo["ensembles"].append(gruppo)
            marcatori += 1                                # riga di separazione col nome dell'ensemble
            titolo = "%s %s%s - %s" % (t.get("sat"), t.get("freq"), t.get("pol"), e.get("label") or e.get("dest"))
            titolo = titolo.replace('"', "'").replace("\n", " ").replace("\r", " ")
            bouquet.append("#SERVICE 1:64:%d:0:0:0:0:0:0:0::%s\n#DESCRIPTION %s" % (marcatori, titolo, titolo))
            for s in servizi:
                key = station_key(tp, os.path.basename(fj), e, s)
                used = occupati.setdefault(tp, set())
                sid = old_ids.get(key)
                if sid is None or sid in used:
                    span = 0xFFFF - SID_RADIO
                    sid = SID_RADIO + zlib.crc32(key.encode("utf-8")) % span
                    for _ in range(span):
                        if sid not in used and sid not in reserved.get(tp, ()):
                            break
                        sid = SID_RADIO + (sid - SID_RADIO + 1) % span
                    else:
                        esito.append("%s: geen vrije radio SID voor %s" % (os.path.basename(fj), s.get("name")))
                        continue
                used.add(sid)
                nome = str(s.get("name") or "?").replace('"', "'").replace("\n", " ").replace("\r", " ").strip() or "?"
                testa = "%04x:%08x:%04x:%04x:%d:0:0" % (sid, ns, tsid, onid, tipo)
                nuovi_s5.append('s:%s,"%s",p:%s' % (testa, nome, PROVIDER_RADIO))
                nuovi_s4.append("%s\n%s\np:%s" % (testa, nome, PROVIDER_RADIO))
                sref = "1:0:%d:%X:%X:%X:%X:0:0:0:" % (tipo, sid, tsid, onid, ns)
                bouquet.append("#SERVICE %s\n#DESCRIPTION %s" % (sref, nome))
                gruppo[1].append("#SERVICE %s\n#DESCRIPTION %s" % (sref, nome))
                mappa[sref.rstrip(":")] = {"file": os.path.basename(fj), "dest": e.get("dest"), "subch": s.get("subch"),
                                           "sid": s.get("sid"), "src": s.get("src"), "name": s.get("name")}
    if not mappa:
        return {"ok": False, "msg": "no station list with a linked channel (use 'Add channels' first)",
                "dettagli": esito}

    stamp = time.strftime("%Y%m%d_%H%M%S")
    for f in (f5, f4, os.path.join(etc, "bouquets.tv"), os.path.join(etc, "bouquets.radio")):
        if os.path.exists(f):
            shutil.copy2(f, f + ".BAK_vhretrodab")

    # ---- lamedb5: canali radio in fondo
    if l5:
        while tenute and tenute[-1] == "":
            tenute.pop()
        tenute += nuovi_s5
        with open(f5 + ".tmp", "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(tenute) + "\n")
        os.replace(f5 + ".tmp", f5)

    # ---- lamedb v4: stessa cosa (blocchi di 3 righe)
    if l4:
        out, i, sezione = [], 0, None
        while i < len(l4):
            r = l4[i]
            if r == "transponders":
                sezione = "t"
            elif r == "services":
                sezione = "s"
            elif r == "end" and sezione == "t":
                sezione = None
            elif r == "end" and sezione == "s":
                out += [x for b in nuovi_s4 for x in b.split("\n")]
                sezione = None
            elif sezione == "s" and i + 2 < len(l4) and r.count(":") >= 6 and provider_is(l4[i + 2], PROVIDER_RADIO):
                i += 3                                    # canale radio vecchio (testa, nome, provider)
                continue
            out.append(r)
            i += 1
        with open(f4 + ".tmp", "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(out))
        os.replace(f4 + ".tmp", f4)

    # ---- bouquet "DAB+ Radio" in fondo alla lista TV (solo col vecchio modo; aggiorna_bouquet fa le cartelle)
    if scrivi:
        with open(os.path.join(etc, BOUQUET_RADIO), "w", encoding="utf-8", newline="\n") as f:
            f.write("#NAME DAB+ Radio\n" + "\n".join(bouquet) + "\n")
        _metti_in_bouquets_tv(etc, BOUQUET_RADIO)

    # ---- mappa canale -> radio per il plugin
    pm = os.path.join(cartella, MAPPA_RADIO)
    with open(pm + ".tmp", "w", encoding="utf-8") as f:
        json.dump(mappa, f, ensure_ascii=False, indent=1)
    os.replace(pm + ".tmp", pm)
    return {"ok": True, "radio": len(mappa), "gruppi": marcatori, "saltati": saltati, "backup": stamp,
            "dettagli": esito, "per_elenco": per_elenco}


def togli_bouquet_radio(etc="/etc/enigma2", cartella=QUI):
    """Toglie il bouquet "DAB+ Radio": canali radio finti, file del bouquet, riga in bouquets.tv e mappa.
    Gli elenchi JSON e i segnaposto del bouquet "DAB+" non si toccano."""
    f5, f4, btv = os.path.join(etc, "lamedb5"), os.path.join(etc, "lamedb"), os.path.join(etc, "bouquets.tv")
    stamp = time.strftime("%Y%m%d_%H%M%S")
    for f in (f5, f4, btv):
        if os.path.exists(f):
            shutil.copy2(f, f + ".BAK_vhretrodab")
    tolti = 0
    if os.path.exists(f5):
        l5 = open(f5, "r", encoding="utf-8", errors="replace").read().split("\n")
        tenute = [r for r in l5 if not (r.startswith("s:") and provider_is(r, PROVIDER_RADIO))]
        tolti = len(l5) - len(tenute)
        with open(f5 + ".tmp", "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(tenute))
        os.replace(f5 + ".tmp", f5)
    if os.path.exists(f4):
        l4 = open(f4, "r", encoding="utf-8", errors="replace").read().split("\n")
        out, i, sezione, n4 = [], 0, None, 0
        while i < len(l4):
            r = l4[i]
            if r == "services":
                sezione = "s"
            elif r == "end":
                sezione = None
            elif sezione == "s" and i + 2 < len(l4) and r.count(":") >= 6 and provider_is(l4[i + 2], PROVIDER_RADIO):
                i += 3
                n4 += 1
                continue
            out.append(r)
            i += 1
        tolti = tolti or n4
        with open(f4 + ".tmp", "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(out))
        os.replace(f4 + ".tmp", f4)
    if os.path.exists(btv):
        righe = open(btv, "r", encoding="utf-8", errors="replace", newline="").read().splitlines(True)
        with open(btv, "w", encoding="utf-8", newline="") as f:
            f.write("".join(r for r in righe if BOUQUET_RADIO not in r))
    for f in (os.path.join(etc, BOUQUET_RADIO), os.path.join(cartella, MAPPA_RADIO)):
        try:
            os.remove(f)
        except OSError:
            pass
    return {"ok": True, "tolti": tolti, "backup": stamp}


def inietta(etc="/etc/enigma2", cartella=QUI, scrivi=True, extra=None):
    f5, f4 = os.path.join(etc, "lamedb5"), os.path.join(etc, "lamedb")
    righe = leggi_righe(os.path.join(cartella, "transponder_dab.txt"))
    if os.path.abspath(cartella) == QUI and etc == "/etc/enigma2":
        try:
            from ..online_lists import merge
        except ImportError:
            sys.path.insert(0, os.path.dirname(QUI))
            from online_lists import merge
        righe = merge(righe)
        try:
            from .manual_tuning import load as load_manual, merge as merge_manual
            righe = merge_manual(righe, load_manual())
        except ImportError:
            pass
        except (OSError, ValueError, TypeError, KeyError) as ex:
            print("Manual DAB list not loaded: %s" % ex)
    if extra:
        from .manual_tuning import merge as merge_manual
        righe = merge_manual(righe, extra)
    if not righe:
        return {"ok": False, "msg": "transponder_dab.txt is empty"}
    mpe = frequenze_mpe(cartella)                         # frequenze di radio_ip.txt: segnaposto "MPE", non "DAB"
    for d in righe:
        if any(stesso_transponder(d, s, f, p) for s, f, p in mpe):
            d["nome"] = d["nome"].replace(" DAB", " MPE")
    stamp = time.strftime("%Y%m%d_%H%M%S")
    for f in (f5, f4, os.path.join(etc, "bouquets.tv"), os.path.join(etc, "bouquets.radio")):
        if os.path.exists(f):
            shutil.copy2(f, f + ".BAK_vhretrodab")

    # ---- lamedb5: transponder esistenti (non nostri) e pulizia dei segnaposto vecchi
    l5 = open(f5, "r", encoding="utf-8", errors="replace").read().split("\n") if os.path.exists(f5) else []
    esistenti = []                                        # (khz, pol, orb, isi, (ns, tsid, onid))
    tenute = []
    for r in l5:
        if r.startswith("t:"):
            testa, _, fe = r.partition(",")
            ns, tsid, onid = testa[2:].split(":")
            if onid.lower() == ONID_NOSTRO:
                continue                                  # nostro: si rifa'
            if fe.startswith("s:"):
                try:
                    esistenti.append(_feparm(fe) + ((ns.lower(), tsid.lower(), onid.lower()),))
                except (ValueError, IndexError):
                    pass
        elif r.startswith("s:") and provider_is(r, PROVIDER):
            continue                                      # segnaposto vecchio
        tenute.append(r)

    if not l5 and os.path.exists(f4):
        lines = open(f4, "r", encoding="utf-8", errors="replace").read().splitlines()
        section = None
        for i,r in enumerate(lines):
            if r in ("transponders","services"): section=r
            elif r == "end": section=None
            elif section == "transponders" and not r.startswith("\t") and r.count(":")==2 and i+1<len(lines):
                key=tuple(x.lower() for x in r.split(":"))
                fe=lines[i+1].strip()
                if key[2]!=ONID_NOSTRO and fe.startswith("s "):
                    try:
                        vals=fe[2:].split(":")
                        isi=int(vals[11]) if len(vals)>13 else -1
                        esistenti.append((int(vals[0]),int(vals[2]),int(vals[4])%3600,isi,key))
                    except (ValueError,IndexError):
                        pass
    if not (os.path.exists(f4) or os.path.exists(f5)):
        return {"ok":False,"msg":"Geen bestaande Enigma2-zenderdatabase gevonden"}

    nuovi_t5, nuovi_t4, nuovi_s5, nuovi_s4, bouquet, esito = [], [], [], [], [], []
    for d in righe:
        trovato = None
        for khz, pol, orb, isi, chiave in esistenti:
            if not d.get("manual") and orb == d["orb"] and pol == d["pol"] and abs(khz - d["khz"]) <= 3000 and isi == d["isi"]:
                trovato = chiave
                break
        if trovato:
            chiave = trovato
            esito.append("%s: transponder gia' presente" % d["nome"])
        else:
            chiave, r5, r4 = nuovo_transponder(d)
            nuovi_t5.append(r5)
            nuovi_t4.append(r4)
            esito.append("%s: transponder creato" % d["nome"])
        ns, tsid, onid = chiave
        nuovi_s5.append('s:%04x:%s:%s:%s:1:0:0,"%s",p:%s' % (SID, ns, tsid, onid, d["nome"], PROVIDER))
        nuovi_s4.append("%04x:%s:%s:%s:1:0:0\n%s\np:%s" % (SID, ns, tsid, onid, d["nome"], PROVIDER))
        d["sref"] = "1:0:1:%X:%X:%X:%X:0:0:0:" % (SID, int(tsid, 16), int(onid, 16), int(ns, 16))
        bouquet.append("#SERVICE %s\n#DESCRIPTION %s" % (d["sref"], d["nome"]))

    # lamedb5: transponder nuovi dopo l'ultimo t:, servizi in fondo
    if l5:
        ultimo_t = max([i for i, r in enumerate(tenute) if r.startswith("t:")] or [len(tenute) - 1])
        tenute[ultimo_t + 1:ultimo_t + 1] = nuovi_t5
        while tenute and tenute[-1] == "":
            tenute.pop()
        tenute += nuovi_s5
        with open(f5 + ".tmp", "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(tenute) + "\n")
        os.replace(f5 + ".tmp", f5)

    # ---- lamedb v4: stessa cosa (blocchi di 3 righe)
    if os.path.exists(f4):
        l4 = open(f4, "r", encoding="utf-8", errors="replace").read().split("\n")
        out, i, sezione = [], 0, None
        while i < len(l4):
            r = l4[i]
            if r == "transponders":
                sezione = "t"
            elif r == "services":
                sezione = "s"
            elif r == "end" and sezione == "t":
                out += [x for b in nuovi_t4 for x in b.split("\n")]
                sezione = None
            elif r == "end" and sezione == "s":
                out += [x for b in nuovi_s4 for x in b.split("\n")]
                sezione = None
            elif sezione == "t" and r.count(":") == 2 and not r.startswith("\t") and r.split(":")[2].lower() == ONID_NOSTRO:
                i += 3                                    # transponder nostro vecchio (testa, s ..., /)
                continue
            elif sezione == "s" and i + 2 < len(l4) and r.count(":") >= 6 and provider_is(l4[i + 2], PROVIDER):
                i += 3                                    # segnaposto vecchio (testa, nome, provider)
                continue
            out.append(r)
            i += 1
        with open(f4 + ".tmp", "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(out))
        os.replace(f4 + ".tmp", f4)

    # ---- bouquet "DAB+" in fondo alla lista TV (solo col vecchio modo; aggiorna_bouquet fa le cartelle)
    if scrivi:
        with open(os.path.join(etc, BOUQUET), "w", encoding="utf-8", newline="\n") as f:
            f.write("#NAME DAB+\n" + "\n".join(bouquet) + "\n")
        _metti_in_bouquets_tv(etc, BOUQUET)

    # ---- elenchi JSON senza canale collegato (o col segnaposto vecchio): si collega il segnaposto
    collegati = 0
    for fj in glob.glob(os.path.join(cartella, "elenchi", "*.json")):
        try:
            with open(fj, "r", encoding="utf-8") as f:
                dati = json.load(f)
            t = dati.get("transponder", {})
            vecchio = dati.get("sref", "")
            giusta = [d for d in righe if stesso_transponder(d, t.get("sat"), t.get("freq"), t.get("pol"))]
            if giusta:                                    # sempre il segnaposto: schermo nero, niente TV ferma dietro
                if vecchio != giusta[0]["sref"]:
                    dati["sref"] = giusta[0]["sref"]
                    with open(fj + ".tmp", "w", encoding="utf-8") as f:
                        json.dump(dati, f, ensure_ascii=False, indent=1)
                    os.replace(fj + ".tmp", fj)
                    collegati += 1
        except Exception as ex:
            esito.append("%s: JSON non aggiornato (%s)" % (os.path.basename(fj), ex))
    n_nuovi = len(nuovi_t5) if l5 else len(nuovi_t4)
    return {"ok": True, "canali": len(righe), "transponder_nuovi": n_nuovi, "json_collegati": collegati,
            "backup": stamp, "dettagli": esito, "righe": righe}


def _metti_in_bouquets_tv(etc, nome, ext="tv"):
    """Aggiunge il bouquet in fondo a bouquets.tv (o bouquets.radio) se non c'e' (si tengono gli a-capo del file)."""
    btv = os.path.join(etc, "bouquets." + ext)
    riga_b = '#SERVICE 1:7:%s:0:0:0:0:0:0:0:FROM BOUQUET "%s" ORDER BY bouquet' % ("2" if ext == "radio" else "1", nome)
    testo = open(btv, "r", encoding="utf-8", errors="replace", newline="").read() if os.path.exists(btv) \
        else ("#NAME User - Bouquets (Radio)\n" if ext == "radio" else "#NAME User - Bouquets (TV)\n")
    if ('"%s"' % nome) not in testo:
        acapo = "\r\n" if "\r\n" in testo else "\n"
        with open(btv, "w", encoding="utf-8", newline="") as f:
            f.write(testo.rstrip("\r\n") + acapo + riga_b + acapo)


def _togli_da_bouquets_tv(etc, nome, ext="tv"):
    """Toglie la riga del bouquet da bouquets.tv (o bouquets.radio) e il file del bouquet."""
    btv = os.path.join(etc, "bouquets." + ext)
    if os.path.exists(btv):
        righe_b = open(btv, "r", encoding="utf-8", errors="replace", newline="").read().splitlines(True)
        nuove = [r for r in righe_b if ('"%s"' % nome) not in r]
        if len(nuove) != len(righe_b):
            with open(btv, "w", encoding="utf-8", newline="") as f:
                f.write("".join(nuove))
    try:
        os.remove(os.path.join(etc, nome))
    except OSError:
        pass


def prepara_frequenze(etc="/etc/enigma2", cartella=QUI):
    """Frequenze di transponder_dab.txt pronte per la sintonia dal plugin: transponder e canali segnaposto in
    lamedb (creati se mancano), NON nel bouquet. Salva frequenze.json (sat, nome, sref, ...) per il menu del plugin."""
    r = inietta(etc, cartella, scrivi=False)
    if not r.get("ok"):
        return r
    lista = [{"sat": d["sat"], "khz": d["khz"], "pol": d["pol_txt"] + (("-IS%d" % d["isi"]) if d["isi"] >= 0 else ""),
              "nome": d["nome"], "sref": d["sref"]} for d in r["righe"]]
    pf = os.path.join(cartella, "frequenze.cache")       # NON .json: il plugin sposta i *.json in elenchi/
    with open(pf + ".tmp", "w", encoding="utf-8") as f:
        json.dump(lista, f, ensure_ascii=False, indent=1)
    os.replace(pf + ".tmp", pf)
    r["frequenze"] = len(lista)
    return r


def _titolo(n, testo, segno="----------"):
    """Riga di titolo (non selezionabile) nello stile dei settings Vhannibal: ---------- Testo ----------
    (ensemble); per la frequenza segno "==========" cosi' si distingue."""
    s = "%s %s %s" % (segno, testo, segno)
    return "#SERVICE 1:64:%d:0:0:0:0:0:0:0::%s\n#DESCRIPTION %s" % (n, s, s)


def aggiorna_bouquet(etc="/etc/enigma2", cartella=QUI, solo_frequenze=False, lista=None):
    """Un solo bouquet "DAB+" con una cartella (sotto-bouquet) per satellite. In ogni satellite, per frequenza:
    titolo, canale segnaposto per agganciare / scansionare, poi gli ensemble gia' scansionati con le loro radio.
    solo_frequenze=True: le radio si tolgono, restano frequenze e segnaposto."""
    r1 = inietta(etc, cartella, scrivi=False)             # segnaposto + elenchi collegati
    if not r1.get("ok"):
        return r1
    lista = lista or lista_canali(cartella)
    ext = "radio" if lista == "radio" else "tv"           # lista TV (predefinita) o lista Radio di Enigma2
    altro = "tv" if ext == "radio" else "radio"
    principale = "userbouquet.vhretrodab_dab." + ext
    if solo_frequenze:
        togli_bouquet_radio(etc, cartella)
        r2 = {"ok": False, "radio": 0}
    else:
        r2 = bouquet_radio(etc, cartella, scrivi=False, lista=lista)   # canali delle radio + mappa
        if not r2.get("ok"):
            togli_bouquet_radio(etc, cartella)            # nessuna radio: via quelle vecchie
    _togli_da_bouquets_tv(etc, BOUQUET_RADIO)             # vecchio bouquet separato "DAB+ Radio"
    elenchi = r2.get("per_elenco", []) if r2.get("ok") else []

    satelliti, usati = {}, set()                          # sat -> [(kHz, titolo, sref, [elenchi])]
    for d in r1["righe"]:
        el = [x for x in elenchi if stesso_transponder(d, x["t"].get("sat"), x["t"].get("freq"), x["t"].get("pol"))]
        usati.update(x["file"] for x in el)
        satelliti.setdefault(d["sat"], []).append((d["khz"], d["nome"], d["sref"], el))
    for x in elenchi:                                     # elenchi di frequenze che non stanno in transponder_dab.txt
        if x["file"] in usati:
            continue
        t = x["t"]
        try:
            khz = float(t.get("freq")) * 1000
        except (TypeError, ValueError):
            khz = 0
        satelliti.setdefault(str(t.get("sat")), []).append(
            (khz, "%s %s%s" % (t.get("sat"), t.get("freq"), t.get("pol")), x.get("sref"), [x]))

    def chiave_sat(s):
        try:
            return orbitale(s)
        except ValueError:
            return 9999

    nomi_file, n_radio = [], 0
    for sat in sorted(satelliti, key=chiave_sat):
        # "subbouquet.": Enigma2 (OpenATV) rinomina in .del gli userbouquet.* che non stanno in bouquets.tv
        nome_file = "subbouquet.vhretrodab_dab_%s.%s" % (sat.replace(".", "_").replace(" ", ""), ext)
        righe_b, m = ["#NAME %s" % sat], 0
        for khz, titolo, sref, el in sorted(satelliti[sat], key=lambda v: (v[0], v[1])):
            corto = titolo[len(sat) + 1:] if titolo.startswith(sat + " ") else titolo   # nella cartella del sat: "12567V DAB"
            if not any(x["ensembles"] for x in el):
                continue                                  # frequenza non scansionata: la sintonia la fa il plugin
            m += 1                                        # titolo della frequenza (non selezionabile)
            righe_b.append(_titolo(m, corto, "=========="))   # frequenza: ========== 11604V DAB ==========
            for x in el:
                for nome_ens, voci in x["ensembles"]:
                    m += 1
                    righe_b.append(_titolo(m, nome_ens))
                    righe_b += voci
                    n_radio += len(voci)
        if len(righe_b) == 1:
            continue                                      # satellite senza radio: niente cartella
        with open(os.path.join(etc, nome_file), "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(righe_b) + "\n")
        nomi_file.append(nome_file)
    vecchi = []
    for e in ("tv", "radio"):                             # anche quelli dell'altra lista (cambio TV <-> Radio)
        vecchi += (glob.glob(os.path.join(etc, "subbouquet.vhretrodab_dab_*." + e)) +      # satelliti non piu' presenti
                   glob.glob(os.path.join(etc, "userbouquet.vhretrodab_dab_*." + e)) +     # nomi della prima prova
                   glob.glob(os.path.join(etc, "*bouquet.vhretrodab_*.%s.del" % e)))       # avanzi rinominati da Enigma2
    for vecchio in vecchi:
        if os.path.basename(vecchio) not in nomi_file:
            try:
                os.remove(vecchio)
            except OSError:
                pass
    _togli_da_bouquets_tv(etc, "userbouquet.vhretrodab_dab." + altro, altro)   # il DAB+ sta in una lista sola
    if nomi_file:
        tb = "2" if ext == "radio" else "1"
        with open(os.path.join(etc, principale), "w", encoding="utf-8", newline="\n") as f:
            f.write("#NAME DAB+\n" + "".join('#SERVICE 1:7:%s:0:0:0:0:0:0:0:FROM BOUQUET "%s" ORDER BY bouquet\n' % (tb, n)
                                             for n in nomi_file))
        _metti_in_bouquets_tv(etc, principale, ext)
    else:
        _togli_da_bouquets_tv(etc, principale, ext)       # nessuna radio: niente bouquet DAB+
    return {"ok": True, "lista": ext, "canali": r1["canali"], "transponder_nuovi": r1["transponder_nuovi"],
            "json_collegati": r1["json_collegati"], "satelliti": len(nomi_file), "radio": n_radio,
            "saltati": r2.get("saltati", 0), "dettagli": r1.get("dettagli", []) + r2.get("dettagli", [])}


if __name__ == "__main__":
    etc = sys.argv[sys.argv.index("--etc") + 1] if "--etc" in sys.argv else "/etc/enigma2"
    if "--frequenze" in sys.argv:
        r = prepara_frequenze(etc)
        r.pop("righe", None)
    elif "--bouquet" in sys.argv:
        r = aggiorna_bouquet(etc, solo_frequenze="--solo-frequenze" in sys.argv)
        r.pop("righe", None)
    elif "--togli-radio" in sys.argv:
        r = togli_bouquet_radio(etc)
    else:
        r = bouquet_radio(etc) if "--radio" in sys.argv else inietta(etc)
    for x in r.get("dettagli", []):
        print("  " + x)
    print({k: v for k, v in r.items() if k != "dettagli"})
