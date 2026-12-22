"""Blink account: login, camera list, live streams and motion clips. Uses blinkpy (MIT)."""
import asyncio, logging, time
from types import SimpleNamespace

import aiohttp
from blinkpy import api
from blinkpy.auth import Auth, BlinkTwoFARequiredError, LoginError, UnauthorizedError
from blinkpy.blinkpy import Blink as BlinkAPI
from blinkpy.helpers.util import time_to_seconds, to_alphanumeric
from blinkpy.livestream import BlinkLiveStream

from .wyze import WyzeError

log = logging.getLogger("blink")
logging.getLogger("blinkpy").setLevel("CRITICAL")            # its messages can contain account data
KINDS = {"cameras": "default", "owls": "mini", "doorbells": "doorbell"}


class LiveStream(BlinkLiveStream):
    """blinkpy drops each block that does not start with 0x47. This is wrong if a TS packet continues in the next block.

    This version keeps all video data and finds the packets itself. It skips only bytes that are not part of a packet.
    """

    rest, dropped = b"", 0                       # dropped: bytes

    async def _read_packet(self):
        kind, data = await super()._read_packet()
        if kind != 0 or not data:
            return kind, data
        data, out, i = self.rest + data, [], 0
        while len(data) - i >= 188:
            if data[i] == 0x47 and (len(data) - i == 188 or data[i + 188] == 0x47 or data[i + 188:].find(0x47) < 0
                                    or self._sync(data, i)):
                out.append(data[i:i + 188])
                i += 188
            else:
                n = data.find(b"\x47", i + 1)
                n = len(data) if n < 0 else n
                self.dropped += n - i
                i = n
        self.rest = data[i:]
        return kind, b"".join(out)

    @staticmethod
    def _sync(data, i):
        """True if a packet starts at i, and a few extra bytes come before the next one."""
        n = data.find(b"\x47", i + 188, i + 188 + 32)
        return n > 0 and (n + 188 >= len(data) or 0x47 in data[n + 188:n + 188 + 32])


class BlinkError(WyzeError):
    pass


class Blink:
    def __init__(self, conf, save=lambda: None):
        self.conf, self.save = conf, save                     # conf: {"email", "login": tokens}. No password
        self.api = self.http = None
        self.devices, self.syncs, self.listed = {}, [], 0
        self.need_code, self.error = False, ""
        self.lock = asyncio.Lock()

    @property
    def ready(self):
        return bool(self.conf.get("login", {}).get("refresh_token")) and not self.need_code

    async def close(self):
        if self.http:
            await self.http.close()
            self.http = self.api = None

    def _open(self, password=None):
        self.http = self.http or aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))
        self.api = BlinkAPI(session=self.http)
        data = {**self.conf.get("login", {}), "username": self.conf["email"], "password": password or ""}
        self.api.auth = Auth(data, no_prompt=True, session=self.http)

    def _keep(self):
        """Save the tokens, not the password."""
        self.conf["login"] = {k: v for k, v in self.api.auth.login_attributes.items() if k not in ("password", "username")}
        self.api.setup_urls()
        self.save()

    async def login(self, email, password):
        """Returns False if Blink sent a code to the user."""
        self.conf.update(email=email, login={})
        self._open(password)
        try:
            await self.api.auth.startup()
        except BlinkTwoFARequiredError:
            self.need_code = True
            return False
        except (LoginError, aiohttp.ClientError, asyncio.TimeoutError):
            raise BlinkError("Blink login failed. Check the email and password")
        self._keep()
        return True

    async def code(self, code):
        if not self.need_code:
            raise BlinkError("Log in to Blink first")
        try:
            good = await self.api.auth.complete_2fa_login(code)
        except (aiohttp.ClientError, asyncio.TimeoutError):
            good = False
        if not good:
            raise BlinkError("Blink did not accept the code")
        self.need_code = False
        self._keep()

    async def _ready(self):
        """Make sure that the token is good. A password login is never tried here, so the account cannot lock."""
        async with self.lock:
            if not self.ready:
                raise BlinkError("Log in to Blink in Settings")
            if not self.api:
                self._open()
                self.api.setup_urls()
            a = self.api.auth
            if time.time() < (a.expiration_date or 0) - 300:
                return
            try:
                data = await api.oauth_refresh_token(a, a.refresh_token, a.hardware_id)
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                raise BlinkError(f"Cannot reach Blink: {type(e).__name__}")
            if not data:
                raise BlinkError("Blink did not renew the login. If this continues, log in again in Settings")
            await a._process_token_data(data)
            self._keep()

    async def _call(self, fn, *args, **kw):
        await self._ready()
        try:
            r = await fn(self.api, *args, **kw)
        except UnauthorizedError:
            self.api.auth.expiration_date = 0                 # get a new token at the next call
            raise BlinkError("Blink rejected the login token")
        except (aiohttp.ClientError, asyncio.TimeoutError, KeyError, TypeError) as e:
            raise BlinkError(f"Bad reply from Blink: {type(e).__name__}")
        if r is None:
            raise BlinkError("Blink did not answer")
        return r

    async def cameras(self):
        home = await (await self._call(api.request_homescreen, force=True)).json()
        self.devices, self.syncs = {}, home.get("sync_modules") or []
        for group, kind in KINDS.items():
            for x in home.get(group) or []:
                self.devices[f"BLINK_{x['id']}"] = SimpleNamespace(
                    id=str(x["id"]), name=x.get("name") or "Blink", kind=kind, network_id=str(x["network_id"]),
                    serial=x.get("serial") or "", product=x.get("type") or kind)
        self.listed = time.time()
        return [{"mac": k, "name": d.name, "model": d.product} for k, d in self.devices.items()]

    async def stream(self, mac):
        if mac not in self.devices:
            await self.cameras()
        d = self.devices.get(mac)
        if not d:
            raise BlinkError("The camera is not in the Blink account")
        r = await self._call(api.request_camera_liveview, d.network_id, d.id, camera_type=d.kind)
        server = str(r.get("server") or "")
        if not server:
            raise BlinkError(f"Blink gave no stream: {r.get('message') or 'the camera is busy or offline'}")
        if not server.startswith("immis://"):
            raise BlinkError("This camera uses an old Blink stream type that is not supported")
        cam = SimpleNamespace(serial=d.serial, network_id=d.network_id, sync=SimpleNamespace(blink=self.api))
        return LiveStream(cam, r)

    async def events(self, since):
        """Clips in the Blink cloud (subscription). Each clip is one motion event."""
        page = await self._call(api.request_clips, time=since)
        out = []
        for m in page["media"]:
            if "live" in str(m.get("source") or "").lower():   # a saved live view is not motion
                continue
            mac = next((k for k, d in self.devices.items() if d.id == str(m.get("device_id"))
                        or not m.get("device_id") and d.name == m.get("device_name")), None)
            if mac:
                out.append({"id": f"c{m.get('id')}", "mac": mac, "ts": time_to_seconds(m["created_at"])})
        return out

    async def local_events(self):
        """Clips on the USB storage of a Sync Module (no subscription)."""
        out = []
        for s in self.syncs:
            if s.get("local_storage_status") != "active":
                continue
            net, sid = str(s["network_id"]), s["id"]
            req = await self._call(api.request_local_storage_manifest, net, sid)
            r = await self._call(api.get_local_storage_manifest, net, sid, req.get("id"))
            for c in r.get("clips") or []:
                mac = next((k for k, d in self.devices.items() if d.network_id == net
                            and to_alphanumeric(d.name) == c.get("camera_name")), None)
                if mac:
                    out.append({"id": f"l{sid}_{c['id']}", "mac": mac, "ts": time_to_seconds(c["created_at"])})
        return out
