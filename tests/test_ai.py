"""UniFi AI path: the real protect-camera-bridge adopts to a fake Protect console. Port 443 must be free to use."""
import asyncio, base64, importlib.util, json, os, shutil, socket, ssl, subprocess, time

import aiohttp
import numpy as np
import pytest
from aiohttp import ClientSession, CookieJar, web

from app.detect import Model, Tracker
from tests.test_e2e import H, MTX, until

NEED = all(importlib.util.find_spec(m) for m in ("unifi", "onnxruntime"))
MODEL, PHOTO = os.environ.get("AI_MODEL", ""), os.environ.get("AI_PHOTO", "")
NVR, CAM = "127.0.0.1", "127.0.0.5"
ZONE = [0, 0, 1000, 0, 1000, 1000, 0, 1000]


@pytest.mark.skipif(not (NEED and MODEL and PHOTO), reason="needs AI_MODEL and AI_PHOTO")
def test_model():
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", PHOTO, "-vf", "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720",
                          "-pix_fmt", "yuv420p", "-frames:v", "1", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    found = Model(MODEL)(raw, 1280, 720)
    assert {f["type"] for f in found} == {"animal", "vehicle"}
    assert all(0 <= v <= 1000 for f in found for v in f["coord"])


def test_tracker():
    t = Tracker()
    box = lambda kind, x: {"type": kind, "confidence": .9, "coord": [x, 400, 100, 200]}
    seen = [t.update([box("vehicle", 100), box("person", 500 + 10 * i)], i / 3) for i in range(20)]
    assert seen[0] == [] and all([b["type"] for b in s] == ["person"] for s in seen[1:])      # the parked car stays hidden
    assert len({b["track_id"] for s in seen for b in s}) == 1
    seen = [t.update([box("vehicle", 100 + 30 * i)], 7 + i / 3) for i in range(8)]
    assert seen[-1] and seen[-1][0]["type"] == "vehicle"


class Console:
    def __init__(self):
        self.msgs, self.flv, self.ws, self.uploads = [], b"", None, []
        self.headers = {}

    async def camera(self, req):
        self.headers, self.start = dict(req.headers), len(self.msgs)
        ws = self.ws = web.WebSocketResponse(protocols=["secure_transfer"])
        await ws.prepare(req)
        async for m in ws:
            d = json.loads(m.data)
            self.msgs.append(d)
            if d["functionName"] == "ubnt_avclient_hello":
                assert d["payload"]["adoptionCode"] == "TOKEN1"
                await self.send("ubnt_avclient_hello", {"controllerVersion": "7.3.70"}, False)
                await self.send("ubnt_avclient_paramAgreement", {})
                await self.send("ChangeSmartMotionSettings", {"enable": True, "zones": {"1": {"coord": ZONE}}})
                await self.send("ChangeSmartDetectSettings", {"zones": {"1": {"coord": ZONE, "objectTypes": ["person"]}}})
                await self.send("ChangeVideoSettings", {"video": {"video1": {"avSerializer": {
                    "destinations": [f"tcp://{NVR}:17550"], "parameters": {"streamName": "s1"}}}}})
        return ws

    async def send(self, fn, payload, answer=True):
        await self.ws.send_str(json.dumps({"from": "UniFiVideo", "to": "ubnt_avclient", "functionName": fn, "messageId": len(self.msgs) + 1000,
                                           "inResponseTo": 0, "payload": payload, "responseExpected": answer}))

    async def upload(self, req):
        self.uploads.append((await req.post())["payload"].file.read())
        return web.Response()

    async def video(self, r, w):
        while b := await r.read(65536):
            self.flv += b[:max(0, 300000 - len(self.flv))]
        w.close()

    def events(self, name, edge=None):
        return [m for m in self.msgs if m["functionName"] == name and edge in (None, m["payload"].get("edgeType"))]


async def adopt(token):
    """What Protect does: find the camera, then give it a token."""
    loop = asyncio.get_running_loop()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind((NVR, 0))
        s.setblocking(False)
        for _ in range(40):
            await loop.sock_sendto(s, b"\x01\x00\x00\x00", (CAM, 10001))
            try:
                reply = await asyncio.wait_for(loop.sock_recv(s, 2048), 0.5)
                break
            except (asyncio.TimeoutError, ConnectionRefusedError):
                await asyncio.sleep(0.2)
    async with ClientSession() as c:
        async with c.post(f"https://{CAM}/api/1.2/manage", json={"mgmt": {"protocol": "wss", "token": token}}, ssl=False) as r:
            assert r.status == 200
    return reply


def low_ports():
    try:
        with socket.socket() as s:
            s.bind((CAM, 443))
        return True
    except OSError:
        return False


@pytest.mark.skipif(not (NEED and MTX and shutil.which("nc") and low_ports()), reason="needs protect-camera-bridge, nc and port 443")
def test_protect(tmp_path, monkeypatch):
    from app import main
    from app.config import Config
    for k, v in (("SHARED", True), ("PORT", 18960), ("RTSP", 18564), ("API", 19967), ("ONVIF", 18970)):
        monkeypatch.setattr(main, k, v)
    pem = str(tmp_path / "c.pem")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=x", "-keyout", pem, "-out", pem + "2"], check=True, capture_output=True)
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(pem + "2", pem)
    asyncio.run(asyncio.wait_for(flow(main, Config(str(tmp_path / "config.json")), ctx, tmp_path), 200))


async def flow(main, cfg, ctx, tmp):
    con = Console()
    fa = web.Application()
    fa.router.add_get("/camera/1.0/ws", con.camera)
    fa.router.add_post("/up", con.upload)
    fr = web.AppRunner(fa)
    await fr.setup()
    await web.TCPSite(fr, NVR, 7442, ssl_context=ctx).start()
    flv = await asyncio.start_server(con.video, NVR, 17550)
    runner = web.AppRunner(main.make_app(cfg))
    await runner.setup()
    await web.TCPSite(runner, NVR, 18960).start()
    try:
        async with ClientSession(cookie_jar=CookieJar(unsafe=True)) as s:
            async def call(m, path, body=None, status=200):
                async with s.request(m, "http://127.0.0.1:18960/api/" + path, json=body, headers=H) as r:
                    d = await r.json()
                    assert r.status == status, (path, d)
                    return d

            async def cam():
                return (await call("GET", "state"))["cameras"][0]

            async def unifi(want):
                return (await cam())["unifi"] == want
            await call("POST", "setup", {"password": "longenough"})
            cid = (await call("POST", "cameras", {"virtual": True, "ip": CAM}))["id"]
            await call("PUT", f"cameras/{cid}", {"protocol": "unifi", "height": 360, "hold": 10, "wake_on_view": False, "auto_motion": 0})
            assert "Protect console" in (await cam())["net_error"]
            await call("PUT", "settings", {"timezone": "UTC", "nvr": NVR})

            # adoption
            await until(lambda: unifi("adopt"), 20, "wait for Adopt")
            reply = await adopt("TOKEN1")
            mac = bytes.fromhex((await cam())["vmac"].replace(":", ""))
            assert mac in reply and b"CV25Z" in reply                          # a camera with pan/tilt
            await until(lambda: unifi("connected"), 20, "connection")
            hello = con.events("ubnt_avclient_hello")[0]["payload"]["features"]
            assert hello["downScaleResolutions"] == [[640, 360]] and "3840" not in json.dumps(hello)
            assert con.headers["camera-mac"] == mac.hex().upper()
            assert oct(os.stat(tmp / "unifi" / cid / "token").st_mode)[-3:] == "600"

            async def video():
                return len(con.flv) > 3000 or None                         # the black picture is very small
            await until(video, 20, "recording stream")
            assert con.flv[:3] == b"FLV"
            kinds, at = set(), 13                                              # the browser player needs video and sound
            while at + 11 < len(con.flv):
                kinds.add(con.flv[at])
                at += 11 + int.from_bytes(con.flv[at + 1:at + 4], "big") + 4 + 16
            assert {8, 9} <= kinds <= {8, 9, 18}

            # motion, then a person
            await call("POST", f"cameras/{cid}/test-motion")

            async def got(name, edge):
                return con.events(name, edge)
            await until(lambda: got("EventSmartMotion", "start"), 5, "motion")
            enter = (await until(lambda: got("EventSmartDetect", "enter"), 10, "person"))[0]["payload"]
            assert enter["objectTypes"] == ["person"] and enter["zonesStatus"]["1"]["status"] == "enter"
            assert (await cam())["status"]["found"] == "person"
            leave = (await until(lambda: got("EventSmartDetect", "leave"), 20, "person leaves"))[0]["payload"]
            snap = leave["smartDetectSnapshots"][0]
            assert snap["smartDetectSnapshotType"] == "person" and leave["smartDetectSnapshotFullFoVWidth"] == 640
            moves = [m["payload"]["descriptors"][0]["coord"][0] for m in con.events("EventSmartDetect", "moving")]
            assert len(moves) > 10 and moves[-1] > moves[0]                    # the box follows the person
            await con.send("GetRequest", {"what": "smartDetectZoneSnapshot", "filename": snap["smartDetectSnapshot"], "uri": f"https://{NVR}:7442/up"})

            async def uploaded():
                return con.uploads
            assert (await until(uploaded, 5, "thumbnail"))[0][:2] == b"\xff\xd8"

            # pan/tilt from Protect
            vc = runner.app["m"].cams[cid]
            x = vc.session.x
            await con.send("ContinuousMove", {"x": 500, "y": 0, "z": 0}, False)
            await asyncio.sleep(0.8)
            await con.send("ContinuousMove", {"x": 0, "y": 0, "z": 0}, False)
            await asyncio.sleep(0.3)
            assert vc.session.x > x and vc.session.v == (0, 0)

            await con.send("ContinuousMove", {"x": -500, "y": 400, "z": 0}, False)             # pan and tilt at the same time
            await asyncio.sleep(0.3)
            assert vc.session.v == (-1, -1)
            await con.send("ContinuousMove", {"x": 0, "y": 0, "z": 0}, False)
            await asyncio.sleep(0.3)
            assert vc.session.v == (0, 0)

            # digital zoom from Protect: a zoom message has no x and y. Motion and AI keep the full picture.
            await con.send("ContinuousMove", {"z": 1000}, False)
            await asyncio.sleep(0.8)
            await con.send("ContinuousMove", {"x": 0, "y": 0, "z": 0}, False)
            await asyncio.sleep(0.3)
            z = vc.out.zoom.scale
            assert 1.3 < z <= 4 and vc.out.slot != vc.out.full
            await asyncio.sleep(0.3)
            assert vc.out.zoom.scale == z and (await cam())["status"]["zoom"] == round(z, 1)
            await con.send("Preset", {"action": "go", "index": -1}, False)

            async def whole():
                return vc.out.zoom.scale == 1
            await until(whole, 5, "home")

            # mouse control: a click turns the motor for a short time, the wheel zooms
            assert hello["zoom"] == {"steps": {"min": 0, "max": 100, "step": 1}, "ratio": 4}
            x = vc.session.x
            await con.send("Center", {"x": 100, "y": 500}, False)

            async def turned():
                return vc.session.x < x and vc.session.v == (0, 0) and vc.pulse.done()
            await until(turned, 5, "click")
            await con.send("Zoom", {"action": "direct", "position": 50, "speed": 1000, "scale": "normalized"}, False)

            async def wheel():
                return vc.out.zoom.scale == 2.5
            await until(wheel, 5, "wheel")

            # presets as Protect uses them: it asks for the position and saves the numbers, then sends them back with "go"
            async def where():
                n = len(con.msgs)
                await con.send("GetCurrentPosition", {"inDegree": True, "inSteps": True})

                async def answer():
                    return [m["payload"]["steps"] for m in con.msgs[n:] if m["functionName"] == "GetCurrentPosition"]
                return (await until(answer, 5, "position"))[0]
            at, x = await where(), vc.session.x
            assert at["pan"] > 0 and at["zoom"] == 50 and (await where()) == at                 # the same place has the same number
            await con.send("Zoom", {"action": "direct", "position": 0, "speed": 1000}, False)
            await con.send("ContinuousMove", {"x": 750, "y": 0, "z": 0}, False)
            await asyncio.sleep(1)
            await con.send("ContinuousMove", {"x": 0, "y": 0, "z": 0}, False)

            async def away():
                return vc.session.x > x and vc.session.v == (0, 0) and vc.out.zoom.scale == 1
            await until(away, 5, "away from the preset")
            far = vc.session.x
            await con.send("Preset", {"action": "config", "items": [{"index": 3, "name": "Gate", "pan": at["pan"], "tilt": 0, "zoom": 50, "focus": 0}]})
            await con.send("Preset", {"action": "go", "index": 3, "speed": 1000, "notifyCommandStatus": {}}, False)

            async def there():
                return vc.out.zoom.scale == 2.5 and vc.pulse.done() and vc.session.v == (0, 0)
            await until(there, 8, "preset")
            assert abs(vc.session.x - x) < 0.25 * (far - x)

            # Home: saved in Protect, then used by Protect, also for a new connection
            home = await where()
            await con.send("Preset", {"action": "config", "items": [{"index": -1, "name": "Home", "pan": home["pan"], "tilt": 0, "zoom": home["zoom"], "focus": 0}]})

            async def saved():
                return cfg.camera(cid)["home"] == home["pan"] and (await cam())["status"]["home"]
            await until(saved, 5, "home from Protect")
            hx = vc.session.x
            await con.send("Zoom", {"action": "direct", "position": 0, "speed": 1000}, False)
            await con.send("ContinuousMove", {"x": 750, "y": 0, "z": 0}, False)
            await asyncio.sleep(1)
            await con.send("ContinuousMove", {"x": 0, "y": 0, "z": 0}, False)
            await until(away, 5, "away from home")
            far = vc.session.x
            await con.send("Preset", {"action": "go", "index": -1, "speed": 1000}, False)
            await until(there, 8, "home")
            assert abs(vc.session.x - hx) < 0.25 * (far - hx)

            # tracking from Protect. A second connection with the same values does not replace a change made in the app.
            follow = {"zones": {}, "enablePTZAutoTracking": {"objectTypes": ["person"], "allowZoom": True, "presetName": "Home"}}
            await con.send("ChangeSmartDetectSettings", follow)

            async def tracks():
                return vc.c["track"] == {"on": True, "zoom": True}
            await until(tracks, 5, "tracking on")
            vc.manual = 0
            vc.motion("wyze")

            async def following():
                return vc.out.zoom.follow and vc.who and vc.out.zoom.scale > 1.05
            await until(following, 20, "tracking")
            await call("PUT", f"cameras/{cid}", {"track": {"on": False}})
            await con.send("ChangeSmartDetectSettings", follow)
            await asyncio.sleep(0.5)
            assert vc.c["track"]["on"] is False
            vc.zoom_to(0)
            vc.walk_at = 0                                    # the person leaves

            async def quiet():
                last = [m["payload"]["edgeType"] for m in con.msgs if m["functionName"] == "EventSmartMotion"][-1:]
                return not vc.flag and last != ["start"]
            await until(quiet, 15, "end of the motion")

            # picture settings from Protect. The same values again do not replace a change made in the app.
            async def image(**want):
                async def ok():
                    return {k: vc.c["image"][k] for k in want} == want
                await until(ok, 5, f"image {want}")
            isp = {"brightness": 50, "contrast": 50, "mirror": 1, "flip": 0, "wdr": 1, "denoise": 50}
            await con.send("ChangeIspSettings", isp)
            await image(mirror=True, flip=False)
            answer = [m for m in con.msgs if m["functionName"] == "ChangeIspSettings"][-1]["payload"]
            assert int(answer["mirror"]) == 1 and answer["brightness"] == 50
            await call("PUT", f"cameras/{cid}", {"image": {"brightness": 70}})
            await con.send("ChangeIspSettings", isp)
            await con.send("ChangeIspSettings", {**isp, "contrast": 60})
            await image(brightness=70, contrast=60, mirror=True)

            # overlay, microphone and time zone from Protect. The answers repeat the values of Protect.
            def answers(fn):
                return [m["payload"] for m in con.msgs if m["functionName"] == fn]
            osd = {"_1": {"enableDate": 1, "enableLogo": 0, "enableStreamerStatsLevel": 1, "tag": "Porch"}, "enableOverlay": 1, "textScale": 60,
                   "newThing": {"password": "hidden1"}}
            await con.send("ChangeOsdSettings", osd)

            async def answered():
                return answers("ChangeOsdSettings")
            got = (await until(answered, 5, "overlay answer"))[-1]
            assert got["_1"] == osd["_1"] and got["textScale"] == 60
            assert {k: v for k, v in vc.c["osd"].items() if k != "place"} == {"name": True, "date": True, "logo": False, "stats": True, "size": 60, "tag": "Porch"}
            assert vc.out.overlay.on
            news = str(runner.app["m"].devs[cid][0].news)
            assert "newThing" in news and "hidden1" not in news and "Porch" not in news
            await call("PUT", f"cameras/{cid}", {"osd": {"date": False}, "privacy": [[0, 0, 100, 100]]})
            await con.send("ChangeOsdSettings", osd)                                # the same again: the change in the app stays
            await con.send("ChangeVideoSettings", {"audio": {"enabled": True, "volume": 40}})
            await con.send("ChangeDeviceSettings", {"name": "Porch", "timezone": "CST6CDT"})

            async def zone():
                return answers("ChangeDeviceSettings")
            assert (await until(zone, 5, "time zone"))[-1]["timezone"] == "CST6CDT"
            assert answers("ChangeVideoSettings")[-1]["audio"]["volume"] == 40 and vc.out.sound.level == 40
            assert vc.c["osd"]["date"] is False and vc.out.slot[vc.out.w - 1] == 16 != vc.out.slot[0]      # the picture is mirrored
            await call("PUT", f"cameras/{cid}", {"osd": {"name": False, "stats": False}, "privacy": []})

            # zones: a new motion zone reaches the app, and a person counts only in the detection zone (right half)
            right = [500, 0, 1000, 0, 1000, 1000, 500, 1000]
            await call("PUT", f"cameras/{cid}", {"image": {"mirror": False}})
            await con.send("ChangeSmartMotionSettings", {"enable": True, "zones": {"4": {"coord": right, "sensitivity": 80}}})
            await con.send("ChangeSmartDetectSettings", {"zones": {"7": {"coord": right, "objectTypes": ["person"]}}})

            async def zones():
                return vc.out.zones == {"4": (((500, 0), (1000, 0), (1000, 1000), (500, 1000)), 80)}
            await until(zones, 8, "motion zones")
            n = len(con.msgs)
            await call("POST", f"cameras/{cid}/test-motion")

            async def seen():
                return [m["payload"] for m in con.msgs[n:] if m["functionName"] == "EventSmartDetect" and m["payload"]["edgeType"] == "enter"]
            enter = (await until(seen, 20, "person in the zone"))[0]
            assert list(enter["zonesStatus"]) == ["7"] and enter["descriptors"][0]["coord"][0] > 470
            assert [m["payload"]["levels"] for m in con.msgs[n:] if m["functionName"] == "EventSmartMotion" and m["payload"]["edgeType"] == "start"] == [{"4": 100}]

            # the AI of Wyze: no position, so it counts for the zone, with no model here
            async def left():
                return [m for m in con.msgs[n:] if m["functionName"] == "EventSmartDetect" and m["payload"]["edgeType"] == "leave"]
            await until(left, 20, "person leaves the zone")
            await call("PUT", f"cameras/{cid}", {"ai_source": "wyze", "mode": "always"})
            n = len(con.msgs)
            await asyncio.sleep(1)
            assert not await seen()
            vc.told["person"] = time.time() + 3
            assert list((await until(seen, 10, "person from Wyze"))[0]["zonesStatus"]) == ["7"]

            # a viewer joins -> the camera wakes
            await call("PUT", f"cameras/{cid}", {"mode": "motion"})
            await call("POST", f"cameras/{cid}/sleep")

            async def state(want):
                return (await cam())["status"]["state"] == want or None
            await until(lambda: state("sleep"), 10, "sleep")
            vc.protect_since -= 60
            await con.send("GetRequest", {"what": "snapshot", "uri": f"https://{NVR}:7442/up"})
            await asyncio.sleep(1)
            assert await state("sleep")
            await con.send("ChangeTalkbackSettings", {"bindPort": 7004})      # the user turned the wake off
            await asyncio.sleep(1)
            assert await state("sleep")
            await call("PUT", f"cameras/{cid}", {"wake_on_view": True})
            await con.send("ChangeTalkbackSettings", {"bindPort": 7004})
            await until(lambda: state("live"), 10, "wake for the viewer")

            # the user pushes Update in Protect: the app keeps the version, also after a restart of the connection
            await con.send("UpdateFirmwareRequest", {"uri": f"https://{NVR}:7444/internal/update/CV25Z/uvc/firmware/5.4.7/AABBCCDDEEFF"}, False)

            async def version():
                return con.headers["camera-firmware"] == "5.4.7" or None
            await until(version, 20, "new firmware version")
            assert json.load(open(tmp / "unifi" / "firmware.json")) == {"CV25Z": "5.4.7"}
            dev = runner.app["m"].devs[cid][0]
            con.headers = {"camera-firmware": ""}
            dev.again()
            await until(version, 20, "the version after a restart")

            # a model that the user selected
            await call("PUT", f"cameras/{cid}", {"unifi_model": "0xa602"})

            async def model():
                return con.headers.get("camera-model") == "0xa602" or None
            await until(model, 20, "the selected model")

            async def dome():
                hello = [m["payload"] for m in con.msgs if m["functionName"] == "ubnt_avclient_hello"][-1]
                return (hello["model"], hello["sysid"], hello["platform"]) == ("UVC G6 Dome", 0xa602, "sav539g")
            await until(dome, 5, "the name of the selected model")

            # light, Home and talk from Protect. The virtual camera has none of these, so watch the calls.
            seen = {"light": [], "go": [], "pcm": []}

            async def light(self, seconds):
                seen["light"].append(seconds)
            with pytest.MonkeyPatch.context() as mp:
                mp.setattr(type(vc), "has_light", True)
                mp.setattr(type(vc), "can_talk", True)
                mp.setattr(type(vc), "light", light)
                mp.setattr(type(vc), "go_to", lambda self, n, wake=True: seen["go"].append(n))
                mp.setattr(vc, "spots", [{}] * 3)
                mp.setattr(type(vc), "speak", lambda self, part: seen["pcm"].append(part))
                await call("PUT", f"cameras/{cid}", {"unifi_model": "auto"})

                async def back():
                    return con.headers.get("camera-model") == "0xa604"
                await until(back, 20, "the automatic model")
                n = con.start                                 # the messages of the new connection only

                async def flags():
                    return [m["payload"]["features"] for m in con.msgs[n:] if m["functionName"] == "ubnt_avclient_paramAgreement"]
                got = (await until(flags, 20, "new connection"))[-1]
                assert got["speaker"] and got["flash"]
                await con.send("TurnOnColorNightVision", {"spotlightDuration": 20}, False)
                await con.send("ChangeIspSettings", {"colorNightVision": 1, "spotlightDuration": 30})

                async def color():
                    back = [m["payload"] for m in con.msgs[n:] if m["functionName"] == "ChangeIspSettings" and m["payload"].get("spotlightDuration") == 30]
                    return cfg.camera(cid)["color"] == {"on": True, "seconds": 30} and back and back[-1]["colorNightVision"] == 1
                await until(color, 8, "color night vision")
                vc.c["home"] = None                           # no home position: the first position from the Wyze app
                await con.send("Preset", {"action": "go", "index": -1}, False)
                await con.send("Preset", {"action": "go", "index": 2}, False)
                await con.send("ChangeTalkbackSettings", {"bindPort": 17004, "typeFmt": "aac"})

                async def ready():
                    return seen["light"] == [20] and seen["go"] == [0, 2] and [m for m in con.msgs[n:] if m["functionName"] == "ChangeTalkbackSettings"]
                await until(ready, 8, "light and positions")
                aac = (await asyncio.to_thread(subprocess.run, ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=1000:duration=1.5:sample_rate=22050", "-ac", "1",
                                                                "-c:a", "aac", "-f", "adts", "-"], capture_output=True, check=True)).stdout
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:
                    while aac:
                        size = (aac[3] & 3) << 11 | aac[4] << 3 | aac[5] >> 5
                        u.sendto(aac[:size], (CAM, 17004))
                        aac = aac[size:]
                        await asyncio.sleep(0.04)

                async def spoken():
                    return seen["pcm"] and seen["pcm"][-1] == ""
                await until(spoken, 10, "end of talk")
                pcm = np.frombuffer(b"".join(base64.b64decode(x) for x in seen["pcm"]), "<i2")
                assert 1.2 < len(pcm) / 16000 < 1.8 and all(len(base64.b64decode(x)) in (0, 1280) for x in seen["pcm"])
                assert abs(np.argmax(np.abs(np.fft.rfft(pcm[8000:16000]))) * 2 - 1000) < 10

            # adopt again: the old identity is gone
            await call("POST", f"cameras/{cid}/readopt")
            await until(lambda: unifi("adopt"), 20, "adopt again")
            await call("DELETE", f"cameras/{cid}")
            assert not (tmp / "unifi" / cid).exists()
    finally:
        await runner.cleanup()
        flv.close()
        await fr.cleanup()


@pytest.mark.skipif(not (NEED and MODEL and PHOTO), reason="needs AI_MODEL and AI_PHOTO")
def test_worker(monkeypatch):
    """The path that real cameras use: picture -> model -> tracker -> message."""
    from types import SimpleNamespace as N
    from app import detect
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", PHOTO, "-vf", "scale=640:360:force_original_aspect_ratio=decrease,pad=960:360",
                          "-pix_fmt", "yuv420p", "-frames:v", "1", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    sent = []
    monkeypatch.setattr(detect, "MODEL", MODEL)
    monkeypatch.setattr(detect, "post", lambda port, path, body: sent.append((path, body)))
    monkeypatch.setattr(detect.Model.__init__, "__defaults__", (MODEL,))
    a = np.frombuffer(raw, np.uint8)
    n = 960 * 360
    out = N(zoom=N(box=lambda b: [1, 2, 3, 4]), full=None, t=0, live=True, w=960, h=360, source=None)
    cam = N(see=lambda b: None, who=None, out=out, c={"track": {"on": False}, "ai_far": True, "ai_confidence": 40, "ai_types": ["animal"], "ai_rate": 1, "ai_model": "tiny", "ai_source": "always"}, active_zones=lambda: [], found=(0, ""))
    w = N(models={}, error="")
    st = [Tracker(), 0, 0, [], time.time() + 99, 0]
    for i in range(5):                                        # the whole picture moves to the right
        planes = [np.roll(p, s, 1) for p, s in ((a[:n].reshape(360, 960), 80 * i), (a[n:n * 5 // 4].reshape(180, 480), 40 * i),
                                                (a[n * 5 // 4:].reshape(180, 480), 40 * i))]
        out.full, out.t = b"".join(p.tobytes() for p in planes), 1000 + i
        detect.Worker._one(w, cam, 1, st)
    assert [p for p, _ in sent] == ["/detections"] * 5 and sent[0][1]["boxes"] == []
    assert sent[-1][1]["frameWallMs"] == 1004000 and {b["type"] for b in sent[-1][1]["boxes"]} == {"animal"}
    out.t += 0.5                                              # too early for 1 check per second
    detect.Worker._one(w, cam, 1, st)
    cam.c["ai_types"], out.t = [], 2000                       # AI off
    detect.Worker._one(w, cam, 1, st)
    assert len(sent) == 5
