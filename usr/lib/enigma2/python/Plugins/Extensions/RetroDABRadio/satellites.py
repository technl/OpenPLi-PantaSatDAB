# -*- coding: utf-8 -*-
from .i18n import tr
import re
from urllib.parse import unquote
NAMES = {192: 'Astra 1', 235: 'Astra 3', 282: 'Astra 2', 130: 'Hotbird', 70: 'Eutelsat 7', 90: 'Eutelsat 9', 100: 'Eutelsat 10', 3550: 'Eutelsat 5 West', 3592: 'Thor', 3300: 'Hispasat', 390: 'Hellas Sat', 620: 'Intelsat 62'}
def orbital_label(pos):
    try: pos = int(pos)
    except (ValueError,TypeError): return tr('Satelliet onbekend')
    pos %= 3600
    if not pos: return tr('Satelliet onbekend')
    deg = pos if pos <= 1800 else 3600-pos
    direction = tr('Oost') if pos <= 1800 else tr('West')
    label = ('%.1f' % (deg/10.0)).replace('.', ',') + '° ' + direction
    return (NAMES[pos] + ' · ' if pos in NAMES else '') + label
def sat_label(sat):
    m=re.fullmatch(r'([0-9]+(?:[.,][0-9]+)?)([EW])',str(sat or '').strip(),re.I)
    if not m: return tr('Satelliet onbekend')
    pos=int(round(float(m[1].replace(',','.'))*10))
    return orbital_label(-pos if m[2].upper()=='W' else pos)
def ref_satellite(ref):
    try:
        raw = ref.toString() if hasattr(ref, 'toString') else str(ref)
        parts=raw.split(':',10)
        if len(parts)<7: return tr('Satelliet onbekend')
        typ=int(parts[0])
        trail=unquote(parts[10]).lower() if len(parts)>10 else ''
        if 'dab://rtlsdr' in trail: return tr('DAB+ via antenne')
        if typ not in (1,4115) and not trail.startswith('dab://'): return tr('IP-radio / bron onbekend')
        ns=int(parts[6],16); op=(ns>>16)&0xffff
        if not (0 < op < 3600): return tr('Satelliet onbekend')
        return orbital_label(op)
    except (ValueError,TypeError,IndexError,AttributeError): return tr('Satelliet onbekend')
def configured_positions():
    try:
        from Components.NimManager import nimmanager
        sats=nimmanager.getConfiguredSats()
        return {int(s[0] if isinstance(s,(list,tuple)) else s)%3600 for s in sats}
    except Exception: return set()
def sat_position(sat):
    try:
        v=int(round(float(sat[:-1])*10)); return (-v if sat[-1].upper()=='W' else v)%3600
    except Exception: return None
