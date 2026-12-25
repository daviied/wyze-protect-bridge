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


async def loud(url):
    """Mean volume in dB."""
    p = await asyncio.create_subprocess_exec("ffmpeg", "-rtsp_transport", "tcp", "-i", url, "-t", "3", "-vn", "-af", "volumedetect", "-f", "null", "-",
                                             stderr=subprocess.PIPE)
    text = (await p.communicate())[1].decode()
    return float(text.split("mean_volume: ")[1].split()[0]) if "mean_volume" in text else -99


async def immi(r, w):
    HEADERS.append(await r.readexactly(122))
    p = await asyncio.create_subprocess_exec("ffmpeg", "-v", "error", "-re", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=15", "-re", "-f", "lavfi", "-i", "sine=frequency=1000", "-c:a", "aac", "-c:v", "libx264",
                                             "-preset", "ultrafast", "-tune", "zerolatency", "-g", "15", "-pix_fmt", "yuv420p", "-f", "mpegts", "-",
                                             stdout=subprocess.PIPE)
    try:
        while True:
            b = await p.stdout.readexactly(188 * 7)
            for part in (b[:500], b[500:]):                    # a TS packet can continue in the next block
                w.write(b"\0" + bytes(4) + len(part).to_bytes(4, "big") + part)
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
            await call("PUT", f"cameras/{cid}", {"hold": 10, "sensitivity": 0, "wake_on_view": False, "height": 360, "sound": True})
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
            assert (await cam())["damaged"] == 0
            assert await loud(url) > -35                                           # the sound of the camera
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


def test_damage():
    """Lost packets: the filter gives only pictures that are identical to the originals."""
    import random
    from app.sources import TsGuard
    from app.video import END

    def ff(*a, data=None):
        return subprocess.run(["ffmpeg", "-v", "error", *a], input=data, capture_output=True).stdout
    for codec in ("libx264", "libx265"):
        ts = ff("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=15", "-t", "12", "-c:v", codec, "-preset", "ultrafast", "-g", "15", "-bf", "0",
                "-pix_fmt", "yuv420p", "-f", "mpegts", "-")

        def pictures(d):
            raw = ff("-f", "mpegts", "-i", "-", "-fps_mode", "passthrough", "-f", "rawvideo", "-", data=d)
            return [hash(raw[i:i + 345600]) for i in range(0, len(raw), 345600)]
        good = pictures(ts)
        g = TsGuard()
        same = b"".join(g.feed(ts[i:i + 1316]) for i in range(0, len(ts), 1316)) + g.flush()
        assert pictures(same) == good and g.damaged == 0 and g.pictures == 180
        kind, mark = ("hevc", END[3]) if codec == "libx265" else ("h264", END[2])

        def plain(video):
            raw = ff("-f", kind, "-i", "-", "-fps_mode", "passthrough", "-f", "rawvideo", "-", data=b"".join(v + mark for v in video))
            return [hash(raw[i:i + 345600]) for i in range(0, len(raw), 345600)]
        assert g.early and g.hevc == (kind == "hevc") and plain(g.video) == good

        rnd, packets = random.Random(3), [ts[i:i + 188] for i in range(0, len(ts), 188)]
        lost = [p for i, p in enumerate(packets) if i < 10 or rnd.random() > 5 / len(packets)]
        assert set(pictures(b"".join(lost))) - set(good)                         # without the filter there is damage
        g = TsGuard()
        out = pictures(b"".join(g.feed(p) for p in lost) + g.flush())
        assert g.gaps and len(out) > 60 and not set(out) - set(good)
        assert g.early and len(g.video) == len(out) and not set(plain(g.video)) - set(good)

        # Each picture is ready with its own last packet, before the next one starts.
        g, late, n = TsGuard(), 0, 0
        for p in packets:
            if p[1] & 64 and (p[1] & 31, p[2]) == (1, 0):
                late += len(g.video) < n
                n += 1
            g.feed(p)
        assert n == 180 and late < 6                                             # a picture can also end with a full packet
        # A camera that fills up packets in the middle of a picture: wait for the next picture.
        def split(p):
            if p[1] & 64 or p[3] & 32 or (p[1] & 31, p[2]) != (1, 0):
                return [p]
            half = [bytes([p[0], p[1], p[2], 0x30 | p[3] & 15, 183 - len(x), 0]) + b"\xff" * (182 - len(x)) + x for x in (p[4:96], p[96:])]
            return half
        cc, odd = {}, []
        for p in (q for p in packets for q in split(p)):
            pid = (p[1] & 31, p[2])
            cc[pid] = cc.get(pid, -1) + 1 & 15
            odd.append(bytes([*p[:3], p[3] & 0xF0 | cc[pid]]) + p[4:])
        g = TsGuard()
        g.feed(b"".join(odd))
        g.flush()
        assert not g.early and g.damaged == 0 and set(good[20:]) <= set(plain(g.video))


def test_logo():
    from app.sources import Decoded

    class Logo(Decoded):
        def _run(self):
            self._frames(self._decode("-f", "lavfi", "-i", "color=gray:s=640x360:r=5,drawbox=x=6:y=5:w=56:h=22:color=white:t=fill,"
                                      "drawbox=x=300:y=200:w=50:h=50:color=white:t=fill", "-frames:v", "1"))
            self.dead = True
    for hide in (True, False):
        got = []
        s = Logo(None, 640, 360, lambda _, f: got.append(f), hide)
        end = time.time() + 10
        while not s.dead and time.time() < end:
            time.sleep(0.05)
        s.close()
        y = got[0][:640 * 360]
        assert (y[15 * 640 + 30] < 135) == hide and y[220 * 640 + 320] > 200       # only the logo goes away


def test_blocks():
    """No video is lost, however Blink divides the data."""
    from app.blink import LiveStream
    from app.sources import TsGuard
    ts = subprocess.run("ffmpeg -v error -f lavfi -i testsrc2=size=1280x720:rate=15 -f lavfi -i sine -t 4 -c:v libx264 -preset ultrafast -bf 0 "
                        "-pix_fmt yuv420p -c:a aac -f mpegts -".split(), capture_output=True).stdout
    packets = [ts[i:i + 188] for i in range(0, len(ts), 188)]

    def join(n, extra=b""):
        return [b"".join(packets[i:i + n]) + extra for i in range(0, len(packets), n)]

    async def read(blocks):
        r = asyncio.StreamReader(limit=2 ** 26)
        for b in blocks:
            r.feed_data(b"\0" * 5 + len(b).to_bytes(4, "big") + b)
        r.feed_eof()
        s, g = LiveStream.__new__(LiveStream), TsGuard()
        s.target_reader = r
        try:
            while True:
                g.feed((await s._read_packet())[1])
        except asyncio.IncompleteReadError:
            g.flush()
        return g
    for blocks in (join(7), join(1), join(7, b"\0\0\0\1"), join(1, b"\0\0\0\1"), [ts[i:i + 777] for i in range(0, len(ts), 777)]):
        g = asyncio.run(read(blocks))
        assert g.pictures == 60 and g.damaged <= 3
