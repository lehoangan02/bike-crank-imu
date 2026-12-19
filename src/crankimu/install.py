"""Put the crank firmware on the board (no Qt here, so scripts can use it too).

The board shows up as a USB drive:
* CIRCUITPY  when CircuitPython is running: code.py, safemode.py and lib/ go here.
* NICENANO (or another drive with INFO_UF2.TXT)  in bootloader mode, after a double
  tap of RST to GND: drop a CircuitPython .uf2 file on it to install CircuitPython.
"""
import glob
import hashlib
import io
import json
import logging
import os
import re
import shutil
import sys
import time
import urllib.request
import zipfile

log = logging.getLogger("crank.install")
FIRMWARE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "firmware")
FIRMWARE_FILES = ("code.py", "safemode.py")
LIBRARIES = ("adafruit_ble",)  # what code.py imports beyond CircuitPython itself
# Only the parts of adafruit_ble the firmware uses (the board's drive is small).
NEEDED = {"adafruit_ble": ("__init__", "advertising/__init__", "advertising/standard", "attributes/__init__",
                           "characteristics/__init__", "characteristics/stream", "services/__init__",
                           "services/nordic", "uuid/__init__")}
CIRCUITPYTHON_URL = "https://circuitpython.org/board/supermini_nrf52840/"
BUNDLE_API = "https://api.github.com/repos/adafruit/Adafruit_CircuitPython_Bundle/releases/latest"
BACKUP_DIR = os.path.expanduser("~/Library/Application Support/Crank Tester/backups")


def _volumes():
    if sys.platform == "darwin":
        return glob.glob("/Volumes/*")
    if sys.platform.startswith("win"):
        return [f"{d}:\\" for d in "DEFGHIJKLMNOPQRSTUVWXYZ" if os.path.exists(f"{d}:\\")]
    user = os.environ.get("USER", "")
    return glob.glob(f"/media/{user}/*") + glob.glob(f"/run/media/{user}/*") + glob.glob("/media/*")


def find_circuitpy():
    """The board's CIRCUITPY drive, or None."""
    for v in _volumes():
        if os.path.isfile(os.path.join(v, "boot_out.txt")):
            return v
    return None


def find_bootloader():
    """The board's bootloader drive (NICENANO etc.), or None."""
    for v in _volumes():
        if os.path.isfile(os.path.join(v, "INFO_UF2.TXT")):
            return v
    return None


def board_info(drive):
    """{"version": "11.0.0", "major": 11, "board": "supermini_nrf52840", "text": first line}."""
    try:
        with open(os.path.join(drive, "boot_out.txt"), errors="replace") as f:
            text = f.read()
    except OSError:
        return {}
    m = re.search(r"CircuitPython (\d+)\.(\d+)\.(\d+)\S*", text)
    b = re.search(r"Board ID:\s*(\S+)", text)
    return {"version": m.group(0).split()[-1] if m else "?", "major": int(m.group(1)) if m else 0,
            "board": b.group(1) if b else "?", "text": text.splitlines()[0] if text else ""}


def _digest(path):
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


def firmware_state(drive):
    """"missing", "current" or "different": how code.py on the board compares to ours."""
    on_board = _digest(os.path.join(drive, "code.py"))
    if on_board is None:
        return "missing"
    return "current" if all(_digest(os.path.join(drive, f)) == _digest(os.path.join(FIRMWARE_DIR, f))
                            for f in FIRMWARE_FILES) else "different"


def missing_libraries(drive):
    return [lib for lib in LIBRARIES if not (os.path.isdir(os.path.join(drive, "lib", lib))
                                             or os.path.isfile(os.path.join(drive, "lib", lib + ".mpy")))]


def _download_libraries(drive, libs, major, say):
    """Copy libs from the Adafruit bundle that matches this CircuitPython (.mpy), or the .py bundle."""
    say("Looking up the newest Adafruit library bundle…")
    req = urllib.request.Request(BUNDLE_API, headers={"Accept": "application/vnd.github+json",
                                                      "User-Agent": "crankimu"})
    with urllib.request.urlopen(req, timeout=30) as r:
        assets = json.load(r)["assets"]
    pick = next((a for a in assets if f"-{major}.x-mpy-" in a["name"]), None) or \
        next(a for a in assets if "-py-" in a["name"] and a["name"].endswith(".zip"))
    say(f"Downloading {pick['name']} ({pick['size'] / 1e6:.1f} MB)…")
    with urllib.request.urlopen(pick["browser_download_url"], timeout=120) as r:
        data = r.read()
    z = zipfile.ZipFile(io.BytesIO(data))
    os.makedirs(os.path.join(drive, "lib"), exist_ok=True)
    for lib in libs:
        keep = NEEDED.get(lib)
        members = [n for n in z.namelist() if re.search(rf"/lib/{lib}(/|\.mpy$|\.py$)", n) and not n.endswith("/")
                   and (keep is None or re.sub(r"\.m?py$", "", n.split(f"/lib/{lib}/", 1)[-1]) in keep)]
        if not members:
            raise RuntimeError(f"{lib} isn't in {pick['name']}")
        for n in members:
            rel = n.split("/lib/", 1)[1]
            dest = os.path.join(drive, "lib", rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with z.open(n) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)
        say(f"Copied {lib} ({len(members)} files)")


def install_firmware(drive, say=print):
    """Copy code.py and safemode.py (backing up the board's old code.py on this computer)
    and any missing libraries. say(text) reports progress. Returns the backup path or None."""
    backup = None
    old = os.path.join(drive, "code.py")
    if firmware_state(drive) == "different":
        os.makedirs(BACKUP_DIR, exist_ok=True)
        backup = os.path.join(BACKUP_DIR, time.strftime("code-%Y-%m-%d-%H%M%S.py"))
        shutil.copy2(old, backup)
        say(f"Saved the board's old code.py to {backup}")
    libs = missing_libraries(drive)
    if libs:
        _download_libraries(drive, libs, board_info(drive).get("major", 0), say)
    else:
        say("Libraries already on the board")
    for f in ("safemode.py", "code.py"):  # code.py last: writing it restarts the board
        shutil.copyfile(os.path.join(FIRMWARE_DIR, f), os.path.join(drive, f))
        say(f"Copied {f}")
    if hasattr(os, "sync"):
        os.sync()
    say("Done. The board restarts with the new code.")
    log.info("firmware installed on %s", drive)
    return backup


def copy_uf2(uf2, drive, say=print):
    """Install CircuitPython: copy a .uf2 onto the bootloader drive. The board restarts by itself."""
    say(f"Copying {os.path.basename(uf2)}…")
    try:
        shutil.copyfile(uf2, os.path.join(drive, os.path.basename(uf2)))
    except OSError as e:
        if e.errno not in (5, 2):  # the board often disappears before the copy "finishes"
            raise
    say("Copied. The board restarts and comes back as CIRCUITPY.")
