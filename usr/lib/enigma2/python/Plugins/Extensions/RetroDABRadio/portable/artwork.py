"""Portable artwork lookup: metadata and JPEG only, never audio."""
import json
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen

def track_from_event(event):
    if event.get("ev") == "dlplus":
        if not event.get("item_running"):
            return ("", "")
        tags = {t.get("type"): t.get("text", "").strip() for t in event.get("tags", [])}
        if tags.get("ITEM.ARTIST") and tags.get("ITEM.TITLE"):
            return tags["ITEM.ARTIST"], tags["ITEM.TITLE"]
    elif event.get("ev") == "dls":
        parts = re.split(r"\s+[-–—]\s+", event.get("text") or "", maxsplit=1)
        if len(parts) == 2 and all(1 < len(v.strip()) < 100 for v in parts):
            return tuple(v.strip() for v in parts)
    return None

def fetch(artist, title):
    def norm(s):
        return " ".join(s.casefold().split())
    headers = {"User-Agent": "RetroDABRadio/2.5.2"}
    try:
        url = "https://itunes.apple.com/search?" + urlencode(
            {"term": artist + " " + title, "entity": "song", "limit": 8})
        with urlopen(Request(url, headers=headers), timeout=7) as reply:
            data = json.loads(reply.read(160000))
        for item in data.get("results", []):
            if norm(artist) != norm(item.get("artistName", "")) or norm(title) != norm(item.get("trackName", "")):
                continue
            url = item.get("artworkUrl100", "").replace("100x100bb", "300x300bb")
            if not url.startswith("https://"):
                continue
            with urlopen(Request(url, headers=headers), timeout=7) as reply:
                raw = reply.read(400001)
            if raw[:3] == b"\xff\xd8\xff" and len(raw) <= 400000:
                return raw
    except Exception as error:
        print("[RetroDAB] album:", error)
    return None
