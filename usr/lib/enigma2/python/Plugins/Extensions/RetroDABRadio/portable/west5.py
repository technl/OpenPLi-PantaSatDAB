"""Known 5 West DAB feed presets, confirmed parameters Dec 2026.

Sources: KingOfSat DAB over DVB 5W; the existing per-stream scan lists.
No fabricated services: the existing scan engine reads actual ensemble data.
"""
from .manual_tuning import definition
from ..i18n import tr

_ROWS = (
    ("Frankrijk – Métropolitain 1 + 2", 11460800, "H", 5780, "QPSK", "3/4", -1, 0, 301),
    ("Italië – RAI DAB+", 12564000, "V", 35294, "8PSK", "2/3", 11, 131070, 1000),
    ("Italië – RAI DAB+ Test", 12564000, "V", 35294, "8PSK", "2/3", 12, 131070, 1001),
    ("Italië – MEDIADAB", 12564000, "V", 35294, "8PSK", "2/3", 21, 131070, 1002),
)

def presets():
    result = []
    for name, khz, pol, sr, mod, fec, isi, pls, pid in _ROWS:
        row = definition(3550, khz, sr, pol, "S2", mod, fec, isi, "gold", pls)
        row["pid"] = pid
        label = "%s · %g %s · PID %d" % (tr(name), khz / 1000.0, pol, pid)
        if isi >= 0:
            label += " · IS%d" % isi
        result.append((label, row))
    return result

def known_pid(tuning):
    """Offer the correct direct PID only for this exact orbit/polarization/MIS."""
    if not isinstance(tuning, dict) or tuning.get("sat") != "5.0W":
        return None
    try:
        pol = str(tuning["pol"]).upper()
        khz = int(tuning["khz"])
    except (KeyError, TypeError, ValueError):
        return None
    for _, row in presets():
        target = row["pol_txt"] + ("-IS%d" % row["isi"] if row["isi"] >= 0 else "")
        if pol == target and abs(khz - row["khz"]) <= 4000:
            return row["pid"]
    return None
