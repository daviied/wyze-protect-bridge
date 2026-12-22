"""Full path with a fake Wyze cloud and a fake Agora receiver. Real MediaMTX, ffmpeg, RTSP and ONVIF."""
import asyncio, base64, hashlib, json, os, shutil, subprocess, sys, time

import pytest
from aiohttp import ClientSession, CookieJar, web

from tests.test_units import xxtea_encrypt

MTX = shutil.which(os.environ.get("MEDIAMTX", "mediamtx"))
pytestmark = pytest.mark.skipif(not (MTX and shutil.which("ffmpeg")), reason="needs mediamtx and ffmpeg")
MAC, H = "AABBCCDDEEFF", {"X-Requested-With": "bridge"}
TOKEN = "h." + base64.urlsafe_b64encode(b'{"user_id":"U1"}').decode().rstrip("=") + ".s"


class FakeWyze:
    def __init__(self):
        self.events, self.calls, self.light = [], [], []

    async def handle(self, req):
        d, p = await req.json(), req.path
        self.calls.append(p)
        if p.endswith("/api/user/login"):
            return web.json_response({"access_token": TOKEN, "refresh_token": "r"} if d["password"] != "" else {})
        if p.endswith("get_object_list"):
            data = {"device_list": [{"mac": MAC, "nickname": "Yard <b>", "product_model": "ME_WCO3", "product_type": "Camera"},
                                    {"mac": "PLUG", "product_type": "Plug"}]}
        elif p.endswith("get_event_list"):
            data = {"event_list": self.events}
        elif p.endswith("get-streams"):
            assert req.headers["signature2"] and d["device_list"][0]["provider"] == "lake"
            data = [{"provider": "lake", "property": {"iot-device::iot-state": 1}, "params": {
                "channel": "ch", "encryption_mode": 7, "encryption_key": xxtea_encrypt("k" * 32, TOKEN),
                "encryption_salt": xxtea_encrypt(base64.b64encode(bytes(32)).decode(), TOKEN)}}]
        elif p.endswith("/action/run_action"):
            assert req.headers["authorization"] == TOKEN and d["targetInfo"] == {"id": MAC, "productModel": "ME_WCO3", "type": "DEVICE"}
            self.light.append((d["capabilities"][0]["name"], d["capabilities"][0]["properties"][0]["value"]))
            data = {}
        elif p.endswith("/get_iot_prop"):
            data = {"capabilities": [{"name": "battery", "properties": {"battery-level": "83"}}]}
        elif p.endswith("/waypoint/get_list"):
            data = {"waypoint_list": [{"name": "Gate", "horizontal": 10, "vertical": 20}, {"coordinate_point": "30,40"}, {"coordinate_point": "bad"}]}
        elif p.endswith("wakeup"):
            assert d["params"]["user_id"] == "U1"
            data = {}
        else:
            data = {"app_id": "A", "rtc_token": "T", "uid": d["uid"]}
        return web.json_response({"code": "1", "data": data})


def soap(body, pw, good=True):
    nonce, created = os.urandom(16), "2026-12-22T00:00:00Z"
    dig = base64.b64encode(hashlib.sha1(nonce + created.encode() + (pw if good else "no").encode()).digest()).decode()
    return (f'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"><s:Header><Security><UsernameToken><Username>protect</Username>'
            f'<Password Type="x#PasswordDigest">{dig}</Password><Nonce>{base64.b64encode(nonce).decode()}</Nonce><Created>{created}</Created>'
            f"</UsernameToken></Security></s:Header><s:Body>{body}</s:Body></s:Envelope>")


async def luma(url):
    """Mean brightness of one picture. Black is 16."""
    p = await asyncio.create_subprocess_exec("ffmpeg", "-v", "error", "-rtsp_transport", "tcp", "-i", url, "-frames:v", "1", "-f", "rawvideo",
                                             "-pix_fmt", "gray", "-", stdout=subprocess.PIPE)
    out, _ = await asyncio.wait_for(p.communicate(), 20)
    return sum(out) / len(out)


async def until(fn, seconds, what):
    end = time.time() + seconds
    while time.time() < end:
        r = await fn()
        if r:
            return r
        await asyncio.sleep(0.4)
    raise AssertionError("timeout: " + what)


def test_all(tmp_path, monkeypatch):
    log = tmp_path / "ptz.log"
    monkeypatch.setenv("FAKE_LOG", str(log))
    from app import camera, main, video, wyze
    monkeypatch.setattr(video, "RECEIVER", [sys.executable, "tests/fake_receiver.py"])
    monkeypatch.setattr(main, "SHARED", True)
    from app.config import Config
    asyncio.run(asyncio.wait_for(flow(main, wyze, camera, Config(str(tmp_path / "config.json")), log, monkeypatch), 110))


async def flow(main, wyze, camera, cfg, log, mp):
    fake = FakeWyze()
    fa = web.Application()
    fa.router.add_post("/{t:.*}", fake.handle)
    fr = web.AppRunner(fa)
    await fr.setup()
    await web.TCPSite(fr, "127.0.0.1", 18901).start()
    for n in ("AUTH", "APP", "CLOUD", "WEB", "DEVICE"):
        mp.setattr(wyze, n, "http://127.0.0.1:18901")
    mp.setattr(main, "EXTRAS", [1, 2])
    runner = web.AppRunner(main.make_app(cfg))
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 18900).start()
    api = "http://127.0.0.1:18900/api/"
    try:
        async with ClientSession(cookie_jar=CookieJar(unsafe=True)) as s:
            async def call(m, path, body=None, status=200, headers=H):
                async with s.request(m, api + path, json=body, headers=headers) as r:
                    d = await r.json()
                    assert r.status == status, (path, r.status, d)
                    return d

            async def status():
                return (await call("GET", "state"))["cameras"][0]["status"]

            # access control
            assert (await call("GET", "state")) == {"setup": True, "login": False}
            await call("GET", "discover", status=401)
            await call("POST", "setup", {"password": "longenough"}, 400, {})
            await call("POST", "setup", {"password": "longenough"})
            await call("POST", "setup", {"password": "longenough"}, 400)
            await call("POST", "login", {"password": "bad"}, 403)

            await call("PUT", "account", {"email": "a@b.c", "password": "p", "api_id": "i", "api_key": "k"})
            st = await call("GET", "state")
            assert st["account"]["ready"] and "p" not in st["account"].values()
            assert [c["mac"] for c in await call("GET", "discover")] == [MAC]
            cid = (await call("POST", "cameras", {"mac": MAC}))["id"]
            await call("PUT", f"cameras/{cid}", {"hold": 10, "sensitivity": 0, "wake_on_view": False, "height": 720})
            pw = cfg["onvif"]["password"]
            url = f"rtsp://protect:{pw}@127.0.0.1:8554/{cid}/"

            async def ok():
                return (await status())["stream_ok"]
            await until(ok, 15, "stream")
            assert await luma(url + "main") < 17 and await luma(url + "sub") < 17      # asleep = black
            assert not any("wakeup" in c for c in fake.calls)                          # and the camera is not disturbed

            # ONVIF
            async def onvif(body, svc="media_service", good=True, status=200):
                async with s.post(f"http://127.0.0.1:8081/onvif/{svc}", data=soap(body, pw, good)) as r:
                    t = await r.text()
                    assert r.status == status, t
                    return t
            await onvif("<GetProfiles/>", good=False, status=400)
            assert "<tt:Width>1280</tt:Width>" in await onvif("<GetProfiles/>")
            assert f"/{cid}/sub" in await onvif("<GetStreamUri><ProfileToken>sub</ProfileToken></GetStreamUri>")
            snap = (await onvif("<GetSnapshotUri/>")).split("<tt:Uri>")[1].split("<")[0]
            async with s.get(snap) as r:
                assert r.status == 200 and (await r.read())[:2] == b"\xff\xd8"
            sub = (await onvif("<CreatePullPointSubscription/>", "event_service")).split("/onvif/")[1].split("<")[0]
            assert 'Name="IsMotion" Value="false"' in await onvif("<PullMessages/>", sub)

            # Wyze motion event -> motion flag in Protect and live video
            pull = asyncio.create_task(onvif("<PullMessages><Timeout>PT15S</Timeout></PullMessages>", sub))
            fake.events.append({"event_id": "e1", "device_id": MAC, "event_ts": int(time.time() * 1000)})
            t0 = time.time()
            assert 'Name="IsMotion" Value="true"' in await pull

            async def is_live():
                return (await status())["state"] == "live"
            await until(is_live, 15, "live")
            print(f"event to live: {time.time() - t0:.1f}s")
            assert await luma(url + "main") > 60 and "/v4/device/wakeup" in fake.calls

            # PTZ from the app and from Protect
            await call("POST", f"cameras/{cid}/ptz", {"direction": "left"})
            await onvif('<ContinuousMove><Velocity><PanTilt x="0" y="1"/></Velocity></ContinuousMove>', "ptz_service")
            await onvif("<Stop/>", "ptz_service")
            await asyncio.sleep(0.5)
            sent = [json.loads(x) for x in log.read_text().splitlines()]
            assert [(x["action"], x["params"].get("direction")) for x in sent] == [
                ("camera-position::move-position", "left"), ("camera-position::move-position", "up"), ("camera-position::stop-move-position", None)]

            # back to black when motion stops
            await call("POST", f"cameras/{cid}/sleep")

            async def asleep():
                return (await status())["state"] == "sleep"
            await until(asleep, 15, "sleep")
            assert await luma(url + "main") < 17

            # a live view opens -> the camera wakes. PTZ during sleep is sent after the wake.
            await call("PUT", f"cameras/{cid}", {"wake_on_view": True})
            log.write_text("")
            viewer = await asyncio.create_subprocess_exec("ffmpeg", "-v", "quiet", "-rtsp_transport", "tcp", "-i", url + "main", "-f", "null", "-")
            await until(is_live, 15, "live view wake")
            viewer.kill()
            await viewer.wait()
            await until(asleep, 15, "sleep after view")
            await call("POST", f"cameras/{cid}/ptz", {"direction": "down"})
            await until(is_live, 15, "ptz wake")
            await asyncio.sleep(1)
            assert '"down"' in log.read_text()

            # battery, saved positions, and a light that turns off by itself
            async def extras():
                st = await status()
                return st["battery"] == 83 and st["spots"] == ["Gate", "Position 2"]
            await until(extras, 10, "battery and positions")
            await call("POST", f"cameras/{cid}/position", {"n": 1})
            await call("POST", f"cameras/{cid}/position", {"n": 2}, 400)
            await call("POST", f"cameras/{cid}/light", {"seconds": 1})
            assert (await status())["lit"] and fake.light == [("spotlight", "1")]

            async def dark():
                return fake.light == [("spotlight", "1"), ("spotlight", "0")] and not (await status())["lit"]
            await until(dark, 5, "light off")
            assert '"set-position"' not in log.read_text() and '"camera-position::set-position", "params": {"horizontal": 30.0, "vertical": 40.0}' in log.read_text()

            # session change-over has no black gap
            mp.setattr(camera, "ROTATE", 0)
            cam = runner.app["m"].cams[cid]
            old = cam.session
            for _ in range(60):
                await asyncio.sleep(0.1)
                assert cam.out.live
                if cam.session is not old:
                    break
            assert cam.session is not old
            mp.setattr(camera, "ROTATE", 3000)

            # quality change
            await call("PUT", f"cameras/{cid}", {"height": 360, "fps": 10, "mode": "always", "sound": True})
            await until(ok, 15, "stream after quality change")
            p = await asyncio.create_subprocess_exec("ffprobe", "-v", "error", "-rtsp_transport", "tcp", "-show_entries", "stream=width,height,codec_name", "-select_streams", "v",
                                                     "-of", "csv=p=0", url + "main", stdout=subprocess.PIPE)
            assert (await p.communicate())[0].decode().strip() == "h264,640,360"
            await until(is_live, 20, "always live")
            from tests.test_blink import loud
            assert await loud(url + "main") > -35                                      # the sound of the camera
            await call("DELETE", f"cameras/{cid}")
    finally:
        await runner.cleanup()
        await fr.cleanup()
