"""Blink: login with a code, live video through the real blinkpy stream client, motion clips. Fake Blink servers."""
import asyncio, json, os, shutil, ssl, subprocess, time

import pytest
from aiohttp import ClientSession, CookieJar, web

from tests.test_e2e import H, MTX, luma, until

pytestmark = pytest.mark.skipif(not (MTX and shutil.which("openssl")), reason="needs mediamtx and openssl")
CLIPS, DONE, HEADERS = [], [], []


async def rest(req):
    assert req.headers["Authorization"] == "Bearer T"
    p = req.path
    if p.endswith("/homescreen"):
        return web.json_response({"cameras": [{"id": 7, "name": "Shed", "network_id": 3, "type": "catalina", "serial": "G8T1"}],
                                  "owls": [{"id": 8, "name": "Hall", "network_id": 3, "type": "owl", "serial": "M1"}],
                                  "sync_modules": [{"id": 5, "network_id": 3, "local_storage_status": "active"}]})
    if p.endswith("/liveview"):
        return web.json_response({"server": "immis://127.0.0.1:18933/CONN__IMDS_x?client_id=22", "command_id": 11, "id": 11, "network_id": 3,
                                  "liveview_token": "LVTOKEN", "polling_interval": 1})
    if p.endswith("/done/"):
        DONE.append(p)
        return web.json_response({})
    if "/command/" in p:
        return web.json_response({"status_code": 908, "complete": True, "commands": [{"id": 11, "state_condition": "running"}]})
    if p.endswith("/media"):
        return web.json_response({"media": CLIPS, "pagination_key": None})
    return web.json_response({"id": 1, "clips": []})


async def immi(r, w):
    HEADERS.append(await r.readexactly(122))
    p = await asyncio.create_subprocess_exec("ffmpeg", "-v", "error", "-re", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=15", "-c:v", "libx264",
                                             "-preset", "ultrafast", "-tune", "zerolatency", "-g", "15", "-pix_fmt", "yuv420p", "-f", "mpegts", "-",
                                             stdout=subprocess.PIPE)
    try:
        while True:
            b = await p.stdout.readexactly(188 * 7)
            w.write(b"\0" + bytes(4) + len(b).to_bytes(4, "big") + b)
            await w.drain()
    except (OSError, asyncio.IncompleteReadError):
        pass
    finally:
        if p.returncode is None:
            p.kill()
        await p.wait()


def test_blink(tmp_path, monkeypatch):
    from blinkpy.auth import Auth, BlinkTwoFARequiredError
    from blinkpy.helpers import util
    from app import main
    from app.config import Config

    async def startup(self):
        raise BlinkTwoFARequiredError

    async def finish(self, code):
        if code != "123456":
            return False
        self.token, self.refresh_token, self.expiration_date, self.region_id, self.account_id = "T", "R", time.time() + 9999, "u1", 9
        return True

    init = util.BlinkURLHandler.__init__

    def local(self, region):
        init(self, region)
        self.base_url = "http://127.0.0.1:18931"
    monkeypatch.setattr(Auth, "startup", startup)
    monkeypatch.setattr(Auth, "complete_2fa_login", finish)
    monkeypatch.setattr(util.BlinkURLHandler, "__init__", local)
    for k, v in (("SHARED", True), ("PORT", 18930), ("RTSP", 18534), ("API", 19937), ("ONVIF", 18940)):
        monkeypatch.setattr(main, k, v)
    pem = str(tmp_path / "c.pem")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=x", "-keyout", pem, "-out", pem + "2"], check=True, capture_output=True)
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(pem + "2", pem)
    asyncio.run(asyncio.wait_for(flow(main, Config(str(tmp_path / "config.json")), ctx, tmp_path), 90))


async def flow(main, cfg, ctx, tmp):
    fa = web.Application()
    fa.router.add_route("*", "/{t:.*}", rest)
    fr = web.AppRunner(fa)
    await fr.setup()
    await web.TCPSite(fr, "127.0.0.1", 18931).start()
    srv = await asyncio.start_server(immi, "127.0.0.1", 18933, ssl=ctx)
    runner = web.AppRunner(main.make_app(cfg))
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 18930).start()
    try:
        async with ClientSession(cookie_jar=CookieJar(unsafe=True)) as s:
            async def call(m, path, body=None, status=200):
                async with s.request(m, "http://127.0.0.1:18930/api/" + path, json=body, headers=H) as r:
                    d = await r.json()
                    assert r.status == status, (path, d)
                    return d

            async def cam():
                return (await call("GET", "state"))["cameras"][0]["status"]

            await call("POST", "setup", {"password": "longenough"})
            await call("GET", "discover", status=502)
            assert (await call("PUT", "blink", {"email": "a@b.c", "password": "SECRETPW"}))["code"]
            assert (await call("GET", "state"))["blink"]["code"]
            await call("PUT", "blink/code", {"code": "1"}, 502)
            await call("PUT", "blink/code", {"code": "123456"})
            st = await call("GET", "state")
            assert st["blink"]["ready"] and not st["blink"]["code"] and "SECRETPW" not in json.dumps(st) + (tmp / "config.json").read_text()
            assert [(c["mac"], c["model_name"]) for c in await call("GET", "discover")] == [("BLINK_7", "Blink catalina"), ("BLINK_8", "Blink Mini")]
            cid = (await call("POST", "cameras", {"mac": "BLINK_7"}))["id"]
            await call("PUT", f"cameras/{cid}", {"hold": 10, "sensitivity": 0, "wake_on_view": False, "height": 360})
            url = f"rtsp://protect:{cfg['onvif']['password']}@127.0.0.1:18534/{cid}/main"

            async def ok():
                return (await cam())["stream_ok"]
            await until(ok, 15, "stream")
            assert await luma(url) < 17 and not HEADERS

            # a new clip = motion = live video
            def clip(i, **kw):
                return {"id": i, "device_id": 7, "device_name": "Shed", "media": "/x.mp4", "created_at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()), **kw}
            CLIPS.append(clip(1, source="liveview"))
            CLIPS.append(clip(2, source="pir"))

            async def state(want):
                return (await cam())["state"] == want
            await until(lambda: state("live"), 25, "live")
            assert await luma(url) > 60
            assert HEADERS[0][8:12] == b"G8T1" and b"LVTOKEN" in HEADERS[0]

            # sleep: the live view ends at Blink too. A clip of that live view does not wake the camera.
            CLIPS.append(clip(3))
            await call("POST", f"cameras/{cid}/sleep")
            await until(lambda: state("sleep"), 5, "sleep")

            async def ended():
                return DONE
            await until(ended, 5, "command done")
            n = len(HEADERS)
            await asyncio.sleep(12)
            assert len(HEADERS) == n and await state("sleep")
    finally:
        await runner.cleanup()
        srv.close()
        await fr.cleanup()
