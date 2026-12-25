"""Small async client for the Wyze cloud: login, camera list, events, Agora ("lake") sessions.

Protocol facts come from the public wyzeapy and docker-wyze-bridge projects. The constants below
are part of Wyze's public apps. They are not account secrets.
"""
import asyncio, base64, hashlib, hmac, json, logging, random, struct, time, uuid
from urllib.parse import unquote

import aiohttp

log = logging.getLogger("wyze")
from .models import LIGHT

AUTH = "https://auth-prod.api.wyze.com"
APP = "https://api.wyzecam.com/app"
CLOUD = "https://app-core.cloud.wyze.com/app"
WEB = "https://app.wyzecam.com/app"
DEVICE = "https://devicemgmt-service-beta.wyze.com/device-management/api"
VER = "3.6.5.5"
APP_ID, APP_SECRET = "9319141212m2ik", "wyze_app_secret_key_132"
WEB_ID, WEB_SECRET = "strv_e7f78e9e7738dc50", "gbJojEBViLklgwyyDikx5ztSvKBXI5oU"
MOBILE_KEY = "WMXHYf79Nr5gIlt3r0r7p9Tcw5bvs6BB4U8O8nGJ"
SC = "9f275790cab94a72bd206c8876429f3c"
TAGS = {101: "person", 102: "vehicle", 103: "animal"}      # results of the AI of Wyze (in the camera or in the cloud)
SV = {"default": "e1fe392906d54888a9b99b88de4162d7", "events": "782ced6909a44d92a1f70d582bbe88be"}


class WyzeError(Exception):
    def __init__(self, msg, code=""):
        super().__init__(msg)
        self.code = str(code)


def hash_password(pw):
    if pw.startswith("md5:"):
        return pw[4:]
    for _ in range(3):
        pw = hashlib.md5(pw.encode()).hexdigest()
    return pw


def totp(secret, now=None):
    s = secret.replace(" ", "").upper()
    key = base64.b32decode(s + "=" * (-len(s) % 8))
    d = hmac.new(key, struct.pack(">Q", int((now or time.time()) // 30)), hashlib.sha1).digest()
    o = d[-1] & 15
    return f"{(struct.unpack('>I', d[o:o + 4])[0] & 0x7FFFFFFF) % 10**6:06d}"


def sign(body, token, secret):
    key = hashlib.md5((token + secret).encode()).hexdigest()
    return hmac.new(key.encode(), body.encode(), hashlib.md5).hexdigest()


def xxtea_decrypt(encoded, token):
    """Decrypt a base64 XXTEA value ("with length" type). Key: first 16 bytes of the token."""
    raw = base64.b64decode(encoded)
    if len(raw) < 8 or len(raw) % 4:
        raise WyzeError("Bad encrypted stream key")
    n = len(raw) // 4
    v = list(struct.unpack(f"<{n}I", raw))
    k = struct.unpack("<4I", token.encode()[:16].ljust(16, b"\0"))
    M, total = 0xFFFFFFFF, (6 + 52 // n) * 0x9E3779B9 & 0xFFFFFFFF
    y = v[0]
    while total:
        e = total >> 2 & 3
        for p in range(n - 1, -1, -1):
            z = v[p - 1]
            mx = ((z >> 5 ^ y << 2) + (y >> 3 ^ z << 4)) ^ ((total ^ y) + (k[p & 3 ^ e] ^ z))
            y = v[p] = v[p] - mx & M
        total = total - 0x9E3779B9 & M
    size = v[-1]
    if not len(raw) - 8 < size <= len(raw) - 4:
        raise WyzeError("Could not decrypt the stream key")
    return struct.pack(f"<{n}I", *v)[:size].decode()


def token_user(token):
    try:
        part = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))).get("user_id", "")
    except (IndexError, ValueError):
        return ""


def found(event):
    """What the AI of Wyze found. The codes are in the event or in its files, as numbers or as objects."""
    codes = set()

    def walk(v, inside=False):
        if isinstance(v, dict):
            for k, x in v.items():
                walk(x, inside or "tag_list" in k)
        elif isinstance(v, list):
            for x in v:
                walk(x, inside)
        elif inside and str(v).isdigit():
            codes.add(int(v))
    walk(event)
    return [TAGS[c] for c in sorted(codes) if c in TAGS]


class Wyze:
    def __init__(self, creds):
        self.c = creds
        self.phone = str(uuid.uuid4())
        self.token = self.user = ""
        self.expires = 0
        self.retry_at = 0
        self.error = ""
        self.lock = asyncio.Lock()
        self.http = None
        self.devices, self.listed = {}, 0

    @property
    def ready(self):
        return all(self.c.get(k) for k in ("email", "password", "api_id", "api_key"))

    async def close(self):
        if self.http:
            await self.http.close()

    async def _post(self, url, headers, body):
        self.http = self.http or aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))
        data = body if isinstance(body, str) else json.dumps(body)
        try:
            async with self.http.post(url, data=data, headers={"Content-Type": "application/json", **headers},
                                      allow_redirects=False) as r:
                try:
                    d = json.loads(await r.text())
                except ValueError:
                    raise WyzeError(f"Wyze sent HTTP {r.status}")
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            raise WyzeError(f"Cannot reach Wyze: {type(e).__name__}")
        code = str(d.get("code", d.get("errorCode", 1)))
        if code not in ("0", "1") or r.status >= 400:
            raise WyzeError(d.get("msg") or d.get("description") or f"Wyze error {code} (HTTP {r.status})", code)
        return d

    async def login(self):
        """Log in if there is no good token. After a failure, wait before the next try."""
        async with self.lock:
            if self.token and time.time() < self.expires:
                return
            if not self.ready:
                raise WyzeError("Wyze account is not set")
            if time.time() < self.retry_at:
                raise WyzeError(self.error)
            try:
                await self._login()
                self.error = ""
            except WyzeError as e:
                self.error, self.retry_at = f"Wyze login failed: {e}", time.time() + 60
                raise WyzeError(self.error)

    async def _login(self):
        body = {"email": self.c["email"].strip(), "password": hash_password(self.c["password"])}
        d = await self._post(AUTH + "/api/user/login",
                             {"apikey": self.c["api_key"], "keyid": self.c["api_id"], "phone-id": self.phone,
                              "User-Agent": "wyze-protect-bridge"}, body)
        if not d.get("access_token") and d.get("mfa_options"):
            if not self.c.get("totp"):
                raise WyzeError("the account uses 2-step login. Add the authenticator secret")
            det = d.get("mfa_details") or {}
            apps = det.get("totp_apps")
            app = apps[0].get("app_id", "") if isinstance(apps, list) and apps else apps or det.get("app_id", "")
            body.update(mfa_type="TotpVerificationCode", verification_id=app,
                        verification_code=totp(self.c["totp"]))
            d = await self._post(AUTH + "/user/login", {"X-API-Key": MOBILE_KEY, "phone-id": self.phone,
                                                        "User-Agent": f"wyze_ios_{VER}"}, body)
        if not d.get("access_token"):
            raise WyzeError("no access token in the reply")
        self.token = d["access_token"]
        self.user = d.get("user_id") or token_user(self.token)
        self.expires = time.time() + 23 * 3600

    async def _auth(self, call):
        """Run call(token). If Wyze rejects the token, log in again one time."""
        for last in (False, True):
            await self.login()
            token = self.token
            try:
                return await call(token)
            except WyzeError as e:
                if e.code != "2001" or last:
                    raise
                if self.token == token:
                    self.expires = 0

    async def _device(self, path, mac, model, capability):
        async def call(token):
            now = int(time.time() * 1000)
            return await self._post(DEVICE + path, {"authorization": token, "User-Agent": "wyze-protect-bridge"}, {
                "capabilities": [capability], "nonce": now, "transactionId": uuid.uuid4().hex,
                "targetInfo": {"id": mac, "productModel": model, "type": "DEVICE"}})
        return await self._auth(call)

    async def light(self, mac, model, on):
        name = LIGHT[model]
        await self._device("/action/run_action", mac, model, {
            "iid": 5 if name == "spotlight" else 4, "name": name, "properties": [{"prop": "on", "value": "1" if on else "0"}]})

    async def track(self, mac, model, on):
        """The switch in the Wyze app: the camera follows a person itself."""
        props = [{"prop": "tracking-ai", "value": on}] if model == "ME_WCO3" else [{"prop": "tracking-ai", "value": False}, {"prop": "tracking", "value": on}]
        await self._device("/action/run_action", mac, model, {"name": "camera-pnt", "properties": props})

    async def battery(self, mac, model):
        """Percent, or None."""
        d = await self._device("/device-property/get_iot_prop", mac, model, {
            "iid": 7, "name": "battery", "properties": ["battery-level", "charging-status", "power-source"]})
        for c in (d.get("data") or {}).get("capabilities") or []:
            v = (c.get("properties") or {}).get("battery-level") if c.get("name") == "battery" else None
            if str(v).isdigit() and 0 <= int(v) <= 100:
                return int(v)

    async def positions(self, mac, model):
        """The pan/tilt positions that the user saved in the Wyze app."""
        async def call(token):
            return await self._post(WEB + "/v2/waypoint/get_list", {"User-Agent": f"Wyze/{VER} (iPhone; iOS 17.7.2; Scale/3.00)"},
                                    {**self._payload(token), "nonce": str(int(time.time() * 1000)), "device_mac": mac, "device_model": model})
        out = []
        for w in ((await self._auth(call)).get("data") or {}).get("waypoint_list") or []:
            p = w.get("coordinate_point") or w
            h, v = (p.get("horizontal"), p.get("vertical")) if isinstance(p, dict) else (str(p).split(",") + [None])[:2]
            try:
                out.append({"name": str(w.get("name") or w.get("waypoint_name") or f"Position {len(out) + 1}")[:40], "horizontal": float(h), "vertical": float(v)})
            except (TypeError, ValueError):
                pass
        return out[:16]

    def _payload(self, token, kind="default"):
        return {"sc": SC, "sv": SV[kind], "app_ver": f"com.hualai.WyzeCam___{VER}", "app_version": VER,
                "app_name": "com.hualai.WyzeCam", "phone_system_type": 1, "ts": int(time.time() * 1000),
                "access_token": token, "phone_id": self.phone}

    async def cameras(self):
        async def call(token):
            return await self._post(APP + "/v2/home_page/get_object_list",
                                    {"User-Agent": f"Wyze/{VER} (iPhone; iOS 17.7.2; Scale/3.00)",
                                     "appversion": VER, "env": "prod"}, self._payload(token))
        d = await self._auth(call)
        out = []
        for x in (d.get("data") or {}).get("device_list", []):
            if x.get("mac") and x.get("product_type") in ("Camera", "Doorbell"):
                p, mac = x.get("device_params") or {}, x["mac"].upper()
                # The local protocol makes its key from `enr` and the MAC as Wyze writes it.
                self.devices[mac] = {"ip": p.get("ip") or "", "uid": p.get("p2p_id") or "", "enr": x.get("enr") or "",
                                     "mac": x["mac"], "dtls": bool(p.get("dtls"))}
                out.append({"mac": mac, "name": x.get("nickname") or mac, "model": x.get("product_model", "")})
        self.listed = time.time()
        return out

    async def device(self, mac):
        """LAN data of one camera. Read again after 5 minutes, because the address can change."""
        if mac not in self.devices or time.time() - self.listed > 300:
            await self.cameras()
        return self.devices.get(mac)

    async def signaling(self, mac, model):
        """Data for go2rtc's Wyze WebRTC source."""
        async def call(token):
            body = json.dumps({"device_list": [{"device_id": mac, "device_model": model, "provider": "webrtc",
                                                "parameters": {"use_trickle": True}}], "nonce": int(time.time() * 1000)},
                              sort_keys=True, separators=(",", ":"))
            return await self._post(CLOUD + "/v4/camera/get_streams",
                                    {"phoneid": self.phone, "User-Agent": f"wyze_ios_{VER}", "appinfo": f"wyze_ios_{VER}",
                                     "appversion": VER, "access_token": token, "authorization": token, "appid": APP_ID,
                                     "env": "prod", "signature2": sign(body, token, APP_SECRET)}, body)
        p = ((await self._auth(call)).get("data") or [{}])[0].get("params") or {}
        url = p.get("signaling_url")
        if not url:
            raise WyzeError(f"Wyze has no WebRTC stream for this camera ({model})")
        return {"result": "ok", "cam": mac, "ClientId": self.phone, "signalingUrl": unquote(url) if "%25" in url else url,
                "servers": [{"urls": i["url"], "username": i.get("username") or "", "credential": i.get("credential") or ""}
                            for i in p.get("ice_servers") or [] if i.get("url")]}

    async def events(self, macs, since_ms):
        async def call(token):
            p = self._payload(token, "events")
            p.update(count=20, order_by=1, begin_time=since_ms, end_time=int(time.time() * 1000) + 60000,
                     device_id_list=macs, event_value_list=[], event_tag_list=[])
            body = json.dumps(p, sort_keys=True, separators=(",", ":"))
            return await self._post(CLOUD + "/v4/device/get_event_list",
                                    {"phoneid": self.phone, "User-Agent": f"wyze_ios_{VER}", "appinfo": f"wyze_ios_{VER}",
                                     "appversion": VER, "access_token": token, "appid": APP_ID, "env": "prod",
                                     "signature2": sign(body, token, APP_SECRET)}, body)
        d = await self._auth(call)
        out = []
        for e in (d.get("data") or {}).get("event_list") or []:
            mac = str(e.get("device_id") or e.get("device_mac") or "").upper()
            ts = int(float(e.get("event_ts") or 0))
            if mac and ts:
                out.append({"id": str(e.get("event_id") or f"{mac}_{ts}"), "mac": mac, "ts": ts, "found": found(e)})
        return out

    async def _web(self, path, payload, info, token):
        body = json.dumps(payload, separators=(",", ":"))
        return await self._post(WEB + path, {
            "appid": WEB_ID, "appinfo": info, "access_token": token, "Authorization": token,
            "requestid": str(time.time() % 100000), "signature2": sign(body, token, WEB_SECRET),
            "User-Agent": "Mozilla/5.0", "Origin": "https://my.wyze.com", "Referer": "https://my.wyze.com/"}, body)

    async def session(self, mac, model):
        """Wake the camera and get the data that is necessary to join its encrypted Agora channel."""
        dev = {"device_id": mac, "device_model": model}

        def now():
            return int(time.time() * 1000)

        async def call(token):
            d = await self._web("/v4/camera/get-streams", {
                "device_list": [{**dev, "provider": "lake", "parameters": {"use_trickle": True}}],
                "nonce": str(now())}, "wyze_web_2.3.1", token)
            s = (d.get("data") or [{}])[0]
            p = s.get("params") or {}
            if s.get("provider") != "lake" or not p.get("channel"):
                raise WyzeError(f"Wyze has no Agora stream for this camera ({model})")
            prop = s.get("property") or {}
            if str(prop.get("iot-device::iot-state", 1)) not in ("1", "True"):
                raise WyzeError("The camera is offline")
            if str(prop.get("iot-device::iot-power", 1)) not in ("1", "True"):
                raise WyzeError("The camera is set to off in the Wyze app")
            uid, user = random.randint(10000, 99999), token_user(token) or self.user
            try:
                await self._web("/v4/device/wakeup", {
                    "nonce": now(), **dev, "params": {"mode": 3, "user_id": user, "rtc_client_uid": uid}},
                    "wyze_web_3.3.5", token)
            except WyzeError as e:
                if e.code == "2001":
                    raise
                log.warning("wakeup call failed for %s: %s", model, e)   # wired cameras may not need it
            c = (await self._web("/v4/wcsa/create-connection", {
                "nonce": now(), **dev, "mode": 3, "uid": uid, "expire_time": 3600, "resolution": 2},
                "wyze_web_3.3.5", token)).get("data") or {}
            if not (c.get("app_id") and c.get("rtc_token")):
                raise WyzeError("Wyze did not give a stream token")
            return {"app_id": c["app_id"], "token": c["rtc_token"], "uid": str(c.get("uid") or uid),
                    "user_id": user, "channel": p["channel"], "mode": int(p.get("encryption_mode") or 7),
                    "key": xxtea_decrypt(p["encryption_key"], token),
                    "salt": xxtea_decrypt(p["encryption_salt"], token)}
        return await self._auth(call)
