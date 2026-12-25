"""Child process: shows one camera to Protect as a UniFi camera, with AI events.

All protocol work is done by protect-camera-bridge (MIT): https://github.com/smitty078/protect-camera-bridge
"""
import asyncio, json, re

import aiohttp
import unifi.main
from unifi.cams.rtsp import RTSPCam

from .look import NEUTRAL
from .osd import from_protect

KNOWN = {"ubnt_avclient_time", "ubnt_avclient_hello", "ubnt_avclient_paramAgreement", "ResetIspSettings", "ChangeVideoSettings", "ChangeDeviceSettings",
         "NetworkStatus", "AnalyticsTest", "ChangeIspSettings", "GetRequest", "UpdateUsernamePassword", "ChangeSmartDetectSettings",
         "ChangeSmartMotionSettings", "UpdateFirmwareRequest", "Reboot", "ContinuousMove", "Center", "Zoom", "GetCurrentPosition"}


def outline(v, name=""):
    """The names and simple values of a message. No long texts and no secrets, because it goes to the log."""
    if isinstance(v, dict):
        return {k: outline(x, k) for k, x in v.items()}
    if isinstance(v, list):
        return [outline(x, name) for x in v[:4]] + ["..."] * (len(v) > 4)
    if isinstance(v, str) and (len(v) > 24 or re.search("pass|token|key|secret|user|tag|name|mac", name, re.I)):
        return "(text)"
    return v


class BridgeCam(RTSPCam):
    http = None

    @classmethod
    def add_parser(cls, parser):
        super().add_parser(parser)
        parser.add_argument("--control-url", required=True)
        parser.add_argument("--set-url", required=True)
        parser.add_argument("--restart-url", required=True)
        parser.add_argument("--zoom-ratio", type=int, default=0)
        parser.add_argument("--spotlight", action="store_true")
        parser.add_argument("--light-url", default="")
        parser.add_argument("--talk-port", type=int, default=0)

    async def get_feature_flags(self):
        """The bridge always reports 4K. Report the size of the video that this camera sends."""
        flags = await super().get_feature_flags()
        flags.update(maxScaleDownLevel=0, downScaleResolutions=[[self.args.hi_width, self.args.hi_height]])
        if self.args.zoom_ratio:                                    # the range of the zoom slider and the mouse wheel
            flags["zoom"] = {"steps": {"min": 0, "max": 100, "step": 1}, "ratio": self.args.zoom_ratio}
        return flags

    async def _on_ai_boxes(self, boxes, **kw):
        """Obey the detection types and zones that the user set in Protect."""
        keep = []
        for b in boxes:
            x, y, w, h = b["coord"]
            zones = self.smart_zones_containing(b["type"], x + w / 2, y + h)      # the point on the ground
            if b["coord"] == [0, 0, 1000, 1000]:                                  # no position (AI of Wyze): all zones for this type
                zones = [z for z, v in (self.smart_detect_zones or {}).items() if v["object_types"] is None or b["type"] in v["object_types"]] or None
            allowed = self.smart_detect_enabled is None or b["type"] in self.smart_detect_enabled
            if allowed and zones != []:
                keep.append({**b, "coord": b.get("shown", b["coord"]), **({"zones": zones} if zones else {})})
        await super()._on_ai_boxes(keep, **kw)

    async def _tell(self, url, body):
        self.http = self.http or aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5))
        try:
            async with self.http.post(url, json=body) as r:
                if r.status == 200:
                    return await r.json()
                self.logger.warning("The app refused %s", sorted(body))
        except (aiohttp.ClientError, TimeoutError) as e:
            self.logger.warning("The app did not answer: %s", type(e).__name__)

    async def continuous_move(self, x, y, z):
        await self._tell(self.args.control_url, {"x": x or 0, "y": y or 0, "z": z or 0})

    image = None

    async def change_video_settings(self, options):
        """Protect's picture settings. The app applies them."""
        new = {k: options[k] for k in NEUTRAL if options.get(k) is not None}
        color = {k: options[p] for p, k in (("colorNightVision", "on"), ("spotlightDuration", "seconds")) if options.get(p) is not None} if self.args.spotlight else {}
        self.image = {**(self.image or {}), **new, **({k: options[k] for k in ("colorNightVision", "spotlightDuration") if options.get(k) is not None} if color else {})}
        if new:
            await self._tell(self.args.set_url.format("image"), new)
        if color:
            await self._tell(self.args.set_url.format("color"), color)

    async def get_video_settings(self):
        return dict(self.image or {})                       # repeat the values, so the sliders in Protect stay

    async def process(self, msg):
        m = json.loads(msg)
        if m["functionName"] not in KNOWN:
            self.logger.info("New from Protect: %s %s", m["functionName"], json.dumps(outline(m.get("payload")))[:1500])
        p = m.get("payload") or {}
        if m["functionName"] == "Center" and None not in (p.get("x"), p.get("y")):          # a click on the picture
            await self._tell(self.args.control_url, {"center": [p["x"], p["y"]]})
        if m["functionName"] == "Zoom" and p.get("position") is not None:                   # the mouse wheel or the slider
            await self._tell(self.args.control_url, {"zoom": p["position"]})
        if m["functionName"] == "ChangeSmartDetectSettings" and isinstance(t := p.get("enablePTZAutoTracking"), dict):
            await self._tell(self.args.set_url.format("track"), {"on": "person" in (t.get("objectTypes") or []), "zoom": bool(t.get("allowZoom", True))})
        return await super().process(msg)

    def _answer(self, msg, base):
        """Real cameras answer with the values that they got. Fixed answers make Protect show the wrong values."""
        new = msg.get("payload") or {}
        base["payload"] = {**base["payload"], **{k: v for k, v in new.items() if v is not None}}
        return base

    async def process_osd_settings(self, msg):
        if new := from_protect(msg.get("payload") or {}):
            await self._tell(self.args.set_url.format("osd"), new)
        return self._answer(msg, await super().process_osd_settings(msg))

    async def process_device_settings(self, msg):
        return self._answer(msg, await super().process_device_settings(msg))

    async def process_sound_led_settings(self, msg):
        return self._answer(msg, await super().process_sound_led_settings(msg))

    mic = None

    async def process_video_settings(self, msg):
        audio = (msg.get("payload") or {}).get("audio") or {}
        new = {k: audio[p] for p, k in (("enabled", "on"), ("volume", "level")) if audio.get(p) is not None}
        if new:
            self.mic = {**(self.mic or {}), **new}
            await self._tell(self.args.set_url.format("mic"), new)
        res = await super().process_video_settings(msg)
        for p, k in (("enabled", "on"), ("volume", "level")):
            if k in (self.mic or {}):
                res["payload"]["audio"][p] = self.mic[k]
        return res

    async def reboot_camera(self):
        await self._tell(self.args.restart_url, {})

    async def spotlight(self, duration_s):
        if self.args.light_url:
            await self._tell(self.args.light_url, {"seconds": duration_s or 30})

    places = {}

    async def ptz_preset(self, payload):
        """Protect first sends the numbers of the preset, then "go"."""
        items = [i for i in (payload.get("items") or [payload.get("item")]) if isinstance(i, dict)]
        self.places = {**self.places, **{i["index"]: i.get("pan") for i in items if "index" in i}}
        item = (items or [{}])[0]
        n, action = payload.get("index", item.get("index")), str(payload.get("action", "")).lower()
        if any(i.get("index") == -1 and i.get("pan") is not None for i in items):               # the user saved Home in Protect
            await self._tell(self.args.control_url, {"new_home": self.places[-1]})
        elif action in ("set", "save") and (n == -1 or payload.get("function") == "Home"):       # no numbers: the view of now
            return await self._tell(self.args.control_url, {"new_home": None})
        if (payload.get("function") == "Home" and action in ("", "go")) or (action == "go" and isinstance(n, int)):
            home = payload.get("function") == "Home" or n < 0                      # -1 = Home in Protect
            await self._tell(self.args.control_url, {"spot": 0 if home else n, "home": home, "place": self.places.get(-1 if home else n)})

    talk = None

    async def _start_talkback_listener(self, port):
        """Send the voice to the app. Each camera has its own address, so all can use the same port."""
        if self.talk or not self.args.talk_port:
            return
        loop, to = asyncio.get_running_loop(), ("127.0.0.1", self.args.talk_port)
        out, _ = await loop.create_datagram_endpoint(asyncio.DatagramProtocol, local_addr=("127.0.0.1", 0))

        class In(asyncio.DatagramProtocol):
            def datagram_received(self, data, addr):
                out.sendto(data, to)
        try:
            self.talk, _ = await loop.create_datagram_endpoint(In, local_addr=(self.args.ip, port))
        except OSError as e:
            out.close()
            self.logger.warning("Talk is not possible: %s", e)

    async def ptz_position(self):
        if not self.args.ptz:
            return None
        d = await self._tell(self.args.control_url, {"where": 1}) or {}
        at = {"pan": d.get("place", 0), "tilt": 0, "zoom": d.get("zoom", 0)}     # "pan" = the number of the place in the app
        return {"inDegree": True, "inSteps": True, "degrees": dict(at), "steps": {**at, "focus": 0}}

    async def _close_camera_controls(self):
        if self.http:
            await self.http.close()
            self.http = None


def add_input(parser):
    p = parser.add_subparsers(dest="impl", required=True).add_parser("bridge")
    BridgeCam.add_parser(p)
    p.set_defaults(camera_input=BridgeCam)


if __name__ == "__main__":
    unifi.main.add_input_parsers = add_input
    unifi.main.main()
