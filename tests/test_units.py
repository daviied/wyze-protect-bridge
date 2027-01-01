import base64, struct, time
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from app import models, wyze
from app.camera import Viewers
from app.config import CAMERA, Config, clean_camera, virtual_mac
from app.onvif import direction, duration
from app.sources import clean_error
from app.schedule import in_window, mode_live, sun_times
from app import video
from app.video import Motion
from app.zoom import Zoom

TZ = "America/Chicago"
CFG = {"timezone": TZ, "latitude": 42.0, "longitude": -91.6}


def at(h, m=0, day=22):
    return datetime(2026, 12, day, h, m, tzinfo=ZoneInfo(TZ))      # 22 Dec 2026 is a Tuesday


def live(now, **kw):
    return mode_live({**CAMERA, **kw}, CFG, now)


def xxtea_encrypt(plain, key):
    data = plain.encode()
    n = (len(data) + 3) // 4
    v = list(struct.unpack(f"<{n}I", data.ljust(n * 4, b"\0"))) + [len(data)]
    n += 1
    k, s, z, M = struct.unpack("<4I", key.encode()[:16].ljust(16, b"\0")), 0, v[-1], 0xFFFFFFFF
    for _ in range(6 + 52 // n):
        s = s + 0x9E3779B9 & M
        e = s >> 2 & 3
        for p in range(n):
            y = v[(p + 1) % n]
            z = v[p] = v[p] + (((z >> 5 ^ y << 2) + (y >> 3 ^ z << 4)) ^ ((s ^ y) + (k[p & 3 ^ e] ^ z))) & M
    return base64.b64encode(struct.pack(f"<{n}I", *v)).decode()


def test_modes():
    assert not live(at(12)) and live(at(3), mode="always")
    assert live(at(12), mode="daynight") and not live(at(22), mode="daynight") and not live(at(6, 59), mode="daynight")
    w = [{"days": [1], "start": "22:00", "end": "02:00"}]          # Tuesday, past midnight
    assert live(at(23), mode="schedule", windows=w) and live(at(1, day=23), mode="schedule", windows=w)
    assert not live(at(1), mode="schedule", windows=w) and not live(at(2, day=23), mode="schedule", windows=w)
    assert in_window(0, 0, 0)


def test_sun():
    rise, sset = (t.astimezone(ZoneInfo(TZ)) for t in sun_times(at(0).date(), 42.0, -91.6))
    assert (rise.hour, sset.hour) == (7, 16) and rise.day == sset.day == 22
    assert live(at(12), mode="daynight", day_source="sun") and not live(at(17), mode="daynight", day_source="sun")
    assert sun_times(at(0).date(), 80, 0) is False and sun_times(at(0).date(), -80, 0) is None


@pytest.mark.parametrize("text", ["0123456789abcdef0123456789abcdef", "a", base64.b64encode(bytes(range(32))).decode()])
def test_xxtea(text):
    assert wyze.xxtea_decrypt(xxtea_encrypt(text, "eyJhbGciOiJSUzI1NiJ9"), "eyJhbGciOiJSUzI1NiJ9") == text
    with pytest.raises(wyze.WyzeError):
        wyze.xxtea_decrypt(xxtea_encrypt("0123456789abcdef0123456789abcdef", "right-key-123456"), "wrong-key-123456")


def test_totp_rfc6238():
    assert wyze.totp("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", 59) == "287082"


def test_password_hash_is_stable():
    assert wyze.hash_password("md5:" + wyze.hash_password("x")) == wyze.hash_password("x")


def test_viewers():
    v = Viewers(settle=10)
    assert v.update(1, 0) and not v.update(1, 11)       # Protect's permanent connection becomes the baseline
    assert v.update(2, 20)                              # a person opens live view
    assert not v.update(1, 25)                          # and closes it
    assert not v.update(0, 26) and not v.update(1, 28)  # Protect reconnects: no wake


def test_motion():
    w, h = 640, 360
    a = np.full((h, w), 90, np.uint8)
    b = a.copy()
    b[100:200, 100:200] = 200
    for frames, want in (([a] * 6, False), ([a, a, b, a, b, a], True), ([a, a + 40, a + 80, a, a + 40, a], False)):
        m = Motion(50)
        m.mute = 0
        hits = [m.check(f.tobytes(), w, h, 1000 + i) for i, f in enumerate(frames)]
        assert any(hits) is want


def test_onvif_values():
    assert duration("PT1M30S", 5) == 90 and duration("bad", 5) == 5
    assert [direction(*p) for p in ((1, 0), (-.5, .1), (0, 1), (.1, -1), (0, 0))] == ["right", "left", "up", "down", None]
    assert [direction(*p) for p in ((.7, .7), (-1, .5), (.5, -1), (1, .3))] == ["right up", "left up", "down right", "right"]


def test_config(tmp_path):
    p = str(tmp_path / "c.json")
    a, b = Config(p), Config(p)
    assert a["secret"] == b["secret"] and (tmp_path / "c.json").stat().st_mode & 0o777 == 0o600
    assert virtual_mac("x") == virtual_mac("x") != virtual_mac("y") and int(virtual_mac("x")[:2], 16) & 3 == 2
    for bad in ({"mode": "x"}, {"day_start": "25:00"}, {"ip": "1.2.3"}, {"fps": 99}, {"height": 5}):
        with pytest.raises(ValueError):
            clean_camera(CAMERA, bad)
    assert clean_camera(CAMERA, {"mac": "evil"})["mac"] == ""


def test_models():
    assert models.paths("HL_CAM4") == ("local", "webrtc") and models.paths("HL_CAM4", "lake") == ("lake",)
    assert models.paths("NEW") == models.PATHS and models.info("NEW")["note"]
    with pytest.raises(ValueError):
        clean_camera({}, {"path": "x"})


def test_no_key_in_error():
    e = clean_error("dial wyze://1.2.3.4?uid=U&enr=SECRET: timeout, webrtc:http://127.0.0.1:1/internal/KEY#format=wyze x")
    assert "SECRET" not in e and "KEY" not in e and "timeout" in e


def test_blink_token(monkeypatch):
    """An old token is renewed and saved. A failure never tries a password login."""
    import asyncio
    from app import blink
    replies = [{"access_token": "T2", "refresh_token": "R2", "expires_in": 9999}, None]

    async def renew(auth, token, hw):
        return replies.pop(0)
    monkeypatch.setattr(blink.api, "oauth_refresh_token", renew)
    saved = []

    async def go():
        conf = {"email": "a", "login": {"refresh_token": "R", "host": "h", "region_id": "u1", "account_id": 1, "expiration_date": 5}}
        b = blink.Blink(conf, lambda: saved.append(dict(conf["login"])))
        await b._ready()
        await b._ready()                                     # the token is good: no second renewal
        assert len(replies) == 1 and saved[0]["refresh_token"] == "R2" and "password" not in saved[0]
        b.api.auth.expiration_date = 0
        with pytest.raises(blink.BlinkError):
            await b._ready()
        await b.close()
    asyncio.run(go())


def test_one_slice(tmp_path):
    """Protect's live view shows only the first slice of a picture."""
    import re, struct, subprocess
    from app.video import Output
    out = Output.__new__(Output)
    out.url, out.w, out.h, out.fps, out.rate, out.sub = str(tmp_path), 1920, 1080, 15, 3000, (1280, 720, 1500)
    cmd = [str(tmp_path / "x.h264") if a.endswith("/main") else str(tmp_path / "y.h264") if a.endswith("/sub") else a for a in out._cmd()]
    cmd = " ".join(cmd).replace("-f rtsp -rtsp_transport tcp", "-f h264").split(" ")
    f = b"\x50" * (1920 * 1080 * 3 // 2)
    data = struct.pack("<4sHH4sHHIIQ", b"DKIF", 0, 32, b"I420", 1920, 1080, 15, 1, 0) + b"".join(struct.pack("<IQ", len(f), n) + f for n in range(8))
    subprocess.run(cmd, input=data, check=True)
    for f in ("x.h264", "y.h264"):
        kinds = [m[0] & 31 for m in re.findall(b"\0\0\1(.)", (tmp_path / f).read_bytes(), re.S)]
        assert sum(k in (1, 5) for k in kinds) == 8


def test_unifi_viewer():
    """The permanent connection of Protect is not a person."""
    from types import SimpleNamespace as N
    from app.camera import Camera, Viewers
    for protocol, one, two in (("unifi", False, True), ("onvif", True, True)):
        cam = N(c={"protocol": protocol, "name": "x"}, viewers=Viewers(), viewing=False, protect_since=0)
        Camera.viewer_count(cam, 1)
        assert cam.viewing == one
        Camera.viewer_count(cam, 2)
        assert cam.viewing == two


def test_look():
    import numpy as np
    from app.look import NEUTRAL, Look, clean
    w, h = 64, 48
    rng = np.random.default_rng(1)
    y, u, v = rng.integers(60, 180, (h, w), np.uint8), rng.integers(90, 160, (h // 2, w // 2), np.uint8), np.full((h // 2, w // 2), 150, np.uint8)
    f = y.tobytes() + u.tobytes() + v.tobytes()

    def run(times=1, **kw):
        look = Look(kw, w, h)
        for _ in range(times):
            a = np.frombuffer(look(f), np.uint8)
        assert len(a) == len(f)
        n = w * h
        return a[:n].reshape(h, w).astype(int), a[n:n * 5 // 4].reshape(h // 2, w // 2).astype(int), a[n * 5 // 4:].reshape(h // 2, w // 2).astype(int)
    assert Look({}, w, h)(f) is f                                                   # no change costs nothing
    a = run(mirror=1, flip=1)
    assert (a[0] == y[::-1, ::-1]).all() and (a[1] == u[::-1, ::-1]).all()
    assert (run(mirror=1)[0] == y[:, ::-1]).all() and (run(flip=1)[0] == y[::-1]).all()
    assert run(brightness=80)[0].mean() > y.mean() + 30 and run(brightness=20)[0].mean() < y.mean() - 30
    assert run(contrast=80)[0].std() > y.std() * 1.2 and run(contrast=20)[0].std() < y.std() * .8
    grey = run(saturation=0)
    assert (abs(grey[1] - 128) <= 1).all() and (abs(grey[2] - 128) <= 1).all()
    assert abs(run(hue=100)[1].mean() - (128 - 22)) < 3                             # 90 degrees: V moves to -U
    assert run(sharpness=90)[0].std() > y.std() > run(sharpness=10)[0].std()
    assert (abs(run(times=2, denoise=100)[0] - y) <= 1).all()
    assert clean({"brightness": 500, "flip": 1, "zoom": 3}) == {**NEUTRAL, "brightness": 100, "flip": True}
    m = Look({"mirror": 1}, w, h)
    assert m.box([100, 200, 50, 60]) == [850, 200, 50, 60] and m.direction("left") == "right" and m.direction("up") == "up" and m.direction("left up") == "right up"


def test_zoom():
    import numpy as np
    from app.zoom import MOST, WHOLE, Zoom
    w, h, now = 640, 360, time.time()
    y = np.full((h, w), 40, np.uint8)
    y[90:180, 160:320] = 200                                                        # left and up from the center
    f = y.tobytes() + bytes([90]) * (w * h // 4) + bytes([160]) * (w * h // 4)
    z = Zoom(w, h)
    assert z(f) is f and z.box([1, 2, 3, 4]) == [1, 2, 3, 4]                        # no change costs nothing
    z.move(0, 0, 1)
    z._step(z.last + 1)
    assert 1.9 < z.scale < 2.1
    z.move(0, 0, 0)
    z.at = (2.0, *z.at[1:])
    a = np.frombuffer(z(f), np.uint8)
    p = a[:w * h].reshape(h, w)
    assert len(a) == len(f) and (p[5:175, 5:315] == 200).all() and (p[185:, 325:] == 40).all() and (a[w * h:w * h * 5 // 4] == 90).all() and (a[w * h * 5 // 4:] == 160).all()
    assert z.box([250, 250, 250, 250]) == [0, 0, 500, 500] and z.box([0, 0, 100, 100]) == WHOLE and z.box(WHOLE) == WHOLE
    z.move(-1, 1, 0)
    z._step(z.last + 5)
    assert z.at == (2.0, 0.25, 0.25)                                                # stops at the edge
    z.move(0, 0, 1)
    z._step(z.last + 60)
    assert z.scale == MOST and z.speed == (0, 0, 0)                                 # a lost "stop"
    z.move(0, 0, 0)
    z._step(z.last + 119)
    assert z.scale == MOST
    z._step(z.last + 2)
    assert z.at == (1, 0.5, 0.5)                                                    # the full picture comes back
    z.back = 0
    z.move(0, 0, .5)
    z._step(z.last + 1)
    z.move(0, 0, 0)
    z._step(z.last + 9999)
    assert z.scale > 1.3
    z.move(0, 0, -1)
    z._step(z.last + 5)
    assert z.scale == 1
    z = Zoom(w, h)
    z.aim(2, *z.point(.1, .9), True)                                                # smooth, then stop at the edge
    z._step(z.last + .1)
    assert 1 < z.scale < 1.3
    z._step(z.last + 6)
    assert np.allclose(z.at, (2, .25, .75), atol=.01) and np.allclose(z.point(.5, .5), (.25, .75), atol=.01)
    z._step(z.last + 4)                                                             # the person is gone
    for _ in range(9):
        z._step(z.last + .5)
    assert z.at == (1, .5, .5) and z.goal is None
    with pytest.raises(ValueError):
        clean_camera(CAMERA, {"zoom": "x"})


def test_track(monkeypatch):
    import asyncio
    from types import SimpleNamespace as N
    from app import camera
    from app.zoom import Zoom

    async def run():
        sent, cam = [], object.__new__(camera.Camera)
        cam.loop, cam.turning, cam.pulse, cam.view_until, cam.spots = asyncio.get_running_loop(), None, None, 0, []
        cam.manual = cam.followed = cam.pulse_end = 0
        cam.who, cam.out = None, N(zoom=Zoom(640, 360), live=True)
        cam.c = clean_camera({**CAMERA, "kind": "virtual"}, {"track": {"on": True}, "pan_time": 1})
        cam.ptz = lambda action, params, wake=True: sent.append((params.get("direction") or "stop", wake))
        man = lambda x, i=1, kind="person": {"type": kind, "coord": [x, 400, 60, 200], "track_id": i}
        cam.follow([man(100, 5, "vehicle")])
        assert cam.out.zoom.goal is None and not cam.followed
        cam.follow([man(500)])
        assert cam.pulse is None and cam.out.zoom.follow and cam.out.zoom.goal[0] == 2.75      # in the middle: only the picture moves
        cam.follow([man(500), {**man(0, 2), "coord": [0, 100, 300, 900]}])
        assert cam.who == 1                                                            # stay with the same person
        cam.follow([man(920)])
        await asyncio.sleep(.6)
        assert sent == [("right", False), ("stop", False)]                             # does not keep the camera awake
        cam.follow([man(920)])
        assert len(sent) == 2                                                          # wait until the video shows the result
        cam.pulse_end = 0
        cam.follow([man(920)])
        await asyncio.sleep(.05)
        cam.move("left", -1, 0, 0)                                                     # the user takes control
        await asyncio.sleep(.6)
        assert sent[2:] == [("right", False), ("stop", False), ("left", True)]
        cam.follow([man(100)])
        assert cam.who is None
        sent.clear()
        cam.out.zoom.home()
        cam.center(.9, .5)
        await asyncio.sleep(.5)
        assert sent == [("right", True), ("stop", True)]
        cam.zoom_to(50)
        assert cam.out.zoom.goal == (2.5, .5, .5)
    asyncio.run(run())



def test_motion_zones():
    """Motion counts only in the zones where it happens."""
    w, h = 640, 360
    a = np.full((h, w), 90, np.uint8)
    b = a.copy()
    b[100:200, 60:160] = 200                                                       # something on the left
    left, right = ((0, 0), (500, 0), (500, 1000), (0, 1000)), ((500, 0), (1000, 0), (1000, 1000), (500, 1000))

    def run(zones):
        m, out = Motion(50), set()
        m.mute = 0
        for i, f in enumerate([a, a, b, a, b, a]):
            out |= set(m.check(f.tobytes(), w, h, 1000 + i, zones))
        return out
    assert run(None) == {"*"}
    assert run({"1": (left, None), "2": (right, None)}) == {"1"}
    assert run({"2": (right, 100)}) == set() and run({"1": (left, 0)}) == set()


def test_far():
    """The enlarged part, and what Protect ignores."""
    from app.detect import Tracker, blocked, join, part
    box = lambda x, y, w, h, c=.6, t="person": {"type": t, "confidence": c, "coord": [x, y, w, h]}
    assert part(1920, 1080, 0) == (0, 0, 1080, 1080) and part(1920, 1080, 1) == (840, 0, 1080, 1080)
    x, y, w, h = part(1920, 1080, 0, [900, 500, 30, 100])
    assert w == h == 432 and x <= 1728 and x + w <= 1920 and y <= 540 and y + h >= 648
    assert part(1920, 1080, 3, [900, 500, 30, 100])[2] == 1080 and part(1920, 1080, 0, [0, 0, 300, 900])[2] == 1080
    assert {part(1920, 1080, n, [900, 500, 30, 100])[0] for n in (3, 7)} == {0, 840}              # still look at both sides
    got = join([box(100, 100, 50, 200, .4)], [box(102, 100, 50, 190, .8), box(700, 400, 20, 80), box(100, 100, 50, 200, .5, "vehicle")])
    assert [(b["type"], b["confidence"]) for b in got] == [("person", .8), ("person", .6), ("vehicle", .5)]
    t = Tracker()
    assert not t.update([box(1, 1, 50, 200, .35)], 0, .5) and not t.tracks
    t.update([box(1, 1, 50, 200, .6)], 1, .5)
    assert t.update([box(5, 1, 50, 200, .35)], 2, .5)                              # a known person can have a lower score
    conf = lambda on, *types: {"ChangeSmartDetectSettings": {"enableSmartDetect": on, "zones": {str(i): {"objectTypes": v} for i, v in enumerate(types)}}}
    assert blocked(conf([])) and blocked(conf(["person"], ["vehicle"])) and not blocked(conf(["person"], ["vehicle"], ["person"]))
    assert not blocked({}) and not blocked(conf(["person"]))


def test_presets(monkeypatch):
    import asyncio
    from types import SimpleNamespace as N
    from app import camera
    from app.zoom import Zoom
    monkeypatch.setattr(camera, "SETTLE", .05)

    async def run():
        sent, cam = [], object.__new__(camera.Camera)
        cam.loop, cam.turning, cam.pulse, cam.view_until, cam.turn = asyncio.get_running_loop(), None, None, 0, None
        cam.manual = cam.followed = cam.pulse_end = cam.path_no = 0
        cam.who, cam.cfg, cam.session = None, N(save=lambda: None), N(first=1)
        look = N(direction=lambda d: {"left": "right", "right": "left"}.get(d, d))                   # mirrored picture
        cam.out = N(zoom=Zoom(640, 360), live=True, look=look)
        cam.c = clean_camera({**CAMERA, "kind": "wyze", "model": "ME_WCO3", "mac": "x"}, {})
        cam.spots = [{"name": "Gate", "horizontal": 120.0, "vertical": 20.0}]
        cam._send_ptz = lambda m: sent.append((m["action"].split("::")[1], m["params"].get("direction") or m["params"].get("horizontal")))
        assert cam.has_ptz and cam.path == "lake"
        cam.go_to(0)
        gate = cam.here()
        cam.move("left", -1, 0, 0)
        await asyncio.sleep(.4)
        cam.move(None, 0, 0, 0)
        cam.zoom_to(50)
        door = cam.here()
        assert door != gate and cam.here() == door and len(cam.c["places"]) == 2
        assert not CAMERA["places"] and cam.c["motor"]["base"] == [120.0, 20.0] and .35 < cam.c["motor"]["turned"][0] < .6
        cam.move("up", 0, 1, 0)
        await asyncio.sleep(.2)
        cam.move(None, 0, 0, 0)
        # A diagonal: this motor changes between the two directions. The app counts both.
        t, n = list(cam.c["motor"]["turned"]), len(sent)
        cam.move("right down", 1, -1, 0)
        await asyncio.sleep(1.2)
        cam.move(None, 0, 0, 0)
        assert sent[n:] == [("move-position", "down"), ("move-position", "right"), ("move-position", "down"), ("stop-move-position", None)]
        a, b = (new - old for new, old in zip(cam.c["motor"]["turned"], t))
        assert .4 < abs(a) < .65 and .55 < abs(b) < .9
        sent.clear()
        assert cam.to_place(door)
        await cam.pulse                                                            # first the saved position, then the same turn as before
        assert sent == [("set-position", 120.0), ("move-position", "right"), ("stop-move-position", None)]
        assert abs(cam.c["motor"]["turned"][0] - cam.c["places"][str(door)]["turned"][0]) < .05 and cam.out.zoom.goal[0] == 2.5
        sent.clear()
        cam.to_place(gate)
        await cam.pulse
        assert sent == [("set-position", 120.0)] and not cam.to_place(99)
        cam.preset({"name": "Door"})
        cam.preset({"go": 0})
        with pytest.raises(ValueError):
            cam.preset({"go": 0, "x": 1} if cam.c["places"].clear() else {"go": 0})
        cam.preset({"delete": 0})
        assert cam.c["presets"] == []
        z = Zoom(640, 360, 5)                                                      # a preset stays, also after a person
        z.aim(2, .5, .5, rest=True)
        z._step(z.last + 9)
        z._step(z.last + 60)
        assert z.at == (2, .5, .5)
        z.aim(3, .2, .5, True)
        z._step(z.last + 9)
        for _ in range(9):
            z._step(z.last + 1)
        assert z.at == (2, .5, .5)
    asyncio.run(run())


def test_zone_state():
    from types import SimpleNamespace as N
    from app.camera import Camera
    cam = N(zones={"1": 0, "2": 0}, zone_until={}, cooldown=0, motion_until=0, flag_until=0, c={"hold": 10}, update_flag=lambda: None)
    Camera.motion(cam, "picture", ["2"])
    assert Camera.active_zones(cam) == ["2"]
    Camera.motion(cam, "wyze")                                                     # the cloud does not know the place
    assert Camera.active_zones(cam) == ["1", "2"]


def test_sound():
    from app.video import Sound
    s = Sound()
    assert s.take(1000) == bytes(2000)
    s.add(b"\1\2" * 1000)
    assert s.take(100) == bytes(200)                                               # waits for 0.1 s of sound
    s.add(b"\1\2" * 1000)
    assert s.take(1000) == b"\1\2" * 1000 and s.take(1500) == bytes(3000)
    s.add(b"\1\2" * 50000)
    assert len(s.buf) <= Sound.MOST and s.take(100) == b"\1\2" * 100                # old sound goes away, no growing delay


def test_overlay():
    import numpy as np
    from app.osd import SHOW, Overlay, Privacy, clean, clean_mic, clean_privacy, from_protect
    w, h = 1280, 720
    f, n = bytes([120]) * (w * h) + bytes([100]) * (w * h // 2), w * h

    def luma(b):
        assert len(b) == len(f)
        return np.frombuffer(b, np.uint8)[:n].reshape(h, w)
    assert Overlay(clean({}), "Cam", w, h)(f) is f                                   # off costs nothing
    for place in ("topLeft", "topMiddle", "topRight", "bottomLeft", "bottomMiddle", "bottomRight"):
        y = luma(Overlay(clean({**dict.fromkeys(SHOW, True), "place": place}), "Cam", w, h)(f, "stats"))
        rows, cols = np.nonzero(y != 120)
        assert y.max() > 230 and y.min() < 20 and 200 < cols.max() - cols.min() < 640
        assert (rows.max() < h / 3) if place.startswith("top") else (rows.min() > h * 2 / 3)
        mid = (cols.min() + cols.max()) / 2 / w
        assert mid < .4 if "Left" in place else mid > .6 if "Right" in place else abs(mid - .5) < .02
    long = Overlay(clean({"name": 1, "size": 100}), "W" * 60, w, h)(f)               # a long name stays in the picture
    assert (luma(long)[:, -4:] == 120).all()

    one = {"enableDate": 1, "enableLogo": 0, "enableStreamerStatsLevel": 0, "tag": "Porch"}
    assert from_protect({"_1": one, "enableOverlay": 1, "textScale": 70}) == {
        "name": True, "tag": "Porch", "date": True, "logo": False, "stats": False, "size": 70}
    assert not any(from_protect({"_1": one, "enableOverlay": 0})[k] for k in SHOW)
    assert from_protect({"_1": {"tag": ""}, "overlayLocation": "bottomRight"}) == {"name": False, "place": "bottomRight"} and from_protect({}) == {}
    assert clean_mic({"level": 400, "on": 0}) == {"level": 100, "on": False}

    zones = clean_privacy([[100, 200, 300, 101], [900, 900, 500, 500]])
    assert zones == [[100, 200, 300, 101], [900, 900, 100, 100]]
    y = luma(Privacy(zones, w, h)(f))
    assert (y[144:217, 128:512] == 16).all() and (y[648:, 1152:] == 16).all() and y[140, 200] == 120 and y[180, 520] == 120
    for bad in ([[0, 0, 0, 10]], [[1200, 0, 10, 10]]):
        with pytest.raises(ValueError):
            clean_privacy(bad)


def test_mic_level():
    import numpy as np
    from app.video import Sound
    s = Sound()
    for level, want in ((100, 1000), (50, 500), (0, 0)):
        s.level = level
        s.clear()
        s.add(np.full(8000, 1000, "<i2").tobytes())
        assert set(np.frombuffer(s.take(3000), "<i2")) == {want}


def test_unifi_models(tmp_path):
    from app import models
    from app.config import CAMERA, clean_camera
    from app.unifi_models import CLOSEST, MODELS, choose, closest, details, remember
    name = lambda *a: MODELS[closest(*a)][0]
    assert name("blink", "owl", False) == "UVC G6 Instant" and name("blink", "catalina", False) == "UVC G6 Bullet"
    assert name("wyze", "ME_WCO3", True) == "UVC G5 PTZ" and name("wyze", "HL_PAN4", True) == "UVC G6 PTZ" and name("wyze", "WYZEDB3", False) == "UVC Doorbell Lite"
    assert name("wyze", "NEW", False) == "UVC G5 Pro" and name("wyze", "NEW", True) == name("virtual", "", True) == "UVC AI PTZ Industrial"
    assert set(models.MODELS) | set(models.NAMES) <= set(CLOSEST) and set(models.BLINK) <= set(CLOSEST) and set(CLOSEST.values()) <= set(MODELS)
    assert all("PTZ" in name("wyze", m, True) and "PTZ" not in name("wyze", m, False) for m in models.PTZ)
    assert not any(v[0].startswith("UVC G3") for k, v in MODELS.items() if k in CLOSEST.values()) and len(MODELS) == 57
    assert details("0xa602")[:2] == ("UVC G6 Dome", "sav539g")

    folder, cam = str(tmp_path), {**CAMERA, "kind": "blink", "model": "owl"}
    assert choose(cam, False, folder) == "0xa603"                                    # new
    (tmp_path / "client.pem").write_text("")
    assert choose(cam, False, folder) == "0xa598"                                    # adopted before the update: no change
    remember(cam, "0xa598", folder)
    assert choose(cam, True, folder) == "0xa598"
    other = clean_camera(cam, {"unifi_model": "0xa602"})
    assert choose(other, False, folder) == "0xa602"
    remember(other, "0xa602", folder)
    assert choose(cam, False, folder) == "0xa603"                                    # back to auto
    with pytest.raises(ValueError):
        clean_camera(CAMERA, {"unifi_model": "0x1234"})


def test_joins():
    from app.camera import Joins
    j = Joins()
    assert not j.check("ChangeTalkbackSettings", 1030, 1000) and not j.check("ChangeTalkbackSettings", 1030, 0)      # Protect connects
    assert j.check("ChangeTalkbackSettings", 2000, 1000) and not j.check("GetRequest", 2000, 1000)
    hits = [j.check("X", 2000 + 60 * i, 1000) for i in range(30)]
    assert all(hits[:10]) and not any(hits[10:])                                   # each minute = not a person
    assert j.check("X", 2000 + 60 * 30 + 3600, 1000)


def test_wyze_tags():
    from app.wyze import found
    assert found({"tag_list": [101, 103, 999], "event_id": "102"}) == ["person", "animal"]
    assert found({"file_list": [{"file_id": 101, "ai_tag_list": [{"tag_id": "102"}]}]}) == ["vehicle"]
    assert found({"tag_list": None}) == found({}) == []


def test_ai_source():
    from types import SimpleNamespace as N
    from app import detect
    sent, runs = [], []
    old, detect.post = detect.post, lambda port, path, body: sent.append(body["boxes"])
    try:
        w = detect.Worker.__new__(detect.Worker)
        w.models, w.error = {"tiny": lambda *a: runs.append(1) or []}, ""
        cam = N(see=lambda b: None, who=None, flag=False, zones=None, told={}, found=None, active_zones=lambda: [], out=N(zoom=N(box=lambda b: b), full=b"x", t=time.time(), live=True, w=2, h=2, source=None),
                c={"track": {"on": False}, "ai_far": False, "ai_types": ["person", "vehicle"], "ai_source": "motion", "ai_rate": 5, "ai_model": "tiny", "ai_confidence": 50})

        def one():
            w._one(cam, 1, [detect.Tracker(), 0, 0, [], time.time() + 99, 0])
        one()
        assert not runs
        cam.flag = True
        one()
        assert runs == [1]
        cam.c["ai_source"] = "wyze"
        sent.clear()
        one()
        assert not sent
        cam.told = {"vehicle": time.time() + 9, "animal": time.time() + 9}
        one()
        assert [b["type"] for b in sent[0]] == ["vehicle"] and runs == [1]
        cam.c["track"] = {"on": True}                                              # tracking needs positions: use the model here in each case
        one()
        cam.c["ai_source"], cam.flag, cam.c["ai_types"] = "motion", False, []
        one()
        assert runs == [1] * 3
    finally:
        detect.post = old


def test_newest():
    """A slow server skips pictures. It does not collect them."""
    shown, n = [], iter(range(1, 41))

    def read():
        time.sleep(.01)
        return next(n, None)

    def show(f):
        shown.append(f)
        time.sleep(.05)
    video.newest(read, show)
    assert 5 < len(shown) < 14 and shown == sorted(shown) and shown[-1] == 40


def test_local_ptz():
    import asyncio, io
    from types import SimpleNamespace as N
    from app.camera import Camera
    from app.sources import Go2rtcSession
    assert all(models.PTZ[m] in models.paths(m) for m in models.PTZ)
    ses = Go2rtcSession.__new__(Go2rtcSession)
    ses.rx, ses.first = N(stdin=io.BytesIO()), 1

    async def run():
        cam = Camera.__new__(Camera)
        cam.c, cam.cfg = {**CAMERA, "kind": "wyze", "model": "HL_PAN3", "path": "auto"}, N(save=lambda: None)
        cam.path_no, cam.turn, cam.session, cam.loop = 0, None, ses, asyncio.get_running_loop()
        cam.out = N(look=N(direction=lambda d: d), motion=N(mute=0))
        cam.view_until, cam.c["view_time"] = 0, 60
        assert cam.has_ptz
        cam.ptz("move-position", {"direction": "left"})
        await asyncio.sleep(0.7)
        cam.ptz("stop-move-position", {})
        await asyncio.sleep(0.6)
        assert ses.rx.stdin.getvalue() == b"1 0\n0 0\n"                             # a Pan v3 turns until it gets the stop
        cam.ptz("move-position", {"direction": "down"})
        await asyncio.sleep(0.1)
        cam.ptz("stop-move-position", {})
        assert ses.rx.stdin.getvalue().endswith(b"0 0\n0 2\n0 0\n")
        cam.c["ptz_speed"] = 9
        cam.ptz("move-position", {"direction": "left"})
        await asyncio.sleep(0.1)
        cam.ptz("stop-move-position", {})
        assert ses.rx.stdin.getvalue().endswith(b"0 0\n1 0 9\n0 0\n")
        cam.ptz("move-position", {"direction": "left", "speed": 5})                  # a move by time always has the same speed
        cam.ptz("stop-move-position", {})
        cam.c["ptz_speed"], cam.turning, cam.pulse, cam.who = 5, None, None, None
        cam.c["zoom"] = "off"
        for to in ("left up", "up left", "right down", "down", None):                # both axes at the same time, one command for each change
            cam.move(to, 0, 0, 0)
            await asyncio.sleep(0.05)
        assert ses.rx.stdin.getvalue().endswith(b"0 0\n1 1\n2 2\n0 2\n0 0\n")
        cam.c["model"] = "HL_PAN2"                                                   # one command = one step
        cam.ptz("move-position", {"direction": "right"})
        await asyncio.sleep(0.7)
        cam.ptz("stop-move-position", {})
        assert ses.rx.stdin.getvalue().endswith(b"0 0\n2 0\n2 0\n0 0\n")

        cam.c["model"], cam.out.zoom, cam.out.live = "HL_PAN3", Zoom(640, 360), True
        cam.turning = cam.pulse = cam.who = None
        cam.c["zoom"] = "off"
        ses._log(N(stdout=[b"ptz: at 90 200\n", b"delay: 2.5 14 3.1\n"]))
        assert (ses.at, ses.late, ses.rate, ses.real) == ((90, 200), 2.5, 14, 3.1)
        other = object.__new__(type(ses))                              # a camera that never tells its position is not "deaf"
        other._log(N(stdout=[b"ptz: no position: timeout\n"]))
        ses._log(N(stdout=[b"ptz: no position: timeout\n"]))
        assert ses.deaf and not other.deaf
        stops, cam.stop = [], lambda: stops.append(1)
        cam.turning = "left"
        cam.no_motor(time.time())
        cam.no_motor(time.time())                                                              # one time in a minute
        assert stops == [1] and cam.turning == ""
        ses._log(N(stdout=[b"ptz: at 90 200\n"]))
        assert not ses.deaf
        del cam.stop
        cam.turning = None
        gate = cam.here()
        assert cam.c["places"][str(gate)]["at"] == [90, 200] == [*cam.motor_at()]
        cam.c["pan_time"], cam.lessons = .2, {}
        for h, v in ((-1, 1), (1, -1)):                                              # two cameras with opposite numbers
            cam.c["senses"], ses.at, ses.at_time = {}, (90, 200), time.time()
            cam.lessons = {}
            cam.center(.9, .25)                                                      # not known: by time, in the correct direction
            await cam.pulse
            assert ses.rx.stdin.getvalue().endswith(b"2 0\n0 0\n0 1\n0 0\n")
            ses.at, ses.at_time = (90 - 9 * v, 200 + 20 * h), time.time() + 1        # the camera tells the new position
            cam.center(.6, .5)
            await asyncio.sleep(.1)
            assert cam.c["senses"] == {"h": h, "v": v} and ses.rx.stdin.getvalue().endswith(b"\ngo %d %d\n" % (90 - 9 * v, 200 + 30 * h))
            cam.pulse.cancel()
        ses.at_time = time.time()
        cam.ptz("move-position", {"direction": "right"})
        cam.ptz("stop-move-position", {})
        cam.ptz("move-position", {"direction": "left"})                              # the start is not known: learn nothing
        cam.ptz("stop-move-position", {})
        ses.at, ses.at_time = (90, 230), time.time() + 9
        cam._learn()
        assert cam.c["senses"] == {"h": 1, "v": -1}
        cam.c["senses"], cam.lessons, cam.at, ses.at = {"h": -1, "v": 1}, {}, (90, 200), (90, 200)
        cam.center(.9, .25)                                                          # right and up: exact, with no time
        await asyncio.sleep(.1)
        assert ses.rx.stdin.getvalue().endswith(b"\ngo 76 160\n") and cam.here() != gate
        cam.to_place(gate)
        await cam.pulse
        assert ses.rx.stdin.getvalue().endswith(b"\ngo 90 200\n") and cam.here() == gate
        cam.out.look.direction = lambda d: {"left": "right", "right": "left"}.get(d, d)
        cam.center(.9, .5)                                                           # mirrored picture
        await asyncio.sleep(.1)
        assert ses.rx.stdin.getvalue().endswith(b"\ngo 90 240\n")
        ses.at_time = 0
        ses.locate = lambda: ses._log(N(stdout=[b"ptz: at 80 10\n"]))                 # the Wyze app moved it
        await cam.locate()
        assert cam.motor_at() == (80, 10)
        cam.center(1, .5)
        await asyncio.sleep(.1)
        assert ses.rx.stdin.getvalue().endswith(b"\ngo 80 60\n")
        cam.center(0, .5)
        cam.pulse.cancel()
        async def last(line):
            await asyncio.sleep(.1)
            assert ses.rx.stdin.getvalue().endswith(line)
        cam.spots = []
        cam.go_home()                                                                # no home position: the camera knows its start position
        await last(b"\nhome\n")
        ses.at = (70, 30)
        cam.preset({"home": "set"})
        ses.at = (80, 90)
        there = cam.here()
        cam.preset({"home": "go"})
        await last(b"\ngo 70 30\n")
        cam.go_home(protect=0)                                                       # Protect has no home position
        await last(b"\ngo 70 30\n")
        cam.go_home(protect=there)                                                   # a new one from Protect
        await last(b"\ngo 80 90\n")
        ses.at = (10, 20)
        cam.preset({"home": "set"})
        ses.at = (80, 90)
        cam.go_home(protect=there)                                                   # the last change was here
        await last(b"\ngo 10 20\n")
        assert not cam.away
        cam.center(1, .5)
        assert cam.away
        cam.pulse.cancel()
        cam.c["path"] = "webrtc"                                                     # no commands on this path
        assert not cam.has_ptz
    asyncio.run(run())


def test_zoom_no_motor(tmp_path):
    """Digital zoom on a camera with no motor: Protect gets a PTZ model, and pan moves in the picture."""
    import asyncio
    from types import SimpleNamespace as N
    from app.camera import Camera
    from app.unifi_ai import UnifiCam

    async def run():
        moves = []
        cam = object.__new__(Camera)
        cam.pulse, cam.who, cam.manual, cam.followed = None, None, 0, 0
        cam.turning, cam.spots, cam.view_until, cam.talk = None, [], 0, None
        cam.out = N(zoom=N(scale=1, point=lambda x, y: (x, y), aim=lambda *a: moves.append(a), move=lambda *a: moves.append(a), home=lambda: moves.append("home")))
        cam.c = {**CAMERA, "id": "x", "kind": "blink", "model": "owl", "vmac": "02:00:00:00:00:01", "name": "n"}
        args = lambda: UnifiCam(cam, "1.1.1.1", "2.2.2.2", str(tmp_path / "u"), "rtsp://x", "http://x").command()
        assert not cam.controls and "--ptz" not in args() and "UVC G6 Instant" in args()
        cam.move("left", -1, 0, 0)
        assert moves == []
        cam.c = clean_camera(cam.c, {"zoom": "on"})
        assert cam.controls and not cam.has_ptz and "--ptz" in args() and "UVC G5 PTZ" in args()
        cam.move("left", -1, 0, 0)
        cam.move(None, 0, 0, 1)
        cam.go_home()
        cam.center(.2, .7)                                                             # a click zooms in at that point
        assert moves == [(-1, 0, 0), (0, 0, 1), "home", (2, .2, .7)]
        assert "--zoom-ratio" in args()
        cam.c = clean_camera({**cam.c, "kind": "virtual"}, {"zoom": "off"})
        assert cam.has_ptz and not cam.digital and cam.controls
    asyncio.run(run())


def test_busy_encoder(monkeypatch):
    """If the encoder is too slow, it loses pictures, but each picture and the sound keep the real time."""
    import struct, subprocess, sys
    from app import video
    from app.config import CAMERA
    slow = ("import sys,struct,os,time,threading\n"
            "a=int(sys.argv[1]); heard=[0]\n"
            "def ear():\n"
            "    while b:=os.read(a,65536): heard[0]+=len(b)\n"
            "threading.Thread(target=ear,daemon=True).start()\n"
            "f=sys.stdin.buffer; f.read(32); t=time.time()\n"
            "for i in range(26):\n"
            "    n,k=struct.unpack('<IQ',f.read(12)); f.read(n); print(k,round((time.time()-t)*15,1),round(heard[0]/32000*15,1),flush=True); time.sleep(1.5 if i==5 else .2)\n")
    got = []

    def spawn(cmd, **kw):
        p = subprocess.Popen([sys.executable, "-c", slow, str(kw["pass_fds"][0])], bufsize=0, stdout=subprocess.PIPE, **kw)
        got.append(p)
        return p
    monkeypatch.setattr(video, "spawn", spawn)
    out = video.Output({**CAMERA, "_w": 640, "height": 360, "fps": 15, "name": "x", "protocol": "unifi"}, "x", lambda z: None)
    try:
        while not got:
            time.sleep(.01)
        rows = [tuple(map(float, got[0].stdout.readline().split())) for _ in range(26)]
    finally:
        out.running = False
        got[0].kill()
        out.close()
    assert all(b[0] > a[0] for a, b in zip(rows, rows[1:])) and rows[-1][0] > 70
    assert max(now - k for k, now, _ in rows[9:]) < 8 and out.lost > .5             # also soon after the stop of 1.5 s
    assert all(abs(sound - k) < 6 for k, _, sound in rows[10:])


def test_waiting(tmp_path):
    from app.unifi_ai import waiting
    (tmp_path / "tcp").write_text("  sl  local_address rem_address   st tx_queue rx_queue\n"
                                  "   0: 280AA8C0:C350 020AA8C0:1D7E 01 0003D090:00000000 01:00000014 00000000 0 0 1\n"
                                  "   1: 290AA8C0:C350 020AA8C0:1D7E 01 000FFFFF:00000000 01:00000014 00000000 0 0 1\n")
    assert waiting("192.168.10.40", "192.168.10.2", tmp_path / "tcp") == 250000
    assert waiting("192.168.10.42", "192.168.10.2", tmp_path / "tcp") == 0 == waiting("192.168.10.40", "192.168.10.2", tmp_path / "none")


def test_yield_cpu():
    import os, threading
    from app.detect import yield_cpu
    got = []
    t = threading.Thread(target=lambda: (yield_cpu(), got.append(os.getpriority(os.PRIO_PROCESS, 0))))
    t.start(); t.join()
    assert got[0] >= 15 > os.getpriority(os.PRIO_PROCESS, 0)


def test_encoder_pause(tmp_path, monkeypatch):
    """The real encoder continues after a stop of 4 s, with sound. If it hangs, a new one starts."""
    import json, os, signal, subprocess
    from app import video
    from app.config import CAMERA
    mtx = os.environ.get("MEDIAMTX")
    if not mtx:
        pytest.skip("needs MediaMTX")
    (tmp_path / "m.yml").write_text(json.dumps({"rtspAddress": ":18754", "rtspTransports": ["tcp"], "rtmp": False, "hls": False, "webrtc": False, "srt": False, "paths": {"all_others": {}}}))
    server, got, real = subprocess.Popen([mtx, str(tmp_path / "m.yml")], stdout=subprocess.DEVNULL), [], video.spawn
    time.sleep(.7)
    monkeypatch.setattr(video, "spawn", lambda cmd, **kw: (got.append(real(cmd, **kw)), got[-1])[1])
    monkeypatch.setattr(video.Output, "HANG", 6)
    out = video.Output({**CAMERA, "_w": 640, "height": 360, "fps": 30, "name": "x", "protocol": "unifi"}, "rtsp://127.0.0.1:18754/x", lambda z: None)

    def until(ok, limit):
        end = time.time() + limit
        while not ok():
            assert time.time() < end
            time.sleep(.05)
    try:
        until(lambda: out.ok, 10)
        got[0].send_signal(signal.SIGSTOP)
        time.sleep(4)
        got[0].send_signal(signal.SIGCONT)
        now = time.time()
        until(lambda: out.ok > now + 1.5, 4)
        assert len(got) == 1                                 # the same encoder continues
        got[0].send_signal(signal.SIGSTOP)
        until(lambda: len(got) == 2, 10)
    finally:
        out.close()
        server.terminate()


@pytest.mark.parametrize("most", (0, .4))
def test_groups_of_pictures(most):
    """The network brings 5 pictures together. The app shows each one at its regular time."""
    shown, start = [], time.monotonic()

    def read(n=iter(range(1, 101))):
        k = next(n, None)
        if k:
            time.sleep(max(0, start + (k + 4) // 5 * .15 - time.monotonic()))       # 33 pictures per second
        return k
    waits = []
    video.newest(read, lambda f: shown.append((f, time.monotonic())), lambda: most, lambda p: waits.append(p.wait))
    if not most:
        assert max(waits) == 0 and max(t - start - f * .03 for f, t in shown if f > 40) < .2
        return
    late = [(f, t) for f, t in shown if f > 40]
    steps = [b[1] - a[1] for a, b in zip(late, late[1:-3])]
    assert len(late) > 55 and max(steps) < .08
    assert max(t - start - f * .03 for f, t in late) < .35


def test_second_stream():
    from app.config import CAMERA, second
    assert second(CAMERA) == (1280, 720, 1500) and second({**CAMERA, "small": 360}) == (640, 360, 500)
    assert second({**CAMERA, "height": 720}) == (640, 360, 500) and second({**CAMERA, "bitrate": 800}) == (1280, 720, 500)
    assert second({**CAMERA, "bitrate": 300})[2] == 300


def test_next_picture():
    """The encoder takes a picture when it comes. If the camera sends too many, it leaves out some."""
    import threading
    from types import SimpleNamespace as N

    def run(camera, fps, secs=2):
        out = video.Output.__new__(video.Output)
        out.fps, out.count, out.fresh, out.slot, out.t = fps, 0, threading.Condition(), b"x", time.time()
        start, n, seen, got, stop = time.monotonic(), 0, 0, [], N(on=True)

        def feed():
            k = 0
            while stop.on:
                k += 1
                time.sleep(max(0, start + k / camera - time.monotonic()))
                with out.fresh:
                    out.count += 1
                    out.t = time.time()
                    out.fresh.notify_all()
        t = threading.Thread(target=feed)
        t.start()
        while time.monotonic() - start < secs:
            n, new = out._next(start, n, seen)
            got.append((n, new - seen, time.monotonic() - start))
            seen = new
        stop.on = False
        t.join()
        assert all(b[0] > a[0] for a, b in zip(got, got[1:])) and all(abs(t - n / fps) < 1.1 / fps for n, _, t in got)
        return got
    same = run(20, 20)
    assert 37 < len(same) < 42 and all(k == 1 for _, k, _ in same)                 # each picture one time
    assert 27 < len(run(30, 15)) < 33 and 28 < len(run(20, 15)) < 33               # not more than the user wants
    assert 27 < len(run(15, 20)) < 33                                              # no picture two times
    assert len(run(2, 20)) > 15                                                    # a slow camera: the stream does not stop


def test_camera_messages():
    from app.receiver import shape
    assert shape(b'{"cmd": "event", "props": {"camera-position::now": {"horizontal": 5}}, "token": "SECRET"}') == "cmd=event props.camera-position::now.horizontal token"
    assert "not JSON" in shape(b"\x00\xff") and "not JSON" in shape(b"SECRET")


def test_data_rate(monkeypatch):
    from app import video
    p, now = video.Paced(), [100.0]
    monkeypatch.setattr(video.time, "monotonic", lambda: now[0])
    for _ in range(202):
        p.weigh(12500)
        now[0] += .1
    assert 950 < p.kbit < 1050


def test_wyze_tracking():
    """The tracking button of Protect changes the setting of the camera itself. This server then does not look for people to follow."""
    import asyncio
    from types import SimpleNamespace as N
    from app import models
    from app.camera import Camera
    from app.wyze import Wyze, WyzeError

    async def run():
        sent, calls, fail = [], [], []
        cam = object.__new__(Camera)
        cam.path_no, cam.cfg, cam.session = 0, N(save=lambda: None), N(first=0, send=lambda m: sent.append((m["action"], m["params"])))

        async def track(*a):
            if fail:
                raise WyzeError("no")
            calls.append(a)
        cam.wyze = N(track=track)

        def use(model, **new):
            cam.c = clean_camera({**CAMERA, "kind": "wyze", "model": model, "mac": "x"}, new)
        use("HL_PAN3")
        cam.wyze_track()
        assert models.wyze_tracks(cam.c) and not sent                      # off at the start: leave the setting of the Wyze app
        cam.c["track"] = {"on": True, "zoom": True}
        cam.wyze_track()
        assert not sent and not cam.c["track_sent"]                        # not connected: later
        cam.session.first = 1
        cam.wyze_track(), cam.wyze_track()
        cam.c["track"]["on"] = False
        cam.wyze_track()
        assert sent == [("camera-position::track", {"on": True}), ("camera-position::track", {"on": False})]
        cam.c["track"]["on"] = True
        cam.wyze_track()
        cam.c["follow_by"] = "app"                                         # not two at the same time
        cam.wyze_track()
        assert sent[-1][1] == {"on": False} and not models.wyze_tracks(cam.c)
        use("ME_WCO3", track={"on": True})
        fail.append(1)
        cam.wyze_track()
        await cam.track_job
        cam.wyze_track()
        assert cam.track_error and not calls and not cam.c["track_sent"]   # try again after a minute
        fail.clear()
        cam.track_at = 0
        cam.wyze_track()
        await cam.track_job
        assert calls == [("x", "ME_WCO3", True)] and cam.c["track_sent"] and not cam.track_error
        assert not models.wyze_tracks({**CAMERA, "kind": "virtual"})

        w, asked = object.__new__(Wyze), []

        async def device(*a):
            asked.append(a)
        w._device = device
        await w.track("x", "ME_WCO3", True)
        assert asked == [("/action/run_action", "x", "ME_WCO3", {"name": "camera-pnt", "properties": [{"prop": "tracking-ai", "value": True}]})]
    asyncio.run(run())


def test_sound_does_not_wait_for_pictures(monkeypatch):
    """ffmpeg can take no more pictures until it gets more sound. The sound must continue, or both wait forever."""
    import subprocess, sys, threading
    from app import gpu, video
    from app.config import CAMERA
    fake = """
import os, sys
fd, fps, size, heard = int(sys.argv[1]), 30, 640 * 360 * 3 // 2 + 12, 0
sys.stdin.buffer.read(32)
for n in range(60):
    sys.stdin.buffer.read(size)
    while heard < (n + 5) / fps * 32000:                      # 5 pictures ahead
        heard += len(os.read(fd, 4096))
print("good", flush=True)
"""
    got, real = [], video.spawn
    monkeypatch.setattr(gpu, "chip", lambda: None)
    monkeypatch.setattr(video, "spawn", lambda cmd, **kw: (got.append(real([sys.executable, "-c", fake, str(kw["pass_fds"][0])], stdout=subprocess.PIPE, **kw)), got[-1])[1])
    out = video.Output({**CAMERA, "_w": 640, "height": 360, "fps": 30, "name": "x", "protocol": "unifi"}, "x", lambda z: None)
    try:
        while not got:
            time.sleep(.01)
        stop = threading.Timer(8, got[0].kill)
        stop.start()
        assert got[0].stdout.readline() == b"good\n"
    finally:
        stop.cancel()
        out.running = False
        out.close()
