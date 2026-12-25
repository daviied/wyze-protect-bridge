"""Settings file. Holds secrets, so it is written with mode 0600."""
import copy, hashlib, hmac, json, os, re, secrets, tempfile

from .look import NEUTRAL, clean as clean_image
from .models import PATHS
from .unifi_models import MODELS
from .osd import MIC, NEUTRAL as OSD, clean as clean_osd, clean_mic, clean_privacy

DATA = os.environ.get("DATA_DIR", "/data")
MODES = ("motion", "schedule", "daynight", "always")
HEIGHTS = {360: 640, 720: 1280, 1080: 1920, 1296: 2304}


def second(c):
    """Width, height and kbit/s of the second stream. Protect uses it for its medium and low quality."""
    if c["height"] < 1080 or c["small"] < 720:
        return 640, 360, min(500, c["bitrate"])
    return 1280, 720, min(3000, max(500, c["bitrate"] // 2), c["bitrate"])


SOURCES = ("360p", "SD", "HD", "2k")

DEFAULTS = {
    "admin": None,
    "secret": "",
    "wyze": {"email": "", "password": "", "api_id": "", "api_key": "", "totp": ""},
    "blink": {"email": "", "login": {}},
    "timezone": os.environ.get("TZ") or "UTC",
    "topology": True,                                 # LLDP, for the topology view of UniFi Network
    "gpu": True,                                      # use the Intel graphics chip, if it works
    "nvr": "",                                        # address of the Protect console, for UniFi AI
    "faces": False,                                   # face identification
    "latitude": None,
    "longitude": None,
    "onvif": {"user": "protect", "password": ""},
    "camera_net": "", "found": {},                     # network to search for Wyze cameras, and the address of each MAC
    "leases": {},                                     # last address from the router for each MAC
    "cameras": [],
}
COLOR = {"on": False, "seconds": 15}                    # color night vision: light with motion in the dark
TRACK = {"on": False, "zoom": True}                   # follow a person
CAMERA = {
    "id": "", "name": "", "kind": "wyze", "mac": "", "model": "", "enabled": True, "faces": True, "sound": False, "talk": False, "lamp": True, "lamp_own": False, "lamp_ip": "", "hide_logo": False, "image": NEUTRAL, "image_protect": {},     # image_protect: the last values from Protect
    "osd": OSD, "osd_protect": {}, "mic": MIC, "mic_protect": {}, "privacy": [],
    "protocol": "onvif", "unifi_model": "auto", "zoom": "auto", "zoom_back": 120, "track": TRACK, "track_protect": {}, "track_sent": False, "follow_by": "wyze", "color": COLOR, "color_protect": {}, "pan_time": 3, "ptz_speed": 5, "ai_far": True, "encoder": "fast", "presets": [], "places": {}, "home": None, "home_protect": None, "home_after": 0, "motor": {"base": None, "turned": [0, 0]}, "senses": {}, "ai_confidence": 50, "ai_types": ["person", "vehicle", "animal"], "ai_rate": 3, "ai_model": "tiny", "ai_source": "always",
    "path": "auto", "lan": {}, "auto_motion": 5,      # lan: key and address for local video. Secret
    "ip": "", "vmac": "", "mode": "motion",
    "day_source": "fixed", "day_start": "07:00", "day_end": "19:00", "windows": [],
    "hold": 45, "max_clip": 300, "wake_on_view": True, "view_time": 120,
    "sensitivity": 50, "source": "HD", "height": 1080, "small": 720, "delay": "auto", "fps": 15, "bitrate": 3000,
}


def hash_password(pw, salt=None):
    salt = salt or secrets.token_hex(16)
    h = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()
    return {"salt": salt, "hash": h}


def check_password(pw, rec):
    return bool(rec) and hmac.compare_digest(hash_password(pw, rec["salt"])["hash"], rec["hash"])


def virtual_mac(cam_id):
    """Stable, locally administered MAC. Protect identifies a camera by it."""
    d = hashlib.sha256(cam_id.encode()).digest()
    return ":".join(f"{b:02x}" for b in (0x02, *d[:5]))


def _hhmm(v):
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(v)):
        raise ValueError(f"Time must be HH:MM: {v}")
    return v


def _int(v, lo, hi, name):
    v = int(v)
    if not lo <= v <= hi:
        raise ValueError(f"{name} must be from {lo} to {hi}")
    return v


def clean_track(new, old=None):
    return {k: bool(new[k]) if k in new else v for k, v in {**TRACK, **(old or {})}.items()}


def clean_color(new, old=None):
    c = {**COLOR, **(old or {})}
    if "on" in new:
        c["on"] = bool(new["on"])
    if "seconds" in new:
        c["seconds"] = max(5, min(900, int(new["seconds"])))  # the limits of Protect
    return c


def clean_camera(old, new):
    """Return `old` updated with the user-editable, validated fields of `new`."""
    import ipaddress
    c = {**CAMERA, **old}
    for k in ("enabled", "wake_on_view", "hide_logo", "sound", "faces", "talk", "lamp", "lamp_own", "ai_far"):
        if k in new:
            c[k] = bool(new[k])
    if "name" in new:
        name = str(new["name"]).strip()[:40] or c["name"]
        if name != c["name"]:
            c["name"], c["osd"] = name, {**c["osd"], "tag": ""}
    for k in ("ip", "lamp_ip"):                               # empty = from the router (DHCP)
        if k in new:
            c[k] = str(ipaddress.IPv4Address(new[k].strip())) if new[k].strip() else ""
    for k, allowed in (("mode", MODES), ("source", SOURCES), ("day_source", ("fixed", "sun")),
                       ("path", ("auto", *PATHS)), ("protocol", ("onvif", "unifi")), ("unifi_model", ("auto", *MODELS)), ("zoom", ("auto", "on", "off")), ("ai_model", ("tiny", "nano")), ("encoder", ("fast", "good")), ("delay", ("low", "auto", "smooth")), ("follow_by", ("wyze", "app")), ("ai_source", ("always", "motion", "wyze"))):
        if k in new:
            if new[k] not in allowed:
                raise ValueError(f"Bad {k}")
            c[k] = new[k]
    if "height" in new:
        c["height"] = int(new["height"])
        if c["height"] not in HEIGHTS:
            raise ValueError("Bad resolution")
    if "small" in new:
        c["small"] = int(new["small"])
        if c["small"] not in (360, 720):
            raise ValueError("Bad second stream")
    for k in ("day_start", "day_end"):
        if k in new:
            c[k] = _hhmm(new[k])
    for k, lo, hi in (("hold", 10, 600), ("max_clip", 30, 3600), ("view_time", 30, 3600),
                      ("sensitivity", 0, 100), ("fps", 5, 30), ("bitrate", 200, 12000),
                      ("auto_motion", 0, 1440), ("ai_confidence", 20, 95), ("ai_rate", 1, 5), ("zoom_back", 0, 3600), ("pan_time", 1, 30), ("ptz_speed", 1, 9), ("home_after", 0, 1440)):
        if k in new:
            c[k] = _int(new[k], lo, hi, k)
    if "image" in new:
        c["image"] = clean_image(new["image"], c["image"])
    if "osd" in new:
        c["osd"] = clean_osd(new["osd"], c["osd"])
    if "mic" in new:
        c["mic"] = clean_mic(new["mic"], c["mic"])
    if "track" in new:
        c["track"] = clean_track(new["track"], c["track"])
    if "color" in new:
        c["color"] = clean_color(new["color"], c["color"])
    if "privacy" in new:
        c["privacy"] = clean_privacy(new["privacy"])
    if "ai_types" in new:
        c["ai_types"] = [t for t in CAMERA["ai_types"] if t in new["ai_types"]]
    if "windows" in new:
        c["windows"] = [{"days": sorted({_int(d, 0, 6, "day") for d in w["days"]}),
                         "start": _hhmm(w["start"]), "end": _hhmm(w["end"])}
                        for w in new["windows"][:30]]
    return c


class Config:
    def __init__(self, path=None):
        self.path = path or os.path.join(DATA, "config.json")
        self.d = copy.deepcopy(DEFAULTS)
        if os.path.exists(self.path):
            with open(self.path) as f:
                self.d.update(json.load(f))
        self.d["secret"] = self.d["secret"] or secrets.token_hex(32)
        self.d["onvif"]["password"] = self.d["onvif"]["password"] or secrets.token_hex(8)
        self.d["cameras"] = [{**CAMERA, **c} for c in self.d["cameras"]]
        self.save()

    def save(self):
        folder = os.path.dirname(self.path)
        os.makedirs(folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=folder)   # mkstemp uses mode 0600
        with os.fdopen(fd, "w") as f:
            json.dump(self.d, f, indent=1)
        os.replace(tmp, self.path)

    def __getitem__(self, k):
        return self.d[k]

    def __setitem__(self, k, v):
        self.d[k] = v

    def camera(self, cid):
        return next((c for c in self.d["cameras"] if c["id"] == cid), None)
