"""Virtual camera and go2rtc paths. Real MediaMTX, go2rtc and ffmpeg. Fake Wyze cloud."""
import asyncio, os, shutil, subprocess, sys, time

import pytest
from aiohttp import ClientSession, CookieJar, web

from tests.test_blink import loud
from tests.test_e2e import H, MTX, TOKEN, luma, soap, until

G2R = shutil.which(os.environ.get("GO2RTC", "go2rtc"))
pytestmark = pytest.mark.skipif(not (MTX and G2R), reason="needs mediamtx and go2rtc")
V3, BE1 = "AABBCC000001", "GW_BE1_AABBCC000002"


async def cloud(req):
    d, p = await req.json(), req.path
    req.app["calls"].append(p)
    if p.endswith("/api/user/login"):
        return web.json_response({"access_token": TOKEN})
    data = {}
    if p.endswith("get_object_list"):
        data = {"device_list": [
            {"mac": V3, "nickname": "Porch", "product_model": "WYZE_CAKP2JFUS", "product_type": "Camera", "enr": "ENRSECRET1234567",
             "device_params": {"ip": "127.0.0.1", "p2p_id": "UID45678901234567890", "dtls": 1}},
            {"mac": BE1, "nickname": "Bell", "product_model": "GW_BE1", "product_type": "Doorbell"}]}
    elif p.endswith("get_streams"):
        assert d["device_list"][0]["provider"] == "webrtc" and req.headers["signature2"]
        data = [{"params": {"signaling_url": "ws://127.0.0.1:18913/kvs?a%253Db", "ice_servers": [{"url": "stun:127.0.0.1:1"}]}}]
    return web.json_response({"code": "1", "data": data})


async def kvs(req):
    """Signaling server: shows that go2rtc got the data and sends an offer."""
    ws = web.WebSocketResponse()
    await ws.prepare(req)
    req.app["offers"].append(((await ws.receive_json())["action"], req.query_string))
    return ws


def test_sources(tmp_path, monkeypatch):
    from app import main, sources, wyze
    from app.config import Config
    monkeypatch.setattr(main, "SHARED", True)
    monkeypatch.setattr(main, "PORT", 18910)
    monkeypatch.setattr(main, "RTSP", 18554)
    monkeypatch.setattr(main, "API", 19997)
    monkeypatch.setattr(main, "ONVIF", 18950)
    monkeypatch.setattr(sources, "GO2RTC", G2R)
    for n in ("AUTH", "APP", "CLOUD", "WEB"):
        monkeypatch.setattr(wyze, n, "http://127.0.0.1:18913")
    asyncio.run(asyncio.wait_for(flow(main, sources, Config(str(tmp_path / "config.json"))), 100))


async def flow(main, sources, cfg):
    fa = web.Application()
    fa["calls"], fa["offers"] = [], []
    fa.router.add_get("/kvs", kvs)
    fa.router.add_post("/{t:.*}", cloud)
    fr = web.AppRunner(fa)
    await fr.setup()
    await web.TCPSite(fr, "127.0.0.1", 18913).start()
    runner = web.AppRunner(main.make_app(cfg))
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 18910).start()
    try:
        async with ClientSession(cookie_jar=CookieJar(unsafe=True)) as s:
            async def call(m, path, body=None, status=200):
                async with s.request(m, "http://127.0.0.1:18910/api/" + path, json=body, headers=H) as r:
                    d = await r.json()
                    assert r.status == status, (path, d)
                    return d

            async def cam(cid):
                return next(c for c in (await call("GET", "state"))["cameras"] if c["id"] == cid)

            async def onvif(port, body, svc):
                async with s.post(f"http://127.0.0.1:{port}/onvif/{svc}", data=soap(body, cfg["onvif"]["password"])) as r:
                    return await r.text()

            # ---- virtual camera: no Wyze account
            await call("POST", "setup", {"password": "longenough"})
            v = (await call("POST", "cameras", {"virtual": True}))["id"]
            await call("PUT", f"cameras/{v}", {"hold": 10, "wake_on_view": False, "height": 720, "auto_motion": 0})
            url = f"rtsp://protect:{cfg['onvif']['password']}@127.0.0.1:18554/{v}/main"

            async def state(want):
                return (await cam(v))["status"]["state"] == want
            await until(lambda: ok(cam, v), 15, "stream")
            assert await luma(url) < 17
            sub = (await onvif(18950, "<CreatePullPointSubscription/>", "event_service")).split("/onvif/")[1].split("<")[0]
            await onvif(18950, "<PullMessages/>", sub)
            await call("POST", f"cameras/{v}/test-motion")
            assert 'Name="IsMotion" Value="true"' in await onvif(18950, "<PullMessages><Timeout>PT5S</Timeout></PullMessages>", sub)
            await until(lambda: state("live"), 10, "virtual live")
            assert await luma(url) > 60
            m = runner.app["m"].cams[v]
            x = m.session.x
            await call("POST", f"cameras/{v}/ptz", {"direction": "right"})
            await asyncio.sleep(0.6)
            await call("POST", f"cameras/{v}/ptz", {"direction": "stop"})
            assert m.session.x > x
            for d, good in (("in", lambda: m.out.zoom.scale > 1.2), ("full", lambda: m.out.zoom.scale == 1)):
                await call("POST", f"cameras/{v}/ptz", {"direction": d})
                await asyncio.sleep(0.6)
                await call("POST", f"cameras/{v}/ptz", {"direction": "stop"})
                assert good()
            await call("PUT", f"cameras/{v}", {"sensitivity": 0})
            await call("POST", f"cameras/{v}/sleep")
            assert "PTZConfiguration" in await onvif(18950, "<GetProfiles/>", "media_service")
            m.c["auto_motion"], m.auto_at = 1, 0                        # automatic motion
            await until(lambda: state("live"), 10, "automatic motion")
            m.c["auto_motion"] = 0
            await call("POST", f"cameras/{v}/connect", {"mac": V3}, 502)     # no account yet

            # ---- replace it with a real camera (local path)
            await call("PUT", "account", {"email": "a@b.c", "password": "p", "api_id": "i", "api_key": "k"})
            assert [(d["mac"], d["paths"], d["added"]) for d in await call("GET", "discover")] == [
                (V3, ["local"], False), (BE1, ["webrtc"], False)]
            vmac = (await cam(v))["vmac"]
            await call("POST", f"cameras/{v}/connect", {"mac": V3})
            await call("POST", "cameras", {"mac": V3}, 400)
            c = await cam(v)
            assert (c["kind"], c["vmac"], c["name"]) == ("wyze", vmac, "Porch") and "lan" not in c and "ENRSECRET" not in str(c)
            assert "PTZConfiguration" not in await onvif(18950, "<GetProfiles/>", "media_service")
            real, urls = sources.Go2rtcSession, []

            def spy(u, *a, **k):                                          # the cloud data is good: play a test stream in its place
                urls.append(u)
                return real("exec:ffmpeg -v error -re -f lavfi -i testsrc2=size=640x360:rate=15 -re -f lavfi -i sine=frequency=1000 -c:a aac -c:v libx264 -preset ultrafast "
                            "-tune zerolatency -g 15 -pix_fmt yuv420p -rtsp_transport tcp -f rtsp {output}", *a, **k)
            import app.camera
            app.camera.Go2rtcSession = spy
            await call("PUT", f"cameras/{v}", {"mode": "always", "sound": True})
            await until(lambda: state("live"), 20, "go2rtc video")
            assert await loud(url) > -35      # the sound of the camera
            assert await luma(url) > 60
            assert urls[0].startswith("wyze://127.0.0.1?uid=UID45678901234567890&enr=ENRSECRET1234567&mac=AABBCC000001&") and "dtls=true" in urls[0]
            assert cfg.camera(v)["lan"]["uid"]                          # saved for use with no internet
            app.camera.Go2rtcSession = real

            # a failure shows a clear message, with no key in it
            await call("PUT", f"cameras/{v}", {"source": "SD"})
            err = await until(lambda: error(cam, v), 30, "local error")
            print("local error:", err)
            assert "ENRSECRET" not in err and "UID456" not in err
            await call("DELETE", f"cameras/{v}")

            # ---- WebRTC path: go2rtc gets the signaling data and sends an offer
            b = (await call("POST", "cameras", {"mac": BE1}))["id"]
            assert (await cam(b))["mode"] == "always"

            async def offer():
                return fa["offers"]
            assert (await until(offer, 20, "offer"))[0] == ("SDP_OFFER", "a%3Db")
            async with s.get(f"http://127.0.0.1:18910/internal/signal/{b}/x") as r:
                assert r.status == 404
    finally:
        await runner.cleanup()
        await fr.cleanup()


async def ok(cam, cid):
    return (await cam(cid))["status"]["stream_ok"]


async def error(cam, cid):
    return (await cam(cid))["status"]["error"]
