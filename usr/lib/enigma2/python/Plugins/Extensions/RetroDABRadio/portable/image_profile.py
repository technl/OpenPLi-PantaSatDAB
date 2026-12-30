"""Detect the image from local identity files, never a build-specific marker."""
import os
import glob
import re
from functools import lru_cache

def _read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as stream:
            return stream.read(65536)
    except OSError:
        return ""

def _match(value):
    names = set(re.findall(r"open[ -]?(?:pli|atv)", value.lower()))
    images = {re.sub(r"[ -]", "", name) for name in names}
    return next(iter(images)) if len(images) == 1 else "unknown"

@lru_cache(maxsize=4)
def detect_image(root="/"):
    def at(path):
        return os.path.join(root, path.lstrip("/"))
    # Prefer the distro's own identity over feed configuration.
    for path in ("/etc/os-release", "/usr/lib/os-release", "/etc/image-version",
                 "/usr/lib/enigma2/python/enigma.info", "/etc/issue"):
        value = _read(at(path))
        if path.endswith("os-release"):
            value = "\n".join(line for line in value.splitlines()
                              if line.partition("=")[0] in ("ID", "NAME", "PRETTY_NAME"))
        found = _match(value)
        if found != "unknown":
            return found
    # OpenPLi 10 may not have /etc/image-version; its opkg feed identifies it.
    feeds = []
    for path in glob.glob(at("/etc/opkg/*.conf")) + [at("/etc/opkg.conf")]:
        feeds.extend(line for line in _read(path).splitlines()
                     if line.lstrip().startswith(("src ", "src/gz ")))
    return _match("\n".join(feeds))

def use_timed_pcm():
    # Keep the native OpenATV decoder and existing behavior on other images.
    return detect_image() == "openpli"
