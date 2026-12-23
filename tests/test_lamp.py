"""The light as a UP FloodLight: a stand-in Protect console adopts it and sends the messages of a real one."""
import asyncio, importlib.util, os, socket, ssl, time

import aiohttp
import pytest

from app.camera import Camera
from app.config import CAMERA
from app.lamp import Lamp, Rules
from app.wyze import WyzeError

NVR, CAM = "127.0.0.4", "127.0.0.5"


class Wyze:
    def __init__(self):
        self.sent, self.bad = [], False

    async def light(self, mac, model, on):
        if self.bad:
            raise WyzeError("no answer")
        self.sent.append(on)


def camera(**kw):
    cam = Camera.__new__(Camera)
    cam.c = {**CAMERA, "id": "a", "name": "Yard", "mac": "M", "model": "ME_WCO3", "vmac": "02:00:00:00:00:11", **kw}
    cam.cfg = {"timezone": "UTC", "latitude": None, "longitude": None}
    cam.wyze, cam.light_off, cam.lamp = Wyze(), None, None
    cam.out = type("Out", (), {"motion": type("Motion", (), {"mute": 0})()})()
    return cam


def test_rules(monkeypatch):
    async def run():
        cam = camera()
        r = Rules(cam)
        cam.lamp = r.changed
        spans, real = [], cam._light_off
        monkeypatch.setattr(cam, "_light_off", lambda s: spans.append(s) or real(s))
        sent = cam.wyze.sent
        await r.settings({"mode": "auto", "pirDuration": 20000})
        assert sent == []
        await r.motion(True)
        await r.motion(True)
        assert sent == [True] and spans == [900, 900][:len(spans)] and r.cause == "motion"
        await r.motion(False)
        assert spans[-1] == 20 and sent == [True]                          # only a new time, no second command
        await r.settings({"mode": "autoDay"})                              # it is not dark now
        assert sent == [True, False] and r.cause == "" and not cam.light_off
        await r.motion(True)
        assert len(sent) == 2
        await r.settings({"mode": "autoNight"})
        await r.settings({"isLedForceOn": True})
        await r.motion(True)
        await r.motion(False)
        assert r.cause == "user" and spans[-1] == 900                      # motion does not turn off what the user turned on
        await r.settings({"mode": "autoNight"})
        assert sent[-1] is True
        await r.settings({"isLedForceOn": False})
        assert sent[-1] is False
        cam.wyze.bad = True
        with pytest.raises(WyzeError):
            await r.settings({"mode": "ledOn"})
        cam.wyze.bad = False
        assert r.cause == "" and not cam.light_off
        await r.settings({"mode": "ledOn"})                                # the same message again: now it works
        assert sent[-1] is True and r.cause == "mode"
        cam.c["mode"] = "always"                                           # plugged in: no limit
        await r.settings({"isLedForceOn": True})
        assert spans[-1] == float("inf")
        await r.settings({"isLedForceOn": True, "ledDuration": 100})
        await asyncio.sleep(0.3)
        assert sent[-1] is False and r.cause == "" and not cam.light_off   # the time ended
    asyncio.run(run())


@pytest.mark.skipif(not importlib.util.find_spec("unifi"), reason="needs protect-camera-bridge")
def test_console(tmp_path):
    asyncio.run(asyncio.wait_for(console(tmp_path), 60))


async def until(what, seconds=12):
    end = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < end, "too late"
        await asyncio.sleep(0.05)


async def console(tmp):
    import websockets
    from ipaddress import IPv4Address
    from unifi.device_certificate import create_if_missing
    from unifi.floodlight import messages, packet
    for name, at in (("nvr", NVR), ("client", CAM)):
        create_if_missing(tmp / f"{name}.pem", IPv4Address(at), common_name=name)
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(tmp / "nvr.pem")
    got, socks, adopted = [], [], set()

    async def check(path, headers):                                        # what Protect does: an unknown light needs a token
        if headers.get("x-token") == "TOKEN2":
            adopted.add(headers["x-fingerprint"])
        elif headers.get("x-fingerprint") not in adopted:
            return 403, [], b""

    async def serve(ws):
        socks.append(ws)
        async for m in messages(ws):
            got.append(m)

    async def ask(action, body=None):
        await socks[-1].send(packet({"type": "request", "action": action, "id": action}, body or {}))
        n = len(got)
        await until(lambda: any(h.get("id") == action for h, _ in got[n:]))
        return next(m for m in got[n:] if m[0].get("id") == action)

    async def adopt():
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind((NVR, 0))
            s.setblocking(False)
            await asyncio.get_running_loop().sock_sendto(s, b"\x01\x00\x00\x00", (CAM, 10001))
            seen = await asyncio.wait_for(asyncio.get_running_loop().sock_recv(s, 2048), 5)
        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=False, local_addr=(NVR, 0))) as web:
            async with web.post(f"https://{CAM}:8080/api/adopt", json={"token": "TOKEN2", "hosts": []}) as r:
                assert r.status == 200
        return seen

    states = lambda name: [b for h, b in got if h.get("name") == name]
    ready, cam = [], camera()
    async with websockets.serve(serve, NVR, 7442, ssl=ctx, process_request=check):
        lamp = Lamp(cam, CAM, NVR, str(tmp / "a-light"), str(tmp / "client.pem"), lambda: bool(ready))
        lamp.start()
        await asyncio.sleep(0.2)
        assert lamp.state == "wait"
        ready.append(1)
        everywhere = await asyncio.start_server(lambda r, w: w.close(), "0.0.0.0", 8080)      # a program that takes the port
        await until(lambda: lamp.state == "busy")
        everywhere.close()
        page = await asyncio.start_server(lambda r, w: w.close(), ["127.0.0.1"], 8080)        # the web page of the app
        await until(lambda: lamp.state == "adopt")
        await asyncio.sleep(0.5)
        seen = await adopt()
        assert b"UFP-SFL" in seen and b"Yard Floodlight" in seen
        await until(lambda: lamp.state == "connected" and states("lightEvent") and states("sceneEvent"))
        first = lamp.light.mac
        assert states("lightEvent") == [{"state": "off"}] and states("sceneEvent")[0]["scene"] in ("day", "night")
        assert (await ask("getInfo"))[1]["version"] == "1.13.6"
        assert (await ask("changeLightSettings", {"mode": "auto", "pirDuration": 1000, "ledLevel": 3}))[0]["errorCode"] == 0
        assert (await ask("liveLogging"))[0]["errorCode"] == 1
        for m in ("start", "stop"):
            await socks[-1].send(packet({"type": "event", "name": "motionEvent"}, {"motion": m}))
        await until(lambda: states("lightEvent")[-2:] == [{"state": "on"}, {"state": "off"}])     # on, then off after 1 s
        assert cam.wyze.sent == [True, False]
        await cam.light(60)                                                # a button in the app: Protect sees it
        await until(lambda: states("lightEvent")[-1] == {"state": "on"})
        await ask("changeLightSettings", {"isLedForceOn": False})
        cam.wyze.bad = True
        assert (await ask("changeLightSettings", {"isLedForceOn": True}))[0]["errorCode"] == 1
        cam.wyze.bad = False
        n = len(socks)
        await ask("reboot")
        await until(lambda: len(socks) > n and lamp.state == "connected")  # no second adoption
        assert lamp.light.mac == first
        await ask("changeLightSettings", {"isLedForceOn": True})
        await lamp.stop()                                                  # turned off in the app: the light goes off too
        await until(lambda: not cam.light_off and cam.wyze.sent[-1] is False)
        lamp = Lamp(cam, CAM, NVR, str(tmp / "a-light"), str(tmp / "client.pem"), lambda: True)   # the app starts again
        lamp.start()
        await until(lambda: len(socks) > n + 1 and lamp.state == "connected")
        assert lamp.light.mac == first
        await ask("factoryReset")                                          # removed from Protect
        await until(lambda: lamp.state == "adopt")
        assert lamp.light.mac != first and os.path.exists(tmp / "a-light" / "light.pem")
        await asyncio.sleep(0.5)
        await adopt()
        await until(lambda: lamp.state == "connected")
        adopted.clear()                                                    # Protect does not know it now
        await socks[-1].close()
        await until(lambda: lamp.state == "rejected")
        await lamp.stop()
        page.close()
    (tmp / "a-light" / "protect.crt").write_text((tmp / "client.pem").read_text())
    async with websockets.serve(serve, NVR, 7442, ssl=ctx):                # another certificate than the first one
        lamp = Lamp(cam, CAM, NVR, str(tmp / "a-light"), str(tmp / "client.pem"), lambda: True)
        lamp.start()
        await until(lambda: lamp.state == "changed")
        await lamp.stop()
    if cam.light_off:
        cam.light_off.cancel()


def test_option(tmp_path):
    """The camera setting turns the floodlight on and off."""
    from app.config import clean_camera
    from app.unifi_ai import UnifiCam
    make = lambda **kw: UnifiCam(cam_with(**kw), CAM, NVR, str(tmp_path / "x"), "rtsp://x", "http://x").lamp
    assert make() and not make(lamp=False) and not make(model="HL_CAM4")
    assert clean_camera(camera().c, {"lamp": False})["lamp"] is False


def cam_with(**kw):
    cam = camera(**kw)
    cam.__class__ = type("Plain", (Camera,), {"controls": False, "digital": False})
    return cam


def test_color_night(monkeypatch):
    """Each motion in the dark gives light. It never touches a light that somebody else turned on."""
    async def run():
        cam = camera(color={"on": True, "seconds": 20})
        cam.color_seen, cam.color_lit, cam.color_job, cam.flag, cam.flag_until = 0, None, None, False, 0
        dark, spans, real, sent = [False], [], cam._light_off, cam.wyze.sent
        monkeypatch.setattr(cam, "dark", lambda: dark[0])
        monkeypatch.setattr(cam, "_light_off", lambda s: spans.append(s) or real(s))

        async def move():
            cam.flag, cam.flag_until = True, cam.flag_until + 1
            cam.color_night()
            await asyncio.sleep(0.01)
        await move()
        assert sent == []                                                  # day
        dark[0] = True
        cam.color_night()
        assert not cam.color_job                                           # not again for the same motion
        await move()
        await move()
        assert sent == [True] and spans[-1] == 20 and cam.light_off        # the second motion only makes it longer
        cam.color_night()
        await asyncio.sleep(0.01)
        await cam.light(300)                                               # the user
        n = len(spans)
        await move()
        assert len(spans) == n and spans[-1] == 300
        await cam.light(0)
        cam.c["color"] = {"on": False, "seconds": 20}
        await move()
        assert not cam.light_off and sent[-1] is False
        cam.c["color"] = {"on": True, "seconds": 0.05}
        await move()
        await asyncio.sleep(0.2)
        assert not cam.light_off and sent[-1] is False and cam.out.motion.mute > time.time() + 4      # the darker picture is not motion
        cam.wyze.bad = True
        n = len(sent)
        await move()
        await move()
        assert len(sent) == n and not cam.light_off and not cam.color_job.done()                       # it waits before the next command
        cam.color_job.cancel()
    asyncio.run(run())
