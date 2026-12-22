"""Face identification with the real models. FACE_PHOTOS has two pictures of one person and one of another."""
import asyncio, json, os, time

import numpy as np
import pytest
from aiohttp import ClientSession, CookieJar, web
from PIL import Image

from tests.test_e2e import H

P, M = os.environ.get("FACE_PHOTOS", ""), os.environ.get("FACE_MODELS", "/opt/models")
pytestmark = pytest.mark.skipif(not (P and os.path.exists(f"{M}/sface.onnx")), reason="needs the face models and photos")


def frame(name, w=1280, h=720):
    im = Image.new("RGB", (w, h), (90, 90, 90))
    if name:
        p = Image.open(f"{P}/{name}.jpg").convert("RGB")
        im.paste(p.resize((int(p.width * 600 / p.height), 600)), (300, 60))
    y, u, v = im.convert("YCbCr").split()
    return y.tobytes() + u.resize((w // 2, h // 2)).tobytes() + v.resize((w // 2, h // 2)).tobytes()


def test_faces(tmp_path):
    from app.faces import Faces
    f = Faces(str(tmp_path / "faces" / "people.json"), lambda: [])
    data = {n: open(f"{P}/{n}.jpg", "rb").read() for n in ("obama", "obama2", "biden")}
    f.photo(" Person  A ", data["obama"])
    for bad, text in ((b"x", "not a picture"), (b"", "not a picture")):
        with pytest.raises(ValueError, match=text):
            f.photo("B", bad)
    with pytest.raises(ValueError, match="name"):
        f.photo("  ", data["biden"])
    t = time.time()
    for n, dt in (("obama2", 0), (None, 1), ("biden", 2)):
        f.look("Door", frame(n), 1280, 720, t + dt)
    assert f.state()["seen"] == []                                                 # one result is not a visit
    for n, dt in (("obama2", 3), ("biden", 4)):
        f.look("Door", frame(n), 1280, 720, t + dt)
    assert [(s["name"], s["camera"]) for s in f.state()["seen"]] == [("", "Door"), ("Person A", "Door")]
    sid = f.state()["seen"][0]["id"]
    assert f.image(sid)[:2] == b"\xff\xd8" and "biden" not in open(f.path).read()
    f.name(sid, "Person B")
    assert {s["name"] for s in f.state()["seen"]} == {"Person A", "Person B"}
    f.look("Door", frame("obama2"), 1280, 720, t + 200)                           # a new visit
    f.look("Door", frame("obama2"), 1280, 720, t + 201)
    assert len(f.state()["seen"]) == 3
    f.close()
    assert os.stat(f.path).st_mode & 0o777 == 0o600
    g = Faces(f.path, lambda: [])                                                  # after a restart
    assert [p["name"] for p in g.state()["people"]] == ["Person A", "Person B"] and not g.state()["seen"]
    g.forget(g.state()["people"][0]["id"])
    assert len(json.load(open(f.path))) == 1
    g.forget()
    assert not os.path.exists(f.path) and not g.state()["people"]
    g.close()


def test_api(tmp_path, monkeypatch):
    from app import main
    from app.config import Config
    for k, v in (("SHARED", True), ("PORT", 18990), ("RTSP", 18594), ("API", 19994), ("ONVIF", 18995)):
        monkeypatch.setattr(main, k, v)
    asyncio.run(asyncio.wait_for(flow(main, Config(str(tmp_path / "config.json"))), 60))


async def flow(main, cfg):
    from types import SimpleNamespace as N
    runner = web.AppRunner(main.make_app(cfg))
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 18990).start()
    try:
        async with ClientSession(cookie_jar=CookieJar(unsafe=True)) as s:
            async def call(m, path, status=200, **kw):
                async with s.request(m, "http://127.0.0.1:18990/api/" + path, headers=H, **kw) as r:
                    assert r.status == status, await r.text()
                    return await r.json() if "json" in r.content_type else await r.read()
            await call("GET", "faces", 401)
            await call("POST", "setup", json={"password": "longenough"})
            assert not (await call("GET", "faces"))["on"]                         # off at first
            await call("POST", "faces/photo?name=A%20B", data=open(f"{P}/obama.jpg", "rb").read())
            f = runner.app["m"].faces
            out = N(slot=frame("obama2"), t=0, w=1280, h=720, live=True)
            cam = N(out=out, flag=False, found=(0, ""), c={"id": "x", "name": "Door", "faces": True})
            f.cams = lambda: [cam]

            async def run(n=4):
                for _ in range(n):
                    out.t = time.time()
                    await asyncio.sleep(0.6)
                return [x["name"] for x in (await call("GET", "faces"))["seen"]]
            cam.flag = True
            assert await run() == []                                              # off
            await call("PUT", "faces", json={"on": True})
            cam.flag = False
            assert await run() == []                                              # no motion
            cam.flag = True
            assert await run(6) == ["A B"]
            st = await call("GET", "faces")
            assert (await call("GET", "faces/img/" + st["seen"][0]["id"]))[:2] == b"\xff\xd8"
            await call("GET", "faces/img/bad", 404)
            await call("DELETE", "faces/people/" + st["people"][0]["id"])
            await call("PUT", "faces", json={"on": False})
            assert await call("GET", "faces") == {"on": False, "error": "", "people": [], "seen": []}
    finally:
        await runner.cleanup()
