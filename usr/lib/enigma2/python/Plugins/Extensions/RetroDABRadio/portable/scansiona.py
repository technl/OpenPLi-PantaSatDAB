# -*- coding: utf-8 -*-
"""
scansiona.py - Scansione di un transponder DAB dal segnale vero (decoder, DVB-NET).
Fa girare dab_service.py con la sorgente dvbnet:// (tutti gli ensemble del PID),
aspetta che l'elenco di ensemble e radio smetta di crescere e lo salva in JSON
(stesso formato di salva_elenco.py, con il canale collegato "sref").

Uso (lo lancia il plugin, ma si puo' provare da PuTTY):
    python3 scansiona.py --sat 7.0E --freq 12567 --pol V --pid 101 --sref "1:0:..."
Opzioni: --ifc dvb0_0 (default: auto)  --max 90 (secondi)  --calma 10 (secondi senza novita')
         --file registrazione.ts (prova sul PC al posto del segnale vero)
Stampa righe JSON di avanzamento: {"ev":"scan",...} e alla fine {"ev":"done",...} o {"ev":"fail",...}
"""
import json
import os
import subprocess
import sys
import threading
import time

QUI = os.path.dirname(os.path.abspath(__file__))
VERSIONE_FORMATO = 1


def opzione(nome, predefinito):
    if nome in sys.argv:
        i = sys.argv.index(nome)
        if i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return predefinito


def stampa(**ev):
    print(json.dumps(ev, ensure_ascii=False), flush=True)


sat = opzione("--sat", "0.0E")
freq = opzione("--freq", "0")
pol = opzione("--pol", "X").upper()
pid = int(opzione("--pid", "101"))
ifc = opzione("--ifc", "auto")
sref = opzione("--sref", "")
MAX = float(opzione("--max", "90"))
CALMA = float(opzione("--calma", "10"))
file_ts = opzione("--file", "")
eti_spec = opzione("--eti", "")                           # ETI nel PID: "7031:ni:0,7131:ni:0"
eti_modi = {}                                             # pid -> "ni:0" (salvato nel JSON per l'ascolto)
for parte in [x for x in eti_spec.split(",") if x.strip()]:
    f = parte.split(":")
    eti_modi[int(f[0])] = ":".join(f[1:]) or "ni"
ponte = None
con_dvbnet = not file_ts and not eti_spec and "--ponte" not in sys.argv
nome_json = opzione("--out", os.path.join(QUI, "%s_%s%s.json" % (sat, freq, pol)))

if file_ts:
    cmd = [sys.executable, "-u", os.path.join(QUI, "dab_service.py"), "--file", file_ts, "--no-audio"]
elif eti_spec or "--ponte" in sys.argv:                  # ETI, o EDI che DVB-NET scarta: ponte demux -> UDP
    via_ponte = "--ponte" in sys.argv and not eti_spec
    cmd = [sys.executable, "-u", os.path.join(QUI, "dab_service.py"), "--source", "udp://@127.0.0.1:5567",
           "--no-audio"] + (["--eti", eti_spec] if eti_spec else [])
    ponte = subprocess.Popen([sys.executable, "-u", os.path.join(QUI, "ponte_demux.py"),
                              "--pid", ",".join(str(p) for p in eti_modi) if eti_spec else str(pid), "--porta", "5567", "--demux", opzione("--demux", "0")],
                             cwd=QUI, stdout=sys.stderr, stderr=sys.stderr)
else:
    cmd = [sys.executable, "-u", os.path.join(QUI, "dab_service.py"),
           "--source", "dvbnet://%s?pid=%d" % (ifc, pid), "--no-audio"]
t0 = time.time()
p = subprocess.Popen(cmd, cwd=QUI, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

stato = {"elenco": None, "impronta": None, "t_novita": time.time(), "fine_file": False, "errore": None}


def leggi():
    for riga in iter(p.stdout.readline, b""):
        try:
            e = json.loads(riga.decode("utf-8", "replace"))
        except ValueError:
            continue
        tipo = e.get("ev")
        if tipo == "ensembles":
            lst = [x for x in e.get("list", []) if x.get("dest") != "ip-radio"]
            # impronta: ensemble con nome + radio con nome (cambia finche' arrivano novita')
            impronta = tuple(sorted((x.get("dest"), x.get("label"),
                                     tuple(sorted(str(s.get("name")) for s in x.get("services", []))))
                                    for x in lst))
            if impronta != stato["impronta"]:
                stato["impronta"] = impronta
                stato["t_novita"] = time.time()
            stato["elenco"] = dict(e, list=lst)
        elif tipo == "log" and "fine del file" in e.get("msg", ""):
            stato["fine_file"] = True
        elif tipo == "error":
            stato["errore"] = e.get("msg")


threading.Thread(target=leggi, daemon=True).start()

ultimo_avviso = 0
while True:
    time.sleep(0.5)
    adesso = time.time()
    el = stato["elenco"]
    n_ens = len(el["list"]) if el else 0
    n_rad = sum(len(x.get("services", [])) for x in el["list"]) if el else 0
    if adesso - ultimo_avviso >= 1:
        ultimo_avviso = adesso
        stampa(ev="scan", secs=int(adesso - t0), ensembles=n_ens, radios=n_rad)
    if p.poll() is not None:
        break
    if stato["fine_file"]:
        time.sleep(2)
        break
    if n_ens and adesso - stato["t_novita"] >= CALMA:
        break                                             # niente di nuovo da CALMA secondi: finito
    if adesso - t0 >= MAX:
        break
    if not n_ens and adesso - t0 >= (10 if con_dvbnet else 25):   # DVB-NET muto: si passa presto alla riserva
        break                                             # 25 s senza nessun ensemble: inutile aspettare

try:
    p.stdin.write(b'{"cmd":"quit"}\n')
    p.stdin.flush()
    p.wait(timeout=10)
except Exception:
    p.kill()
if ponte is not None:                                     # il ponte libera i filtri del demux su SIGTERM
    ponte.terminate()
    try:
        ponte.wait(timeout=5)
    except Exception:
        ponte.kill()

el = stato["elenco"]
if not el or not el["list"]:
    err = p.stderr.read().decode("utf-8", "replace").strip()[-400:]
    stampa(ev="fail", msg="no DAB ensemble found on PID %d" % pid, detail=stato["errore"] or err)
    sys.exit(1)

# --- salvataggio (stesso formato di salva_elenco.py) ---
ensemble = []
for en in el["list"]:
    radio = []
    for s in en.get("services", []):
        r = {"name": s.get("name") or ("SId %s" % s.get("sid")), "sid": s.get("sid"), "subch": s.get("subch"),
             "kind": s.get("kind"), "kbps": s.get("kbps"), "prot": s.get("prot")}
        if r["subch"] is None:
            continue                                      # senza sottocanale non si puo' ascoltare
        radio.append(r)
    voce = {"dest": en.get("dest"), "pid": en.get("pid") or pid, "label": en.get("label"),
            "eid": en.get("eid"), "services": radio}
    if globals().get("via_ponte"):
        voce["via"] = "ts"                                # DVB-NET non riceve: ascolto col ponte
    if voce["pid"] in eti_modi:
        voce["eti"] = eti_modi[voce["pid"]]               # ETI nel PID: serve all'ascolto (ponte + --eti)
    ensemble.append(voce)

adesso = time.strftime("%Y-%m-%d %H:%M:%S")
creato = adesso
vecchio_sref = ""
vecchi_pid = []
if os.path.exists(nome_json):
    try:
        with open(nome_json, "r", encoding="utf-8") as f:
            vecchio = json.load(f)
        creato = vecchio.get("created", adesso)
        vecchio_sref = vecchio.get("sref", "")
        if "--unisci" in sys.argv:                        # altro PID dello stesso transponder: si aggiunge
            nuovi = set(e.get("dest") for e in ensemble)
            ensemble = [e for e in vecchio.get("ensembles", [])
                        if e.get("pid") != pid and e.get("dest") not in nuovi] + ensemble
            vecchi_pid = vecchio.get("mpe_pids", [])
    except Exception:
        pass
dati = {"format": VERSIONE_FORMATO,
        "transponder": {"sat": sat, "freq": int(freq) if str(freq).isdigit() else freq, "pol": pol},
        "created": creato, "updated": adesso,
        "source": "scan" if not file_ts else os.path.basename(file_ts),
        "mpe_pids": sorted(set(el.get("mpe_pids", [pid])) | set(vecchi_pid)),
        "ensembles": ensemble}
if vecchio_sref.upper().startswith("1:0:1:DAB:"):          # segnaposto del bouquet DAB+ (tasto BLU): si tiene
    dati["sref"] = vecchio_sref
elif sref or vecchio_sref:
    dati["sref"] = sref or vecchio_sref
tmp = nome_json + ".tmp"
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(dati, f, ensure_ascii=False, indent=1)
os.replace(tmp, nome_json)
stampa(ev="done", file=os.path.basename(nome_json), ensembles=len(ensemble),
       radios=sum(len(e["services"]) for e in ensemble), secs=int(time.time() - t0))
