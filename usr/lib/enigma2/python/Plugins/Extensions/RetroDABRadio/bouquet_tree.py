"""Radio bouquet tree owned by van HUNEN. No changes to unrelated bouquets."""
from .i18n import tr
import glob
import os
import re
import shutil
import tempfile
from .satellites import orbital_label
from .online_lists import atomic

FILENAME = "userbouquet.vhretrodab_dab.radio"
TITLE = "VanHUNENdab"
PREFIX = "subbouquet.vhretrodab_dab_"
INDEX = "bouquets.radio"

def clean(value):
    return str(value or "").replace("\r"," ").replace("\n"," ").strip()

def directory(name):
    return '#SERVICE 1:7:2:0:0:0:0:0:0:0:FROM BOUQUET "%s" ORDER BY bouquet' % name

def marker(i, name):
    name = "---------- %s ----------" % clean(name)
    return "#SERVICE 1:64:%d:0:0:0:0:0:0:0::%s\n#DESCRIPTION %s" % (i, name, name)

def frequency_label(khz):
    return ("%.3f"%(khz/1000.0)).rstrip("0").rstrip(".") if khz else tr("frequentie onbekend")

def group_title(key):
    pos, khz, pol, isi = key
    sat = orbital_label(pos) if pos is not None else tr("Satelliet onbekend")
    tune = ("%s MHz %s"%(frequency_label(khz),pol)).strip() if khz else tr("frequentie onbekend")
    if isi >= 0:
        tune += " · IS%d" % isi
    return sat + " · " + tune

def build(groups):
    """groups: (orbit, kHz, H/V/L/R, ISI) -> [(ensemble, [service records])]."""
    files = {}
    root = ["#NAME "+TITLE]
    count = 0
    ordered = sorted(groups, key=lambda x: ((x[0]+1800)%3600-1800 if x[0] is not None else 9999,
                                          x[1] or 0, x[2], x[3]))
    for key in ordered:
        pos, khz, pol, isi = key
        if pol not in ("H","V","L","R",""):
            pol=""
        name = PREFIX+"%s_%s_%s_%s.radio"%(pos if pos is not None else "unknown",khz or 0,pol or "x",isi if isi>=0 else "normal")
        label = group_title(key)
        rows = ["#NAME "+label]
        seen = set()
        i = 0
        for ensemble, services in sorted(groups[key], key=lambda x: clean(x[0]).casefold()):
            fresh=[]
            for record in services:
                ref = record.splitlines()[0] if record else ""
                if not ref.startswith("#SERVICE ") or ref in seen:
                    continue
                seen.add(ref); fresh.append(record)
            if not fresh:
                continue
            i += 1
            rows.append(marker(i, ensemble))
            rows.extend(fresh)
            count += len(fresh)
        if i:
            files[name] = "\n".join(rows)+"\n"
            root.extend([directory(name), "#DESCRIPTION "+label])
    if not count:
        raise RuntimeError(tr("Geen DAB-zenders voor ingestelde satellieten"))
    files[FILENAME] = "\n".join(root)+"\n"
    return files, count

def owned(etc):
    return {os.path.basename(p) for p in glob.glob(os.path.join(etc,PREFIX+"*.radio"))
            if re.fullmatch(r"subbouquet\.vhretrodab_dab_[A-Za-z0-9_]+\.radio",os.path.basename(p))}

def read_text(path):
    try:
        with open(path,encoding="utf-8",newline="") as stream:
            return stream.read()
    except FileNotFoundError:
        return ""

def same_write(path, text):
    content=text.encode("utf-8")
    if os.path.isfile(path):
        with open(path,"rb") as f:
            if f.read()==content:
                return
    atomic(path,content)

def write(etc, groups):
    files, count = build(groups)
    index_path = os.path.join(etc,INDEX)
    index = read_text(index_path) or "#NAME User - Bouquets (Radio)\n"
    if '"%s"'%FILENAME not in index:
        nl="\r\n" if "\r\n" in index else "\n"
        index=index.rstrip("\r\n")+nl+directory(FILENAME)+nl
    old=owned(etc)
    targets=set(files)|old|{INDEX}
    with tempfile.TemporaryDirectory(prefix="vh-dab-tree-") as backup:
        saved={}
        for i,name in enumerate(sorted(targets)):
            src=os.path.join(etc,name)
            if os.path.isfile(src):
                path=os.path.join(backup,str(i))
                shutil.copy2(src,path); saved[name]=path
        try:
            for name,content in files.items():
                same_write(os.path.join(etc,name),content)
            same_write(index_path,index)
            for name in old-set(files):
                os.remove(os.path.join(etc,name))
            for name in (INDEX,FILENAME):
                if name in saved:
                    shutil.copy2(saved[name],os.path.join(etc,name)+".BAK_vhretrodab_tree")
        except Exception:
            for name in targets:
                path=os.path.join(etc,name)
                if name in saved:
                    shutil.copy2(saved[name],path)
                elif os.path.isfile(path):
                    os.remove(path)
            raise
    return count

def remove(etc):
    path=os.path.join(etc,INDEX)
    index=read_text(path)
    if index:
        lines=index.splitlines(True)
        out=[]
        skip=False
        for line in lines:
            if line.startswith("#SERVICE") and '"%s"'%FILENAME in line:
                skip=True
                continue
            if skip and line.startswith("#DESCRIPTION"):
                skip=False
                continue
            skip=False
            out.append(line)
        same_write(path,"".join(out))
    for name in owned(etc)|{FILENAME}:
        try:
            os.remove(os.path.join(etc,name))
        except FileNotFoundError:
            pass

def is_tree(etc="/etc/enigma2"):
    try:
        text=read_text(os.path.join(etc,FILENAME))
        return text.startswith("#NAME "+TITLE+"\n") and PREFIX in text
    except OSError:
        return False
