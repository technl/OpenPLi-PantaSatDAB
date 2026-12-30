# -*- coding: utf-8 -*-
"""Publish a single owned radio bouquet; do not edit unrelated bouquets."""
from ..i18n import tr
import os
import shutil
import tempfile
from . import canali_dab as db
from ..satellites import sat_position
from .. import bouquet_tree
import re

FILENAME = bouquet_tree.FILENAME
TITLE = bouquet_tree.TITLE


def _atomic(path, content):
    with open(path + ".tmp", "w", encoding="utf-8", newline="\n") as f:
        f.write(content)
    os.replace(path + ".tmp", path)


def publish(etc="/etc/enigma2", cartella=db.QUI, positions=None):
    """Use linked satellite data and preserve unrelated services and bouquets.
    Restore the old database and mapping if publishing fails.
    """
    targets = [os.path.join(etc, x) for x in
               ("lamedb", "lamedb5", "bouquets.radio", FILENAME)]
    targets.append(os.path.join(cartella, db.MAPPA_RADIO))
    targets.extend(os.path.join(etc,name) for name in bouquet_tree.owned(etc))
    import glob
    targets.extend(glob.glob(os.path.join(cartella,"elenchi","*.json")))
    with tempfile.TemporaryDirectory(prefix="vh-dab-bouquet-") as backup:
        saved = {}
        for i, name in enumerate(targets):
            if os.path.isfile(name):
                dest = os.path.join(backup, str(i))
                shutil.copy2(name, dest)
                saved[name] = dest
        try:
            r = db.inietta(etc, cartella, scrivi=False)
            if not r.get("ok"):
                raise RuntimeError(r.get("msg", tr("Frequenties niet voorbereid")))
            r_tuning = r
            r = db.bouquet_radio(etc, cartella, scrivi=False, lista="radio",
                                 posizioni=positions)
            if not r.get("ok"):
                raise RuntimeError(r.get("msg", tr("Geen geschikte DAB-zenders gevonden")))
            groups = {}
            tuning = r_tuning["righe"]
            for el in r["per_elenco"]:
                t=el["t"]
                sat=t.get("sat")
                pol=str(t.get("pol","")).upper()
                match=re.fullmatch(r"([HVLR])(?:-IS(\d+))?",pol)
                if not match:
                    continue
                isi=int(match.group(2)) if match.group(2) is not None else -1
                try:
                    khz=int(round(float(t.get("freq"))*1000))
                except (ValueError,TypeError):
                    khz=0
                # Use the actual known tuning definition, rather than a rounded old scan frequency.
                candidates=[d for d in tuning if d["sat"]==sat and d["pol_txt"]==match.group(1)
                            and d["isi"]==isi and abs(d["khz"]-khz)<=4000]
                if candidates:
                    khz=min(candidates,key=lambda d:abs(d["khz"]-khz))["khz"]
                key=(sat_position(sat),khz,match.group(1),isi)
                groups.setdefault(key,[]).extend((name,stations) for name,stations in el["ensembles"] if stations)
            count=bouquet_tree.write(etc,groups)
            # Retain this pre-export copy, independently of other backend backups.
            for name in targets:
                if name in saved and name in targets[:5]:
                    shutil.copy2(saved[name], name + ".BAK_vhretrodab_bouquet")
            return count
        except Exception:
            for member in bouquet_tree.owned(etc):
                path=os.path.join(etc,member)
                if path not in targets:
                    os.remove(path)
            for name in targets:
                if name in saved:
                    shutil.copy2(saved[name], name)
                elif os.path.isfile(name):
                    os.remove(name)
            raise
