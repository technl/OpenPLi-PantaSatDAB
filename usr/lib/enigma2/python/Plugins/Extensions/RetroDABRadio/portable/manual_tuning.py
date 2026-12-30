"""Portable DAB manual tuning definitions, independent of Enigma2 GUI."""
from ..i18n import tr
import json
import os
from .. import online_lists

PATH = os.path.join(online_lists.DIRECTORY, "manual-transponders.json")
POL = {"H": 0, "V": 1, "L": 2, "R": 3}
FEC = online_lists.FEC
PLS = online_lists.PLS

def definition(orbit, khz, sr, pol, system, modulation, fec, isi=-1, mode="gold", code=0):
    orbit, khz, sr, isi, code = map(int, (orbit, khz, sr, isi, code))
    # standard input accepts 5-digit MHz as well as exact kHz.
    if 3000 <= khz <= 13500:
        khz *= 1000
    if not (0 <= orbit < 3600 and 3000000 <= khz <= 13500000 and 100 <= sr <= 70000
            and -1 <= isi <= 255 and 0 <= code <= 262143):
        raise ValueError(tr("Controleer satelliet, frequentie, symbolrate en MIS/PLS."))
    if pol not in POL or system not in ("S", "S2") or modulation not in ("QPSK", "8PSK") or fec not in FEC or mode not in PLS:
        raise ValueError(tr("Onbekende tunerinstelling."))
    if system == "S" and (modulation != "QPSK" or isi >= 0):
        raise ValueError(tr("DVB-S gebruikt QPSK en geen MIS."))
    if isi < 0:
        code, mode = 0, "gold"
    sat = "%.1f%s" % ((orbit if orbit <= 1800 else 3600-orbit)/10.0, "E" if orbit <= 1800 else "W")
    mhz = int(round(khz/1000.0))
    return dict(sat=sat, orb=orbit, khz=khz, sr=sr*1000, pol=POL[pol], pol_txt=pol,
                s2=system=="S2", mod=1 if modulation=="QPSK" else 2, fec=FEC[fec],
                isi=isi, pls=(code,PLS[mode]), manual=True,
                chiave="%s_%d%s%s"%(sat,mhz,pol,"-IS%d"%isi if isi>=0 else ""),
                nome="%s %d%s DAB%s"%(sat,mhz,pol," IS%d"%isi if isi>=0 else ""))

def spec(row):
    return dict(orbit=row["orb"], khz=row["khz"], sr=row["sr"]//1000, pol=row["pol_txt"],
                system="S2" if row["s2"] else "S", modulation="QPSK" if row["mod"]==1 else "8PSK",
                fec=next(k for k,v in FEC.items() if v==row["fec"]), isi=row["isi"],
                mode=next(k for k,v in PLS.items() if v==row["pls"][1]), code=row["pls"][0])

def matches(a,b):
    return (a["orb"],a["pol"],a["isi"])==(b["orb"],b["pol"],b["isi"]) and abs(a["khz"]-b["khz"])<=4000

def load(path=None):
    try:
        data=json.loads(online_lists.read(path or PATH))
        if not isinstance(data,list) or len(data)>512:
            raise ValueError(tr("Ongeldige handmatige lijst."))
        return [definition(**item) for item in data]
    except FileNotFoundError:
        return []

def merge(rows, extra):
    result=list(rows)
    for row in extra:
        result=[r for r in result if not matches(r,row)]
        result.append(row)
    return result

def store(row,path=None):
    path=path or PATH
    rows=merge(load(path),[row])
    online_lists.atomic(path,json.dumps([spec(r) for r in rows],indent=2).encode("utf-8"))
