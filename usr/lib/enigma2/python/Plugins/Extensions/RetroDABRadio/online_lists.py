"""Fetch OpenATV satellite DAB feed definitions; never execute downloaded data."""
from .i18n import tr
import datetime
import hashlib
import os
import tempfile
import threading
import xml.etree.ElementTree as ET
from urllib.request import Request, urlopen

URL = "https://raw.githubusercontent.com/openatv/enigma2/master/data/dab.xml"
DIRECTORY = "/etc/enigma2/vhretrodab-online"
CACHE = os.path.join(DIRECTORY, "dab.xml")
NATIVE = "/etc/enigma2/dab.xml"
PACKAGED = "/usr/share/enigma2/dab.xml"
MARKER = os.path.join(DIRECTORY, "native-sha256")
LIMIT = 1024 * 1024
LOCK = threading.Lock()
DECODERS = {"fedi2eti", "tsniv2ni", "ts2na12", "ts2na"}
FEC = {"Auto": 0, "1/2": 1, "2/3": 2, "3/4": 3, "5/6": 4,
       "7/8": 5, "8/9": 6, "3/5": 7, "4/5": 8, "9/10": 9}
POL = {"H": 0, "V": 1, "L": 2, "R": 3}
PLS = {"root": 0, "gold": 1, "combo": 2}


def read(path):
    with open(path, "rb") as f:
        return f.read(LIMIT + 1)


def parse(data):
    if not data or len(data) > LIMIT or b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise ValueError("Invalid size or XML declaration")
    root = ET.fromstring(data)
    if root.tag != "dabFeeds" or root.get("version") != "2":
        raise ValueError("Unknown DAB XML format")
    date = datetime.date.fromisoformat(root.attrib["updated"])
    rows = []
    for sat in root.findall("satellite"):
        orbit = int(sat.attrib["orbitalPosition"])
        if not -1800 <= orbit <= 3600:
            raise ValueError("Invalid satellite position")
        orbit %= 3600
        name = "%.1f%s" % ((orbit if orbit <= 1800 else 3600 - orbit) / 10.0,
                            "E" if orbit <= 1800 else "W")
        for t in sat.findall("transponder"):
            if t.get("enabled", "true").lower() in ("0", "false", "no", "off"):
                continue
            if not any(f.get("decoder") in DECODERS and
                       f.get("enabled", "true").lower() not in ("0", "false", "no", "off")
                       for f in t.findall("feed")):
                continue
            freq, sr = int(t.attrib["frequency"]), int(t.attrib["symbolRate"])
            pol = t.attrib["polarization"]
            system, mod = t.attrib["system"], t.attrib["modulation"]
            isi = int(t.get("inputStreamId", "-1"))
            code = int(t.get("plsCode", "0"))
            mode = PLS.get(t.get("plsMode", "Gold").lower())
            if not (3000000 <= freq <= 13500000 and 100000 <= sr <= 70000000
                    and pol in POL and -1 <= isi <= 255 and 0 <= code <= 262143):
                raise ValueError("Invalid satellite parameters")
            if system not in ("DVB-S", "DVB-S2") or mod not in ("QPSK", "8PSK") or mode is None:
                continue  # no unsupported tuner format is passed to the portable engine
            mhz = int(round(freq / 1000.0))
            suffix = "-IS%d" % isi if isi >= 0 else ""
            rows.append(dict(sat=name, orb=orbit, khz=freq, pol=POL[pol], pol_txt=pol,
                             sr=sr, s2=system == "DVB-S2", isi=isi, pls=(code, mode),
                             mod=1 if mod == "QPSK" else 2, fec=FEC.get(t.get("fec"), 0),
                             chiave="%s_%d%s%s" % (name, mhz, pol, suffix),
                             nome="%s %d%s DAB%s" % (name, mhz, pol, " IS%d" % isi if isi >= 0 else "")))
    if not rows:
        raise ValueError("No compatible DAB transponders")
    return date, rows


def atomic(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".vh-dab-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def digest(data):
    return hashlib.sha256(data).hexdigest().encode("ascii")


def native_update(data, date):
    # A manually supplied override always wins. Only update files created by us.
    if os.path.lexists(NATIVE):
        if os.path.islink(NATIVE):
            return tr("eigen dab.xml behouden")
        try:
            if read(MARKER) != digest(read(NATIVE)):
                return tr("eigen dab.xml behouden")
        except OSError:
            return tr("eigen dab.xml behouden")
    try:
        packaged_date, _ = parse(read(PACKAGED))
    except (OSError, ValueError, KeyError, ET.ParseError):
        return tr("native versie niet gecontroleerd; geen wijziging")
    if date <= packaged_date:
        # A newer/equal image package should not be hidden by our former override.
        if os.path.exists(NATIVE):
            os.unlink(NATIVE)
            if os.path.exists(MARKER):
                os.unlink(MARKER)
        return tr("ingebouwde DAB-lijst actueel")
    if not os.path.exists(NATIVE) or read(NATIVE) != data:
        atomic(NATIVE, data)
        atomic(MARKER, digest(data))
    return tr("native DAB-lijst bijgewerkt")


def fetch(native=False):
    with LOCK:
        try:
            req = Request(URL, headers={"User-Agent": "vanHUNEN-RetroDABRadio/1.9"})
            with urlopen(req, timeout=8) as response:
                data = response.read(LIMIT + 1)
            date, rows = parse(data)
            old = b""
            try:
                old = read(CACHE)
                olddate, _ = parse(old)
                if olddate > date:
                    raise ValueError("Downloaded list older than saved list")
            except (OSError, ET.ParseError, KeyError):
                old = b""
            except ValueError:
                # A corrupt cache can be replaced; an actually newer cache cannot.
                try:
                    olddate, _ = parse(old)
                except (ValueError, KeyError, ET.ParseError):
                    old = b""
                else:
                    if olddate > date:
                        raise
            changed = old != data
            if changed:
                atomic(CACHE, data)
            status = native_update(data, date) if native else (tr("%d online transponders (%s)") % (len(rows), date))
            return True, changed, status
        except Exception as exc:
            print("[RetroDABRadio] Online update: %s" % exc)
            return False, False, tr("Offline: bestaande lijst behouden")


def merge(rows, path=None):
    """Online tuning data win for matching entries; keep local/MPE-only entries."""
    try:
        _, online = parse(read(path or CACHE))
    except (OSError, ValueError, KeyError, ET.ParseError):
        return rows
    result = list(rows)
    for new in online:
        matches = [(abs(old["khz"] - new["khz"]), i) for i, old in enumerate(result)
                   if old["orb"] == new["orb"] and old["pol"] == new["pol"]
                   and old["isi"] == new["isi"] and abs(old["khz"] - new["khz"]) <= 4000]
        if matches:
            _, i = min(matches)
            result[i] = new
        else:
            result.append(new)
    return sorted(result, key=lambda x: ((x["orb"] + 1800) % 3600 - 1800, x["khz"], x["isi"]))


def start(screen, callback, native=False):
    """Worker does network/files only; callback runs from Enigma2 main-loop timer."""
    from enigma import eTimer
    import queue
    result = queue.Queue()
    timer = eTimer()
    def poll():
        try:
            value = result.get_nowait()
        except queue.Empty:
            timer.start(400, True)
            return
        callback(*value)
    def stop():
        timer.stop()
    timer.callback.append(poll)
    screen.onClose.append(stop)
    threading.Thread(target=lambda: result.put(fetch(native)), daemon=True).start()
    timer.start(400, True)
