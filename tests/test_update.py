"""Updates with a simulated registry and a simulated updater. (A real update with Docker and Watchtower was done by hand.)"""
import asyncio
from datetime import datetime

import pytest
from aiohttp import web

from app import update


def test_update(monkeypatch):
    async def run():
        got, about, answer = [], {"org.opencontainers.image.revision": "b" * 40, "org.opencontainers.image.created": "2026-12-23T00:00:00Z"}, [202]

        async def manifest(req):
            assert req.headers["Authorization"] == "Bearer t"
            return web.json_response({"annotations": about}, content_type="application/vnd.oci.image.index.v1+json")

        async def install(req):
            got.append((req.headers["Authorization"], dict(req.query)))
            return web.Response(status=answer[0])
        app = web.Application()
        app.router.add_get("/token", lambda r: web.json_response({"token": "t"}))
        app.router.add_get("/v2/me/app/manifests/latest", manifest)
        app.router.add_post("/v1/update", install)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 18090).start()
        for k, v in (("REVISION", "a" * 40), ("IMAGE", "me/app"), ("REGISTRY", "http://127.0.0.1:18090"), ("UPDATER", "http://127.0.0.1:18090"), ("TOKEN", "")):
            monkeypatch.setattr(update, k, v)
        now = [datetime(2026, 12, 23, 12)]
        cfg = {"timezone": "UTC", "auto_update": False}
        u = update.Updater(cfg, lambda: now[0])
        await u.step()                                                 # only a check
        assert u.new and u.status()["latest"] == "b" * 7 and not u.status()["can"] and not got
        with pytest.raises(update.UpdateError, match="no updater"):
            await u.install()
        monkeypatch.setattr(update, "TOKEN", "secret")
        now[0] = datetime(2026, 12, 23, 3, 10)
        await u.step()                                                 # automatic is off
        assert not got
        cfg["auto_update"] = True
        now[0] = datetime(2026, 12, 23, 4, 0)
        await u.step()                                                 # not the time for it
        assert not got
        now[0] = datetime(2026, 12, 24, 3, 10)
        await u.step()
        assert got == [("Bearer secret", {"image": "127.0.0.1:18090/me/app", "async": "true"})] and u.status()["busy"]
        await u.step()                                                 # one try each night
        assert len(got) == 1
        with pytest.raises(update.UpdateError, match="already"):
            await u.install()
        u.asked -= update.GIVE_UP + 1
        assert not u.status()["busy"] and "did not finish" in u.status()["error"]
        answer[0] = 401
        with pytest.raises(update.UpdateError, match="token"):
            await u.install()
        about["org.opencontainers.image.revision"] = "a" * 40          # up to date: nothing to install
        now[0], n = datetime(2026, 12, 25, 3, 10), len(got)
        await u.step()
        assert not u.new and len(got) == n
        about.clear()
        with pytest.raises(update.UpdateError, match="no answer"):
            await u.check()
        await runner.cleanup()
        with pytest.raises(update.UpdateError, match="does not answer"):
            await u.install()
    asyncio.run(run())
