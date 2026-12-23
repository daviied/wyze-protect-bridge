"""Shows the light of a camera to Protect as its own device, a UP FloodLight. Protect can link it to the camera.

Connection and adoption are done by protect-camera-bridge (MIT). The rules for motion and darkness are here: a real floodlight
gets the motion of the linked camera from Protect, and decides itself what to do.
"""
import asyncio, errno, logging, os, shutil, ssl, time
from types import SimpleNamespace

from .wyze import WyzeError

log = logging.getLogger("lamp")
PORT = 7442
FOUND = 5                                                     # seconds of light for "Locate"


class Rules:
    """What the light must do. `cause` = why it is on: user, mode, motion, or "" (off, or turned on in the app)."""

    def __init__(self, cam):
        self.cam, self.mode, self.hold, self.cause = cam, "", 15, ""

    async def turn(self, cause, seconds=None):
        old, self.cause = self.cause, cause
        try:
            await self.cam.light(seconds)
        except (WyzeError, ValueError):
            self.cause = old
            raise

    async def settings(self, d):
        if "isLedForceOn" in d:                               # the user, or the schedule of Protect
            return await self.turn("user", (d.get("ledDuration") or 0) / 1000 or None) if d["isLedForceOn"] else await self.turn("", 0)
        if "mode" not in d:
            return
        mode, self.hold = d["mode"], max(1, (d.get("pirDuration") or 15000) / 1000)
        if mode == "ledOn" and self.mode != "ledOn":
            await self.turn("mode")
        elif (self.cause == "mode" and mode != "ledOn") or (self.cause == "motion" and mode not in ("auto", "autoNight")):
            await self.turn("", 0)
        self.mode = mode                                      # after the command: if it fails, the next message tries again

    async def motion(self, on):
        """The linked camera sees motion. autoDay = only when dark, and it is not dark."""
        if on and self.mode in ("auto", "autoNight") and not self.cam.light_off:
            await self.turn("motion")
        elif self.cause == "motion":
            await self.cam.light(None if on else self.hold, send=False)

    def changed(self, on):
        if not on:
            self.cause = ""


class Lamp:
    def __init__(self, cam, host, nvr, folder, cert, ready, net=None):
        self.cam, self.host, self.nvr, self.folder, self.cert, self.ready = cam, host, nvr, os.path.abspath(folder), cert, ready
        self.net, self.at, self.who = net, "", None             # at: the address of the light
        self.state, self.task, self.light, self.again, self.rules = "wait", None, None, False, Rules(cam)

    def start(self):
        self.task = asyncio.create_task(self._run())

    async def stop(self):
        self.cam.lamp = None
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self.rules.cause and self.cam.light_off:           # Protect cannot turn it off now
            await self.cam.light(1, send=False)
        await self._leave()

    async def _leave(self):
        self.at, self.light = "", None
        if self.who:
            await self.net.down(self.who)
            self.who = None

    async def _again(self):
        await self.stop()
        self.start()

    async def _address(self):
        """The address of the camera, or one of its own. The MAC comes from the certificate, as in protect-camera-bridge."""
        from pathlib import Path
        from ipaddress import IPv4Address
        from unifi.floodlight import create_if_missing, fingerprint
        c, pem = self.cam.c, Path(self.folder, "light.pem")
        if self.who and not pem.exists():                     # removed from Protect: a new light with a new MAC
            await self._leave()
        if self.at:
            return
        if not (self.net and c["lamp_own"]):
            self.at = self.host
            return
        create_if_missing(pem, IPv4Address(self.host), common_name="Protect Floodlight Proxy")
        mac = "02" + fingerprint(pem)[:10]
        who = {"vmac": ":".join(mac[i:i + 2] for i in range(0, 12, 2)), "name": c["name"] + " light"}
        self.at, _ = await self.net.up(who, c["lamp_ip"], lambda ip: asyncio.create_task(self._again()))
        self.who = who

    def forget(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def _pin(self):
        """Protect has its own certificate. Keep the first one and accept only that."""
        path = f"{self.folder}/protect.crt"
        if not os.path.exists(path):
            text = ssl.get_server_certificate((self.nvr, PORT), timeout=5)
            with open(path, "w") as f:
                f.write(text)
        return path

    async def _make(self):
        from unifi.floodlight import Floodlight               # only here: the app also works without UniFi AI
        from pathlib import Path
        os.makedirs(self.folder, mode=0o700, exist_ok=True)
        await self._address()
        c = self.cam.c
        light = Floodlight(SimpleNamespace(host=self.nvr, ip=self.at, mac=c["vmac"], name=c["name"][:28], cert=self.cert), cert=f"{self.folder}/light.pem",
                           state_dir=Path(self.folder), controller_cert=await asyncio.to_thread(self._pin), click_to_adopt=True)
        light.tls.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        light.serve = self._serve
        light.started = time.monotonic()
        light.report(bool(self.cam.light_off))
        return light

    def _changed(self, on):
        self.rules.changed(on)
        if self.light:
            self.light.report(on)

    async def _run(self):
        self.rules = Rules(self.cam)
        self.cam.lamp = self._changed
        while not self.ready():                               # first the camera: both use the same address for the adoption
            await asyncio.sleep(1)
        import websockets
        while True:
            wait = 5
            try:
                if not self.light:
                    self.light = await self._make()
                self.state = "adopt" if self.light.discovery and not self.light.adoption_token else "connecting"
                self.again = False
                await self.light.connect(None)
                wait = 1 if self.again else 5
            except websockets.InvalidStatusCode as e:
                if self.light.adoption_token:                 # an old token: wait for a new adoption
                    self.light.adoption_token = None
                    log.warning("%s: Protect refused the adoption of the light (%s)", self.cam.c["name"], e.status_code)
                elif e.status_code == 403:
                    self.state, wait = "rejected", 60
            except ssl.SSLCertVerificationError:
                self.state, wait = "changed", 60
            except RuntimeError as e:                         # no address
                log.warning("%s: light: %s", self.cam.c["name"], e)
                self.state, wait = "noip", 30
            except (OSError, asyncio.TimeoutError, websockets.WebSocketException) as e:
                log.warning("%s: light: no connection to Protect (%s)", self.cam.c["name"], getattr(e, "strerror", None) or type(e).__name__)
                self.state = "busy" if getattr(e, "errno", 0) == errno.EADDRINUSE else "connecting"
            except Exception:
                log.exception("%s: light", self.cam.c["name"])
                wait = 30
            if self.state == "connected":
                self.state = "connecting"
            await asyncio.sleep(wait)

    async def _scene(self, ws):
        """Tell Protect if it is dark, for the option "when dark"."""
        from unifi.floodlight import packet
        old = None
        while True:
            day = not self.cam.dark()
            if day != old:
                old = day
                await ws.send(packet({"type": "event", "name": "sceneEvent"}, {"scene": "day" if day else "night"}))
            await asyncio.sleep(60)

    async def _serve(self, ws, _):
        from unifi.floodlight import messages, packet
        self.state = "connected"
        self.light.changed.set()                              # report the state again
        jobs = [asyncio.create_task(self.light.events(ws)), asyncio.create_task(self._scene(ws))]
        try:
            async for head, body in messages(ws):
                body = body if isinstance(body, dict) else {}
                kind, action, reply, error, end, reset = head.get("type"), head.get("action"), {}, "", False, False
                try:
                    if kind == "event" and head.get("name") == "motionEvent":
                        await self.rules.motion(body.get("motion") == "start")
                    elif action == "changeLightSettings":
                        await self.rules.settings(body)
                    elif action == "locate":
                        if not self.cam.light_off:
                            await self.cam.light(FOUND)
                    elif action == "updateFirmware":
                        end = self.light.update_firmware(body)
                    elif action == "getInfo":
                        reply = {"version": self.light.version, "uptime": int(time.monotonic() - self.light.started), "featureFlags": {}}
                    elif action == "reboot":
                        end = True
                    elif action == "factoryReset":            # the user removed the light from Protect
                        end = reset = True
                    elif action not in ("networkStatus", "setInfo"):
                        error = "Not supported"
                except (WyzeError, ValueError, OSError) as e:
                    error = str(e) or type(e).__name__
                    log.warning("%s: light: %s: %s", self.cam.c["name"], action or head.get("name"), error)
                if kind == "request":
                    await ws.send(packet({"id": head["id"], "type": "response", "errorCode": int(bool(error)), "error": error}, reply))
                if reset:
                    if self.rules.cause:
                        await self.cam.light(1, send=False)   # turn it off
                    self.light, self.rules.mode = None, ""
                    self.forget()
                if end:
                    self.again = True
                    return
        finally:
            if self.rules.cause == "motion":                  # the end of the motion cannot arrive now
                await self.cam.light(self.rules.hold, send=False)
            for j in jobs:
                j.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
