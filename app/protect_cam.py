"""Child process: shows one camera to Protect as a UniFi camera, with AI events.

All protocol work is done by protect-camera-bridge (MIT): https://github.com/smitty078/protect-camera-bridge
"""
import aiohttp
import unifi.main
from unifi.cams.rtsp import RTSPCam

from .look import NEUTRAL


class BridgeCam(RTSPCam):
    http = None

    @classmethod
    def add_parser(cls, parser):
        super().add_parser(parser)
        parser.add_argument("--control-url", required=True)
        parser.add_argument("--image-url", required=True)

    async def get_feature_flags(self):
        """The bridge always reports 4K. Report the size of the video that this camera sends."""
        flags = await super().get_feature_flags()
        flags.update(maxScaleDownLevel=0, downScaleResolutions=[[self.args.hi_width, self.args.hi_height]])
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
                keep.append({**b, "zones": zones} if zones else b)
        await super()._on_ai_boxes(keep, **kw)

    async def _tell(self, url, body):
        self.http = self.http or aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5))
        try:
            async with self.http.post(url, json=body) as r:
                if r.status != 200:
                    self.logger.warning("The app refused %s", sorted(body))
        except (aiohttp.ClientError, TimeoutError) as e:
            self.logger.warning("The app did not answer: %s", type(e).__name__)

    async def continuous_move(self, x, y, z):
        await self._tell(self.args.control_url, {"x": x, "y": y})

    image = None

    async def change_video_settings(self, options):
        """Protect's picture settings. The app applies them."""
        new = {k: options[k] for k in NEUTRAL if options.get(k) is not None}
        self.image = {**(self.image or {}), **new}
        if new:
            await self._tell(self.args.image_url, new)

    async def get_video_settings(self):
        return dict(self.image or {})                       # repeat the values, so the sliders in Protect stay

    async def ptz_position(self):
        if not self.args.ptz:
            return None
        zero = {"pan": 0, "tilt": 0, "zoom": 0}             # Wyze gives no position
        return {"inDegree": True, "inSteps": True, "degrees": dict(zero), "steps": {**zero, "focus": 0}}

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
