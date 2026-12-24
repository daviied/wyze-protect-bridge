"""Search for Wyze cameras in another network, with simulated cameras on 127.0.0.x."""
import asyncio, base64, hashlib, hmac, os, shutil, socket, threading
import pytest
from app import find
from app.config import Config

G2R = shutil.which(os.environ.get("GO2RTC", "go2rtc"))


def camera(ip, uid, enr, mac):
    """Answers only to a search message that is signed for this camera."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind((ip, 32761))
    key = base64.b64encode(hashlib.sha256((enr + mac.upper()).encode()).digest()[:6]).decode().replace("+", "Z").replace("/", "9").replace("=", "A")

    def run():
        while True:
            try:
                d, who = s.recvfrom(2048)
            except OSError:
                return
            if d[:2] == b"\x51\xcc" and hmac.new((uid + key).encode(), d[:32], "sha1").digest() == d[32:52]:
                s.sendto(d, who)
    threading.Thread(target=run, daemon=True).start()
    return s


def test_networks():
    assert find.networks(" 192.168.20.7/24, 10.0.0.0/25 192.168.20.0/24") == "192.168.20.0/24, 10.0.0.0/25" and find.networks("") == ""
    for bad in ("x", "8.8.8.0/24", "192.168.0.0/16", "192.168.20.0/24; rm", "::1/128"):
        with pytest.raises(ValueError):
            find.networks(bad)


@pytest.mark.skipif(not G2R, reason="needs go2rtc")
def test_find(tmp_path, monkeypatch):
    monkeypatch.setattr(find, "GO2RTC", G2R)
    dev = {m: {"ip": "192.168.10.5", "uid": u * 20, "enr": "key" + u, "mac": m.lower(), "dtls": True} for m, u in (("AA01", "A"), ("AA02", "B"), ("AA03", "C"))}
    cams = [camera("127.0.0.41", "A" * 20, "keyA", "aa01"), camera("127.0.0.42", "B" * 20, "keyB", "aa02")]

    async def run():
        cfg = Config(str(tmp_path / "c.json"))
        f = find.Finder(cfg)
        cfg.d["camera_net"] = find.networks("127.0.0.40/29")
        assert await f.search(dev) == {"AA01": "127.0.0.41", "AA02": "127.0.0.42"}
        assert Config(cfg.path)["found"] == cfg["found"] and len(cfg["found"]) == 2
        cams[0].close()
        cams.append(camera("127.0.0.44", "A" * 20, "keyA", "aa01"))                 # the camera has a new address
        await f.lost("AA01", dev["AA01"])                                           # too early after the last search
        assert cfg["found"]["AA01"] == "127.0.0.41"
        f.last = 0
        await f.lost("AA01", dev["AA01"])
        assert cfg["found"] == {"AA01": "127.0.0.44", "AA02": "127.0.0.42"}
    asyncio.run(run())
    for s in cams:
        s.close()
