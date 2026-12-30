# -*- coding: utf-8 -*-
"""
crea_precompilati.py - Elenchi JSON "precompilati" per transponder che non si ricevono (o non ancora scansionati),
da lanciare SUL DECODER nella cartella del plugin. Poi si collegano al canale col tasto GIALLO.

1) Stessi ensemble su un altro satellite (copiati da un JSON gia' scansionato dal segnale vero):
     19.2E 12460 H  -> 23.5E 12168 V   (Bundesmux: PID 4121 e 4122, stessi indirizzi EDI)
     9.0E 12092 H   -> 28.2E 11425 H   (D1 National, D1 Scotland, SDL: ETI-NA PID 1062, 1065, 1063)
2) Radio IP (MPE) dal file radio_ip.txt -> un JSON per transponder (es. 7.0E_12554V.json)

Un JSON gia' esistente (es. scansionato dal segnale) NON si sovrascrive, tranne con --forza.
Le radio IP si rifanno sempre (il file di testo comanda), tenendo il canale collegato col GIALLO.
Uso: python3 crea_precompilati.py [--forza]
"""
import json
import os
import sys
import time

QUI = os.path.dirname(os.path.abspath(__file__))
ELENCHI = os.path.join(QUI, "elenchi")
FORZA = "--forza" in sys.argv
ADESSO = time.strftime("%Y-%m-%d %H:%M:%S")

COPIE = [  # (da, sat, freq, pol, PID da tenere o None = tutti)
    ("19.2E_12460H.json", "23.5E", 12168, "V", None),
    ("9.0E_12092H.json", "28.2E", 11425, "H", [1062, 1063, 1065]),
]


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


def scrivi(nome, dati):
    tmp = os.path.join(ELENCHI, nome + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(dati, f, ensure_ascii=False, indent=1)
    os.replace(tmp, os.path.join(ELENCHI, nome))


def leggi(nome):
    with open(os.path.join(ELENCHI, nome), "r", encoding="utf-8") as f:
        return json.load(f)


os.makedirs(ELENCHI, exist_ok=True)

# 1) copie da un altro satellite
for da, sat, freq, pol, tieni in COPIE:
    nome = "%s_%d%s.json" % (sat, freq, pol)
    gia = trova_elenco(ELENCHI, sat, freq, pol)          # anche con qualche MHz di scarto
    if gia:
        nome = os.path.basename(gia[0])
    if not os.path.exists(os.path.join(ELENCHI, da)):
        print("SALTO %s: manca %s (scansionalo prima col VERDE)" % (nome, da))
        continue
    if os.path.exists(os.path.join(ELENCHI, nome)) and not FORZA:
        print("SALTO %s: esiste gia' (per rifarlo: --forza)" % nome)
        continue
    src = leggi(da)
    ens = [e for e in src.get("ensembles", []) if tieni is None or e.get("pid") in tieni]
    dati = {"format": src.get("format", 1), "transponder": {"sat": sat, "freq": freq, "pol": pol},
            "created": ADESSO, "updated": ADESSO, "source": "precompiled from " + da,
            "mpe_pids": src.get("mpe_pids", []), "ensembles": ens}
    scrivi(nome, dati)
    print("CREATO %s: %d ensemble, %d radio (da %s)" % (nome, len(ens), sum(len(e.get("services", [])) for e in ens), da))

# 2) radio IP da radio_ip.txt
gruppi = {}                                               # (sat, freq, pol) -> [radio]
try:
    with open(os.path.join(QUI, "radio_ip.txt"), "r", encoding="utf-8", errors="replace") as f:
        for n, riga in enumerate(f, 1):
            riga = riga.split("#", 1)[0].strip()
            if not riga:
                continue
            campi = [c.strip() for c in riga.split("|")]
            try:
                sat, freq, pol = campi[0].split()
                pid = int(campi[1], 0)
                ip, porta = campi[2].rsplit(":", 1)
                int(porta)
                nome = campi[3] if len(campi) > 3 and campi[3] else campi[2]
            except (ValueError, IndexError):
                print("radio_ip.txt riga %d ignorata: %s" % (n, riga))
                continue
            gruppi.setdefault((sat, int(freq), pol.upper()), []).append(
                {"name": nome, "sid": None, "subch": None, "kind": "AAC", "kbps": None, "prot": "IP (MPE)",
                 "src": "%s:%s" % (ip, porta), "pid": pid})
except OSError:
    print("radio_ip.txt non trovato: niente radio IP")

for (sat, freq, pol), radio in sorted(gruppi.items()):
    nome = "%s_%d%s.json" % (sat, freq, pol)
    gia = trova_elenco(ELENCHI, sat, freq, pol)          # elenco gia' esistente (anche con qualche MHz di scarto)
    if gia:
        nome, freq = os.path.basename(gia[0]), gia[1]
    percorso = os.path.join(ELENCHI, nome)
    vecchio = {}
    if os.path.exists(percorso):
        try:
            vecchio = leggi(nome)
        except Exception:
            vecchio = {}
    altri = [e for e in vecchio.get("ensembles", []) if e.get("dest") != "ip-radio"]   # DAB eventuali: si tengono
    dati = {"format": 1, "transponder": {"sat": sat, "freq": freq, "pol": pol},
            "created": vecchio.get("created", ADESSO), "updated": ADESSO, "source": "radio_ip.txt",
            "mpe_pids": sorted(set(r["pid"] for r in radio)),
            "ensembles": altri + [{"dest": "ip-radio", "pid": radio[0]["pid"], "label": "IP radio (MPE)", "eid": None,
                                   "services": radio}]}
    if vecchio.get("sref"):
        dati["sref"] = vecchio["sref"]                    # canale collegato col GIALLO: si tiene
    scrivi(nome, dati)
    print("RADIO IP %s: %d radio" % (nome, len(radio)))
