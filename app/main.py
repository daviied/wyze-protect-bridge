"""Web app, camera manager and MediaMTX control."""
import asyncio, hashlib, hmac, json, logging, os, secrets, shutil, time
from zoneinfo import ZoneInfo

import aiohttp
from aiohttp import web

from . import lan, models
from .blink import Blink, BlinkError
from . import find as finding
from .find import Finder
from .camera import TOLD, Camera
from .detect import Worker
from .faces import Faces
from . import ai, gpu
from .zoom import MOST
from .config import Config, check_password, clean_camera, clean_color, clean_track, COLOR, TRACK, hash_password, virtual_mac
from .look import NEUTRAL, clean as clean_image
from .osd import MIC, NEUTRAL as OSD, clean as clean_osd, clean_mic
from .net import Net, NoAddress
from .onvif import Device, Discovery, direction
from .update import Updates
from .unifi_models import MODELS, closest
from .unifi_ai import Firmware, UnifiCam, waiting
from .video import jpeg
from .wyze import Wyze, WyzeError
from .wyze import hash_password as wyze_hash

log = logging.getLogger("bridge")
PORT = int(os.environ.get("PORT", 8080))
RTSP = int(os.environ.get("RTSP_PORT", 8554))
API = int(os.environ.get("MEDIAMTX_API_PORT", 9997))
ONVIF = int(os.environ.get("ONVIF_PORT", 8081))
SHARED = os.environ.get("NET_MODE") == "shared"          # no camera IPs: ONVIF on ports 8081, 8082, ...
HOST_IP = os.environ.get("HOST_IP", "127.0.0.1")
GATEWAY = os.environ.get("LAN_GATEWAY", "")
PUBLIC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "public")
COOKIE, MAX_AGE = "session", 30 * 86400


EXTRAS = [10, 900]            # seconds: first request for battery and positions, then the time between requests


class Manager:
    def __init__(self, cfg):
        self.cfg, self.cams, self.devs, self.net_error = cfg, {}, {}, {}
        gpu.enabled = cfg["gpu"]
        self.wyze = Wyze(cfg["wyze"])
        self.blink = Blink(cfg["blink"], cfg.save)
        self.finder = Finder(cfg)
        self.blink_new = None                  # a login that waits for its code
        data = os.path.dirname(os.path.abspath(cfg.path))
        self.updates = Updates()
        self.net, self.no_address = Net(cfg, GATEWAY), set()
        self.firmware = Firmware(os.path.join(data, "unifi", "firmware.json"))
        self.faces = Faces(os.path.join(data, "faces", "people.json"), lambda: list(self.cams.values()), cfg["faces"])
        self.lock = asyncio.Lock()
        self.pub = secrets.token_hex(16)
        self.mtx = self.ai = None
        self.key = secrets.token_urlsafe(24)   # for calls from the child processes
        self.seen, self.poll_ok, self.poll_error = {}, 0, ""

    # ---- MediaMTX
    async def run_mediamtx(self):
        o = self.cfg["onvif"]
        conf = {
            "logLevel": "warn", "api": True, "apiAddress": f"127.0.0.1:{API}", "rtspAddress": f":{RTSP}",
            "rtspTransports": ["tcp"], "rtspAuthMethods": ["basic", "digest"],
            "rtmp": False, "hls": False, "webrtc": False, "srt": False,
            "authInternalUsers": [
                {"user": "bridge", "pass": self.pub, "ips": ["127.0.0.1", "::1"],
                 "permissions": [{"action": "publish"}, {"action": "read"}, {"action": "api"}]},
                {"user": o["user"], "pass": o["password"], "ips": [], "permissions": [{"action": "read"}]}],
            "paths": {"all_others": {}},
        }
        path = f"/tmp/mediamtx-{RTSP}.yml"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(conf, f)                              # JSON is valid YAML
        while True:
            self.mtx = await asyncio.create_subprocess_exec(os.environ.get("MEDIAMTX", "mediamtx"), path)
            log.warning("MediaMTX stopped with code %s, restart", await self.mtx.wait())
            await asyncio.sleep(2)

    async def watch_viewers(self):
        auth = aiohttp.BasicAuth("bridge", self.pub)
        async with aiohttp.ClientSession(auth=auth, timeout=aiohttp.ClientTimeout(total=5)) as s:
            while True:
                await asyncio.sleep(2)
                try:
                    async with s.get(f"http://127.0.0.1:{API}/v3/paths/list?itemsPerPage=1000") as r:
                        items = (await r.json())["items"]
                except (aiohttp.ClientError, asyncio.TimeoutError, KeyError, ValueError):
                    continue
                count = {}
                for i in items:
                    cid = i["name"].split("/")[0]
                    count[cid] = count.get(cid, 0) + len(i.get("readers") or [])
                for cid, cam in self.cams.items():
                    cam.viewer_count(count.get(cid, 0))

    # ---- cameras
    async def apply(self, c):
        """Start, update or stop one camera to agree with its settings."""
        async with self.lock:
            cid, cam = c["id"], self.cams.get(c["id"])
            if not c["enabled"]:
                return await self._remove(cid)
            if not cam:
                cam = self.cams[cid] = Camera(self.cfg, c, self.wyze, f"rtsp://bridge:{self.pub}@127.0.0.1:{RTSP}",
                                             f"http://127.0.0.1:{PORT}/internal/signal", self.blink, self.finder)
            else:
                await cam.update(c)
            dev = self.devs.get(cid)
            if dev and dev[0].key == self.net_key(cam):
                return
            await self._net_down(cid)
            await self._net_up(cam)

    def net_key(self, cam):
        c = cam.c
        if c["protocol"] == "unifi":
            return ("unifi", cam.can_talk, cam.has_light and (c["lamp"], c["lamp_own"], c["lamp_ip"]), c["ip"], self.cfg["nvr"], c["name"], c["height"], c["small"], c["fps"], cam.controls, cam.digital, c["unifi_model"])
        return ("onvif", HOST_IP if SHARED else c["ip"])

    def ai_folder(self, cid):
        return os.path.join(os.path.dirname(os.path.abspath(self.cfg.path)), "unifi", cid)

    async def _net_up(self, cam):
        c, unifi = cam.c, cam.c["protocol"] == "unifi"
        self.net_error.pop(c["id"], None)
        self.no_address.discard(c["id"])
        moved = lambda ip: asyncio.create_task(self.moved(c["id"]))
        try:
            if unifi:
                if not self.cfg["nvr"]:
                    raise RuntimeError("Set the address of the Protect console in Settings")
                if SHARED and not c["ip"]:
                    raise RuntimeError("Set a camera IP address")
                host = c["ip"] if SHARED else (await self.net.up(c, c["ip"], moved))[0]
                dev, bind = UnifiCam(cam, host, self.cfg["nvr"], self.ai_folder(c["id"]), f"rtsp://bridge:{self.pub}@127.0.0.1:{RTSP}",
                                     f"http://127.0.0.1:{PORT}/internal/{self.key}", self.firmware, self.new_firmware, None if SHARED else self.net), host
                self.ai = self.ai or Worker(lambda: [(d.cam, d.sink) for d, _, _ in list(self.devs.values())
                                                     if isinstance(d, UnifiCam) and d.state == "connected"])
            elif SHARED:
                used = {d.port for d, _, _ in self.devs.values()}
                port = next(p for p in range(ONVIF, ONVIF + 100) if p not in used)
                dev, ifname, bind = Device(cam, self.cfg, HOST_IP, port, RTSP), None, "0.0.0.0"
            else:
                host, ifname = await self.net.up(c, c["ip"], moved)
                dev, bind = Device(cam, self.cfg, host, 80, RTSP), host
            dev.key = self.net_key(cam)
            await dev.start(bind)
            disc = None
            if not SHARED and not unifi:
                disc = await Discovery.start(dev, ifname, host)
            self.devs[c["id"]] = (dev, disc, dict(c))
        except (RuntimeError, OSError) as e:
            self.net_error[c["id"]] = str(e)
            if isinstance(e, NoAddress):
                self.no_address.add(c["id"])
            if not SHARED:
                await self.net.down(c)
            log.warning("%s: network: %s", c["name"], e)

    def new_firmware(self, first):
        for dev, _, _ in list(self.devs.values()):
            if isinstance(dev, UnifiCam) and dev is not first and dev.platform == first.platform and dev.version != first.version:
                dev.again()

    async def _net_down(self, cid):
        dev = self.devs.pop(cid, None)
        if dev:
            if dev[1]:
                dev[1].close()
            await dev[0].stop()
            if not SHARED:
                await self.net.down(dev[2])

    async def moved(self, cid):
        """The router gave another address."""
        async with self.lock:
            if cid in self.cams and cid in self.devs:
                await self._net_down(cid)
                await self._net_up(self.cams[cid])

    async def poll_address(self):
        while True:
            await asyncio.sleep(30)
            for cid in list(self.no_address):
                if cid in self.cams:
                    await self.apply(self.cams[cid].c)

    async def _remove(self, cid):
        await self._net_down(cid)
        cam = self.cams.pop(cid, None)
        if cam:
            await cam.close()

    async def remove(self, cid):
        async with self.lock:
            await self._remove(cid)

    async def readopt(self, cid):
        async with self.lock:
            dev = self.devs.get(cid)
            if not dev or not isinstance(dev[0], UnifiCam):
                raise ValueError("This camera does not use UniFi AI")
            cam = self.cams[cid]
            await self._net_down(cid)
            dev[0].forget()
            await self._net_up(cam)

    async def readopt_lamp(self, cid):
        async with self.lock:
            lamp = getattr((self.devs.get(cid) or [None])[0], "lamp", None)
            if not lamp:
                raise ValueError("This light is not in Protect")
            await lamp.stop()
            lamp.forget()
            lamp.light, lamp.state = None, "wait"
            lamp.start()

    async def tick(self):
        while True:
            for cam in list(self.cams.values()):
                try:
                    await cam.tick()
                except Exception:
                    log.exception("camera tick")
            await asyncio.sleep(0.5)

    async def poll_events(self):
        """Ask Wyze for new motion events. The camera finds motion with its own sensor while it sleeps."""
        since = int(time.time() * 1000)
        while True:
            await asyncio.sleep(4)
            by_mac = {c.c["mac"]: c for c in self.cams.values() if c.c["kind"] == "wyze"}
            if not (by_mac and self.wyze.ready):
                continue
            try:
                events = await self.wyze.events(list(by_mac), max(since, int(time.time() * 1000) - 120000))
                self.poll_ok, self.poll_error = time.time(), ""
            except WyzeError as e:
                self.poll_error = str(e)
                await asyncio.sleep(15)
                continue
            except Exception as e:
                log.exception("event poll")
                self.poll_error = type(e).__name__
                await asyncio.sleep(15)
                continue
            for e in events:
                if e["id"] not in self.seen and e["mac"] in by_mac:
                    log.info("%s: Wyze motion event", by_mac[e["mac"]].c["name"])
                    by_mac[e["mac"]].motion("wyze")
                self.seen[e["id"]] = time.time()
                for kind in e["found"]:                        # Wyze can add this some seconds after the event
                    if (key := f"{e['id']} {kind}") not in self.seen and e["mac"] in by_mac:
                        log.info("%s: Wyze found: %s", by_mac[e["mac"]].c["name"], kind)
                        by_mac[e["mac"]].told[kind] = time.time() + TOLD
                    self.seen[key] = time.time()
            self.seen = {k: t for k, t in self.seen.items() if time.time() - t < 600}

    async def poll_extras(self):
        """Battery level and saved positions, from Wyze. If this fails, the camera still works."""
        while True:
            await asyncio.sleep(EXTRAS[0])
            for cam in list(self.cams.values()):
                mac, model = cam.c["mac"], cam.c["model"]
                if cam.c["kind"] != "wyze" or not self.wyze.ready:
                    continue
                for name, ask in (("battery", self.wyze.battery if model in models.LEVEL else None),
                                  ("spots", self.wyze.positions if models.PTZ.get(model) == "lake" else None)):
                    try:
                        if ask:
                            setattr(cam, name, await ask(mac, model))
                    except Exception as e:                      # an API change must not stop the app
                        log.info("%s: no %s from Wyze: %s", cam.c["name"], name, e if isinstance(e, WyzeError) else type(e).__name__)
            await asyncio.sleep(EXTRAS[1])

    async def poll_blink(self):
        """Blink has no push for other apps. A clip is in the list only after Blink saved it, so motion comes late."""
        begin, seen, n, late = time.time(), set(), 0, 0
        while True:
            await asyncio.sleep(10)
            cams = {c.c["mac"]: c for c in self.cams.values() if c.c["kind"] == "blink"}
            if not (cams and self.blink.ready):
                continue
            try:
                if time.time() - self.blink.listed > 3600:
                    await self.blink.cameras()
                events = await self.blink.events(max(begin, time.time() - 600))
                if n % 3 == 0:
                    events += await self.blink.local_events()
                n, self.blink.error, late = n + 1, "", 0
            except Exception as e:                              # an API change must not stop the app
                if not isinstance(e, BlinkError):
                    log.exception("Blink poll")
                self.blink.error = str(e) or type(e).__name__
                late = min(late + 30, 300)
                await asyncio.sleep(late)
                continue
            for e in events:
                cam = cams.get(e["mac"])
                if cam and e["id"] not in seen and e["ts"] > max(begin, time.time() - 300) and not cam.was_live(e["ts"]):
                    log.info("%s: Blink motion clip", cam.c["name"])
                    cam.motion("wyze")
                seen.add(e["id"])

    async def set_blink(self, new):
        old, self.blink, self.blink_new = self.blink, new, None
        self.cfg["blink"], new.save = new.conf, self.cfg.save
        self.cfg.save()
        for c in self.cams.values():
            c.blink, c.retry_at = new, 0
        await old.close()

    async def set_account(self):
        await self.wyze.close()
        self.wyze = Wyze(self.cfg["wyze"])
        for c in self.cams.values():
            c.wyze, c.retry_at = self.wyze, 0

    async def close(self):
        self.faces.close()
        if self.ai:
            self.ai.close()
        for cid in list(self.cams):
            await self.remove(cid)
        await self.wyze.close()
        await self.blink.close()
        if self.blink_new:
            await self.blink_new.close()
        if self.mtx and self.mtx.returncode is None:
            self.mtx.terminate()


# ---- web
routes = web.RouteTableDef()


def make_cookie(cfg):
    exp = str(int(time.time()) + MAX_AGE)
    return exp + "." + hmac.new(cookie_key(cfg), exp.encode(), hashlib.sha256).hexdigest()


def cookie_key(cfg):        # a new password makes all old sessions invalid
    return (cfg["secret"] + (cfg["admin"] or {}).get("hash", "")).encode()


def logged_in(req):
    cfg = req.app["cfg"]
    exp, _, sig = req.cookies.get(COOKIE, "").partition(".")
    return bool(cfg["admin"]) and exp.isdigit() and int(exp) > time.time() and hmac.compare_digest(
        sig.encode(), hmac.new(cookie_key(cfg), exp.encode(), hashlib.sha256).hexdigest().encode())


@web.middleware
async def guard(req, handler):
    if req.path.startswith("/api/"):
        # A custom header is not possible in a cross-site form, so this stops CSRF.
        if req.method != "GET" and req.headers.get("X-Requested-With") != "bridge":
            return web.json_response({"error": "Bad request"}, status=400)
        if req.path not in ("/api/state", "/api/login", "/api/setup") and not logged_in(req):
            return web.json_response({"error": "Log in"}, status=401)
    try:
        r = await handler(req)
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        return web.json_response({"error": str(e) or "Bad request"}, status=400)
    except WyzeError as e:
        return web.json_response({"error": str(e)}, status=502)
    r.headers.setdefault("Cache-Control", "no-cache")
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["X-Frame-Options"] = "SAMEORIGIN"
    return r


def session_reply(req):
    r = web.json_response({"ok": True})
    r.set_cookie(COOKIE, make_cookie(req.app["cfg"]), max_age=MAX_AGE, httponly=True, samesite="Lax",
                 secure=req.headers.get("X-Forwarded-Proto") == "https")
    return r


@routes.post("/api/setup")
async def setup(req):
    cfg, d = req.app["cfg"], await req.json()
    if cfg["admin"]:
        raise ValueError("The password is already set")
    if len(d["password"]) < 8:
        raise ValueError("Use 8 or more characters")
    cfg["admin"] = hash_password(d["password"])
    cfg.save()
    return session_reply(req)


@routes.post("/api/login")
async def login(req):
    d, app = await req.json(), req.app
    async with app["login_lock"]:                       # one try at a time, with a delay after a bad one
        if not check_password(str(d["password"]), app["cfg"]["admin"]):
            await asyncio.sleep(1)
            return web.json_response({"error": "Wrong password"}, status=403)
    return session_reply(req)


@routes.post("/api/logout")
async def logout(req):
    r = web.json_response({"ok": True})
    r.del_cookie(COOKIE)
    return r


@routes.get("/api/state")
async def state(req):
    unifi_name = lambda k: MODELS[k][0].removeprefix("UVC ") if k in MODELS else ""
    cfg, m = req.app["cfg"], req.app["m"]
    if not logged_in(req):
        return web.json_response({"setup": not cfg["admin"], "login": bool(cfg["admin"])})
    w = cfg["wyze"]
    cams = []
    for c in cfg["cameras"]:
        dev = m.devs.get(c["id"])
        cams.append({**{k: v for k, v in c.items() if k != "lan"}, **models.info(c["model"], c["kind"]), "address": f"{dev[0].host}:{dev[0].port}" if dev else "",
                     "unifi_auto": unifi_name(closest(c["kind"], c["model"], m.cams[c["id"]].controls)) if c["id"] in m.cams else "",
                     "queue": round(waiting(dev[0].host, m.cfg["nvr"]) / (c["bitrate"] * 125), 1) if dev and hasattr(dev[0], "sysid") else 0,      # seconds
                     "unifi_now": unifi_name(getattr(dev[0], "sysid", "")) if dev else "",
                     "unifi": getattr(dev[0], "state", "") if dev else "", "lamp_state": getattr(getattr(dev[0], "lamp", None), "state", "") if dev else "", "lamp_address": getattr(getattr(dev[0], "lamp", None), "at", "") if dev else "", "net_error": m.net_error.get(c["id"], ""),
                     "status": m.cams[c["id"]].status() if c["id"] in m.cams else None})
    return web.json_response({
        "account": {"email": w["email"], "api_id": w["api_id"], "ready": m.wyze.ready, "totp": bool(w["totp"]),
                    "error": m.wyze.error or m.poll_error},
        "blink": {"email": cfg["blink"]["email"], "ready": m.blink.ready, "code": bool(m.blink_new), "error": m.blink.error},
        "settings": {"timezone": cfg["timezone"], "latitude": cfg["latitude"], "longitude": cfg["longitude"], "nvr": cfg["nvr"], "gpu": cfg["gpu"], "topology": cfg["topology"], "camera_net": cfg["camera_net"]}, "gpu": gpu.status(), "ai": ai.status(), "update": m.updates.status(),
        "faces": cfg["faces"], "unifi_models": [[k, v[0].removeprefix("UVC ")] for k, v in MODELS.items()],
        "onvif": cfg["onvif"], "shared": SHARED, "cameras": cams})


@routes.put("/api/account")
async def account(req):
    cfg, d = req.app["cfg"], await req.json()
    new = dict(cfg["wyze"])
    for k in ("email", "password", "api_id", "api_key", "totp"):
        if d.get(k):                                    # an empty field keeps the saved value
            new[k] = str(d[k]).strip() if k != "password" else "md5:" + wyze_hash(d[k])
    if d.get("clear_totp"):
        new["totp"] = ""
    test = Wyze(new)
    try:
        await test.login()
    finally:
        await test.close()
    cfg["wyze"] = new
    cfg.save()
    await req.app["m"].set_account()
    return web.json_response({"ok": True})


@routes.put("/api/blink")
async def blink_login(req):
    m, d = req.app["m"], await req.json()
    if m.blink_new:
        await m.blink_new.close()
        m.blink_new = None
    new = Blink({"email": str(d["email"]).strip(), "login": {}})
    try:
        done = await new.login(new.conf["email"], str(d["password"]))
    except BaseException:
        await new.close()
        raise
    if done:
        await m.set_blink(new)
    else:
        m.blink_new = new
    return web.json_response({"code": not done})


@routes.put("/api/blink/cancel")
async def blink_cancel(req):
    m = req.app["m"]
    if m.blink_new:
        await m.blink_new.close()
        m.blink_new = None
    return web.json_response({"ok": True})


@routes.put("/api/blink/code")
async def blink_code(req):
    m, d = req.app["m"], await req.json()
    if not m.blink_new:
        raise ValueError("Log in to Blink first")
    await m.blink_new.code(str(d["code"]).strip())
    await m.set_blink(m.blink_new)
    return web.json_response({"ok": True})


@routes.get("/api/faces")
async def faces(req):
    return web.json_response(req.app["m"].faces.state())


@routes.put("/api/faces")
async def faces_on(req):
    cfg, f = req.app["cfg"], req.app["m"].faces
    cfg["faces"] = f.on = bool((await req.json())["on"])
    cfg.save()
    if not f.on:
        f.seen = []
    return web.json_response({"ok": True})


@routes.get("/api/faces/img/{id}")
async def face_image(req):
    body = req.app["m"].faces.image(req.match_info["id"])
    if not body:
        raise web.HTTPNotFound()
    return web.Response(body=body, content_type="image/jpeg", headers={"Cache-Control": "no-store"})


@routes.post("/api/faces/photo")
async def face_photo(req):
    data = b""
    async for part in req.content.iter_chunked(65536):
        data += part
        if len(data) > 6_000_000:
            raise ValueError("The picture is too large")
    await asyncio.to_thread(req.app["m"].faces.photo, req.query.get("name", ""), data)
    return web.json_response({"ok": True})


@routes.post("/api/faces/seen/{id}")
async def face_name(req):
    req.app["m"].faces.name(req.match_info["id"], (await req.json())["name"])
    return web.json_response({"ok": True})


@routes.delete("/api/faces/people/{id}")
async def face_forget(req):
    req.app["m"].faces.forget(req.match_info["id"])
    return web.json_response({"ok": True})


@routes.delete("/api/faces")
async def faces_forget(req):
    req.app["m"].faces.forget()
    return web.json_response({"ok": True})


@routes.put("/api/settings")
async def settings(req):
    cfg, d = req.app["cfg"], await req.json()
    try:
        ZoneInfo(d["timezone"])
    except Exception:
        raise ValueError("Unknown time zone")
    lat, lon = (None if d.get(k) in (None, "") else float(d[k]) for k in ("latitude", "longitude"))
    if (lat is None) != (lon is None) or lat is not None and not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("Bad latitude or longitude")
    nvr = str(d.get("nvr", cfg["nvr"])).strip()
    if nvr:
        import ipaddress
        nvr = str(ipaddress.IPv4Address(nvr))
    cfg.d.update(timezone=d["timezone"], latitude=lat, longitude=lon, nvr=nvr)
    if "camera_net" in d:
        cfg.d["camera_net"] = finding.networks(d["camera_net"])
    if "topology" in d:
        cfg.d["topology"] = d["topology"] is True
        req.app["m"].net.tell(*([] if cfg["topology"] else [0]))
    if "gpu" in d:
        cfg.d["gpu"] = gpu.enabled = d["gpu"] in (True, "on")
    cfg.save()
    for c in cfg["cameras"]:
        if c["protocol"] == "unifi":
            await req.app["m"].apply(c)
    return web.json_response({"ok": True})


@routes.post("/api/update/check")
async def update_check(req):
    u = req.app["m"].updates
    await u.check()
    return web.json_response(u.status())


@routes.get("/api/discover")
async def discover(req):
    have = {c["mac"] for c in req.app["cfg"]["cameras"]}
    return web.json_response([{**c, **models.info(c["model"], c["kind"]), "added": c["mac"] in have}
                              for c in await all_cameras(req.app["m"])])


@routes.post("/api/scan")
async def scan(req):
    """Search for the Wyze cameras of the account in the network that the user typed."""
    cfg, m = req.app["cfg"], req.app["m"]
    cfg.d["camera_net"] = finding.networks((await req.json()).get("camera_net"))
    cfg.save()
    if not cfg["camera_net"]:
        raise ValueError("Type a network. Example: 192.168.20.0/24")
    if not m.wyze.ready:
        raise WyzeError("Connect a Wyze account first")
    cams = [c for c in await m.wyze.cameras() if finding.local(c["model"])]
    got = await m.finder.search({c["mac"]: m.wyze.devices[c["mac"]] for c in cams})
    have = {c["mac"]: c["id"] for c in cfg["cameras"]}
    for c in cams:
        if c["mac"] in got and (cam := m.cams.get(have.get(c["mac"]))) and not cam.out.live:
            cam.retry_at = 0                                 # try the new address now
    return web.json_response([{**c, **models.info(c["model"], "wyze"), "added": c["mac"] in have, "address": got.get(c["mac"], "")} for c in cams])


async def all_cameras(m):
    """Cameras of each connected account. One account with an error does not hide the other."""
    out, error = [], None
    for kind, acc in (("wyze", m.wyze), ("blink", m.blink)):
        if acc.ready:
            try:
                out += [{**c, "kind": kind} for c in await acc.cameras()]
            except WyzeError as e:
                error = e
    if error and not out:
        raise error
    if not (m.wyze.ready or m.blink.ready):
        raise WyzeError("Connect a Wyze or Blink account first")
    return out


@routes.post("/api/cameras")
async def add(req):
    cfg, m, d = req.app["cfg"], req.app["m"], await req.json()
    if d.get("virtual"):
        cid = "virtual" + secrets.token_hex(4)
        base = {"kind": "virtual", "name": "Virtual camera"}
    else:
        found = await find(req, d["mac"])
        cid = "".join(ch for ch in found["mac"].lower() if ch.isalnum() or ch == "_")
        # A camera with a cable can be live all the time. A battery camera cannot.
        base = {"kind": found["kind"], "mac": found["mac"], "model": found["model"], "name": found["name"][:40],
                "mode": "motion" if found["model"] in models.BATTERY or found["model"] not in models.MODELS else "always"}
    c = clean_camera({**base, "id": cid, "vmac": virtual_mac(cid)}, {"ip": d.get("ip", "")})
    check_ip(cfg, c)
    cfg["cameras"].append(c)
    cfg.save()
    await m.apply(c)
    return web.json_response({"id": cid})


async def find(req, mac):
    found = next((c for c in await all_cameras(req.app["m"]) if c["mac"] == mac), None)
    if not found:
        raise ValueError("Camera not found in your accounts")
    if any(c["mac"] == mac for c in req.app["cfg"]["cameras"]):
        raise ValueError("This camera is already added")
    return found


@routes.post("/api/cameras/{id}/connect")
async def connect(req):
    """Replace a virtual camera with a real one. The address stays the same, so Protect keeps the camera."""
    cfg, old = req.app["cfg"], get_cam(req)
    if old["kind"] != "virtual":
        raise ValueError("This is not a virtual camera")
    found = await find(req, (await req.json())["mac"])
    c = {**old, "kind": found["kind"], "mac": found["mac"], "model": found["model"], "name": found["name"][:40]}
    cfg["cameras"][cfg["cameras"].index(old)] = c
    cfg.save()
    await req.app["m"].apply(c)
    return web.json_response({"ok": True})


@routes.get("/internal/signal/{id}/{key}")
async def signal(req):
    """go2rtc gets its WebRTC data here, one time. The key is random and never leaves the container."""
    cam = req.app["m"].cams.get(req.match_info["id"])
    data = cam and cam.signals.pop(req.match_info["key"], None)
    return web.json_response(data or {"result": "not found"}, status=200 if data else 404)


def check_ip(cfg, c):
    used = lambda o: [a for a in (o["ip"], o["lamp"] and o["lamp_own"] and o["lamp_ip"]) if a]
    mine, others = used(c), [a for o in cfg["cameras"] if o["id"] != c["id"] for a in used(o)]
    if len(set(mine)) < len(mine):
        raise ValueError("The camera and its light need different IP addresses")
    if set(mine) & set(others):
        raise ValueError("Another camera uses this IP address")


def get_cam(req):
    c = req.app["cfg"].camera(req.match_info["id"])
    if not c:
        raise ValueError("No such camera")
    return c


@routes.put("/api/cameras/{id}")
async def edit(req):
    cfg, old = req.app["cfg"], get_cam(req)
    c = clean_camera(old, await req.json())
    check_ip(cfg, c)
    if c["mode"] == "daynight" and c["day_source"] == "sun" and cfg["latitude"] is None:
        raise ValueError("Set latitude and longitude in Settings first")
    cfg["cameras"][cfg["cameras"].index(old)] = c
    cfg.save()
    await req.app["m"].apply(c)
    return web.json_response({"ok": True})


@routes.delete("/api/cameras/{id}")
async def delete(req):
    cfg, c = req.app["cfg"], get_cam(req)
    cfg["cameras"].remove(c)
    cfg["leases"].pop(c["vmac"], None)
    cfg.save()
    await req.app["m"].remove(c["id"])
    for end in ("", "-light"):
        shutil.rmtree(req.app["m"].ai_folder(c["id"]) + end, ignore_errors=True)
    return web.json_response({"ok": True})


def running(req):
    cam = req.app["m"].cams.get(req.match_info["id"])
    if not cam:
        raise ValueError("The camera is off")
    return cam


@routes.post("/api/cameras/{id}/wake")
async def wake(req):
    running(req).wake()
    return web.json_response({"ok": True})


@routes.post("/api/cameras/{id}/sleep")
async def sleep(req):
    running(req).sleep()
    return web.json_response({"ok": True})


@routes.post("/api/cameras/{id}/test-motion")
async def test_motion(req):
    running(req).motion("wyze")
    return web.json_response({"ok": True})


@routes.post("/api/cameras/{id}/light")
async def light(req):
    await running(req).light(max(0, int((await req.json())["seconds"])))
    return web.json_response({"ok": True})


@routes.post("/api/cameras/{id}/position")
async def position(req):
    running(req).go_to(int((await req.json())["n"]))
    return web.json_response({"ok": True})


@routes.post("/api/cameras/{id}/preset")
async def preset(req):
    d, cam = await req.json(), running(req)
    if "name" in d or d.get("home") == "set":
        await cam.locate()
    cam.preset(d)
    return web.json_response({"ok": True})


@routes.post("/api/cameras/{id}/readopt")
async def readopt(req):
    await req.app["m"].readopt(get_cam(req)["id"])
    return web.json_response({"ok": True})


@routes.post("/api/cameras/{id}/readopt-light")
async def readopt_light(req):
    await req.app["m"].readopt_lamp(get_cam(req)["id"])
    return web.json_response({"ok": True})


def child(req):
    if not hmac.compare_digest(req.match_info["key"].encode(), req.app["m"].key.encode()):
        raise web.HTTPNotFound()
    return running(req)


@routes.get("/internal/{key}/frame/{id}")
async def child_frame(req):
    body = await asyncio.to_thread(jpeg, child(req).out, 1920)
    return web.Response(body=body, content_type="image/jpeg")


@routes.post("/internal/{key}/ptz/{id}")
async def child_ptz(req):
    cam, d = child(req), await req.json()
    if "where" in d:
        await cam.locate()
        return web.json_response({"place": cam.here(), "zoom": round((cam.out.zoom.scale - 1) / (MOST - 1) * 100)})
    if "new_home" in d:
        if d["new_home"] is None:
            await cam.locate()
            cam.set_home(cam.here())
        else:
            cam.home_from(d["new_home"])
        return web.json_response({"ok": True})
    if d.get("home"):
        cam.go_home(protect=d.get("place"))
        return web.json_response({"ok": True})
    if "spot" in d and cam.to_place(d.get("place")):
        return web.json_response({"ok": True})
    if "spot" in d:
        cam.go_to(int(d["spot"]))
        return web.json_response({"ok": True})
    if "center" in d:
        x, y = (max(0, min(1000, float(v))) / 1000 for v in d["center"])
        cam.center(x, y)
        return web.json_response({"ok": True})
    if "zoom" in d:
        cam.zoom_to(float(d["zoom"]))
        return web.json_response({"ok": True})
    x, y, z = (float(d[k]) / 1000 for k in "xyz")             # Protect: -1000 to 1000
    cam.move(direction(x, y), x, y, z)
    return web.json_response({"ok": True})


FROM_PROTECT = {"image": (NEUTRAL, clean_image), "osd": (OSD, clean_osd), "mic": (MIC, clean_mic), "track": (TRACK, clean_track), "color": (COLOR, clean_color)}


@routes.post("/internal/{key}/set/{what}/{id}")
async def child_set(req):
    """Protect sends all its values at each connection. Use only what changed, so it does not replace settings from this app."""
    child(req)
    cfg, old, new, what = req.app["cfg"], get_cam(req), await req.json(), req.match_info["what"]
    neutral, clean = FROM_PROTECT[what]
    seen = {**neutral, **old[what + "_protect"]}
    got = clean(new, seen)
    changed = {k: v for k, v in got.items() if v != seen[k]}
    if changed:
        c = {**clean_camera(old, {what: changed}), what + "_protect": got}
        cfg["cameras"][cfg["cameras"].index(old)] = c
        cfg.save()
        await req.app["m"].apply(c)
    return web.json_response({"ok": True})


@routes.post("/internal/{key}/light/{id}")
async def child_light(req):
    await child(req).light(max(1, int((await req.json())["seconds"])))
    return web.json_response({"ok": True})


@routes.post("/internal/{key}/restart/{id}")
async def child_restart(req):
    child(req).restart()
    return web.json_response({"ok": True})


MOVES = {"stop": (0, 0, 0), "full": (), "left": (-.7, 0, 0), "right": (.7, 0, 0), "up": (0, .7, 0), "down": (0, -.7, 0), "in": (0, 0, .7), "out": (0, 0, -.7)}


@routes.post("/api/cameras/{id}/ptz")
async def ptz(req):
    d, cam = await req.json(), running(req)
    if "center" in d:
        cam.center(*(max(0, min(1, float(v))) for v in d["center"]))
        return web.json_response({"ok": True})
    to = d["direction"]
    if to not in MOVES:
        raise ValueError("Bad direction")
    if to == "full":
        cam.by_user()
        cam.out.zoom.home()
    else:
        cam.turning = ""                                      # send it also if it is the same as the last one
        cam.move(to if to in ("up", "down", "left", "right") else None, *MOVES[to])
    return web.json_response({"ok": True})


@routes.get("/api/cameras/{id}/frame.jpg")
async def frame(req):
    body = await asyncio.to_thread(jpeg, running(req).out, 960, "full" in req.query)
    return web.Response(body=body, content_type="image/jpeg", headers={"Cache-Control": "no-store"})


@routes.get("/healthz")
async def health(req):
    return web.json_response({"ok": True})


@routes.get("/")
async def index(req):
    return web.FileResponse(os.path.join(PUBLIC, "index.html"))


async def lifespan(app):
    m = app["m"] = Manager(app["cfg"])
    tasks = [asyncio.create_task(m.run_mediamtx())]
    await asyncio.sleep(1)
    if not SHARED:
        try:
            await asyncio.to_thread(lan.keep_web_port)
            await asyncio.to_thread(lan.keep_lan, GATEWAY)
        except (RuntimeError, OSError, ValueError) as e:
            log.warning("web port route: %s", e)
    wait = [c["id"] for c in app["cfg"]["cameras"] if not c["ip"] and not SHARED]        # these need an answer from the router

    async def rest():
        for cid in wait:
            if c := app["cfg"].camera(cid):
                await m.apply(c)
    for c in list(app["cfg"]["cameras"]):
        if c["id"] not in wait:
            await m.apply(c)
    tasks.append(asyncio.create_task(rest()))
    tasks += [asyncio.create_task(f()) for f in (m.tick, m.poll_address, m.net.announce, m.updates.run, m.poll_events, m.poll_extras, m.poll_blink, m.watch_viewers)]
    yield
    for t in tasks:
        t.cancel()
    await m.close()


def make_app(cfg=None):
    app = web.Application(middlewares=[guard], client_max_size=64 * 1024)
    app["cfg"], app["login_lock"] = cfg or Config(), asyncio.Lock()
    app.add_routes(routes)
    app.router.add_static("/", PUBLIC)
    app.cleanup_ctx.append(lifespan)
    return app


if __name__ == "__main__":
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("aiohttp.access").setLevel("WARNING")
    web.run_app(make_app(), host=None if SHARED else lan.own() or None, port=PORT, print=None)
