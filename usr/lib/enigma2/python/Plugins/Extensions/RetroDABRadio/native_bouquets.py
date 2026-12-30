"""Group existing OpenATV satellite DAB service references without changing them."""
from .i18n import tr
import os
import re
import xml.etree.ElementTree as ET
from urllib.parse import unquote
from . import bouquet_tree, online_lists

def feed_index(paths=None):
    if paths is None:
        paths=[online_lists.NATIVE if os.path.isfile(online_lists.NATIVE) else online_lists.PACKAGED]
    index={}
    for path in paths:
        try:
            raw=online_lists.read(path)
            if len(raw)>online_lists.LIMIT or b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
                continue
            root=ET.fromstring(raw)
            if root.tag!="dabFeeds":
                continue
        except (OSError,ValueError,ET.ParseError):
            continue
        for sat in root.findall("satellite"):
            for tp in sat.findall("transponder"):
                for feed in tp.findall("feed"):
                    def attr(k,default=None):
                        return next((node.get(k) for node in (feed,tp,sat) if node.get(k) is not None),default)
                    try:
                        pos=int(attr("orbitalPosition"))%3600
                        khz=int(attr("frequency"))
                        pol=attr("polarization")
                        isi=int(attr("inputStreamId","-1"))
                        if not (3000000<=khz<=13500000 and pol in ("H","V","L","R") and -1<=isi<=255):
                            continue
                        parent=tuple(int(attr(k),16) for k in ("parentSid","tsid","onid","namespace","pid"))
                        name=attr("id","feed")
                        filename=attr("bouquetFile","userbouquet.dab_%s.radio"%re.sub(r"[^a-z0-9_]+","_",name.lower()).strip("_"))
                        index.setdefault(parent,[]).append((filename.lower(),(pos,khz,pol,isi)))
                    except (ValueError,TypeError):
                        continue
    return index

def key_for(reference, filename="", idx=None):
    ref=reference.toString() if hasattr(reference,"toString") else str(reference)
    try:
        fields=ref.split(":",10)
        trail=unquote(fields[10]).lower()
        if not trail.startswith("dab://") or trail.startswith("dab://rtlsdr"):
            return None
        parent=tuple(int(fields[i],16) for i in (3,4,5,6,7))
        candidates=(idx if idx is not None else feed_index()).get(parent,[])
        keys=set(k for f,k in candidates if f==filename.lower()) or set(k for f,k in candidates)
        pos=(parent[3]>>16)&0xffff
        return next(iter(keys)) if len(keys)==1 else (pos if 0<pos<3600 else None,0,"",-1)
    except (ValueError,IndexError):
        return None

def frequency_text(key):
    if not key or not key[1]:
        return tr("Frequentie onbekend")
    pos,khz,pol,isi=key
    text=bouquet_tree.frequency_label(khz).replace(".",",")+" MHz "+pol
    return text+(" · IS%d"%isi if isi>=0 else "")

def groups_from(bouquets, paths=None):
    idx=feed_index(paths)
    groups={}
    for filename,name,stations in bouquets:
        if filename==bouquet_tree.FILENAME:
            continue
        entries={}
        for label,reference,_ in stations:
            ref=reference.toString() if hasattr(reference,"toString") else str(reference)
            key=key_for(reference,filename,idx)
            if key is not None:
                entries.setdefault(key,[]).append("#SERVICE "+ref+"\n#DESCRIPTION "+bouquet_tree.clean(label))
        for key,records in entries.items():
            groups.setdefault(key,[]).append((name,records))
    return groups
