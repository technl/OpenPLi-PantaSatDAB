"""Known DAB feeds on Astra 2E, 28.2E (2026-12-27).
KingOfSat DAB over DVB + OpenATV data/dab.xml.
Only tuning and feed identities, never invented radio service records.
"""
from .manual_tuning import definition
FREQUENCY = 11426500
FEEDS = (("BBC National", 1061), ("D1 National", 1062),
         ("SDL National", 1063), ("D1 Scotland", 1065))
PIDS = tuple(pid for name, pid in FEEDS)

def preset():
    return definition(282, FREQUENCY, 27500, "H", "S", "QPSK", "2/3")

def matches(tuning):
    try:
        return (str(tuning["sat"]).upper() == "28.2E"
                and str(tuning["pol"]).upper() == "H"
                and abs(int(tuning["khz"]) - FREQUENCY) <= 4000)
    except (KeyError, ValueError, TypeError):
        return False

def choices():
    return [("%s – PID %d" % (name, pid), pid) for name, pid in FEEDS]
