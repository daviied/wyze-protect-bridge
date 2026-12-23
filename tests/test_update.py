"""The update check with a simulated registry."""
import asyncio

import pytest
from aiohttp import web

from app import update


def test_update(monkeypatch):
    async def run():
        about = {"org.opencontainers.image.revision": "b" * 40, "org.opencontainers.image.created": "2026-12-23T00:00:00Z"}

        async def manifest(req):
            assert req.headers["Authorization"] == "Bearer t"
            return web.json_response({"annotations": about}, content_type="application/vnd.oci.image.index.v1+json")
        app = web.Application()
        app.router.add_get("/token", lambda r: web.json_response({"token": "t"}))
        app.router.add_get("/v2/me/app/manifests/latest", manifest)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 18090).start()
        for k, v in (("REVISION", "a" * 40), ("IMAGE", "me/app"), ("REGISTRY", "http://127.0.0.1:18090")):
            monkeypatch.setattr(update, k, v)
        u = update.Updates()
        assert not u.status()["new"]
        await u.check()
        assert u.status()["new"] and u.status()["latest"] == "b" * 7
        about["org.opencontainers.image.revision"] = "a" * 40
        await u.check()
        assert not u.status()["new"] and not u.status()["error"]
        about.clear()
        with pytest.raises(ValueError, match="no answer"):
            await u.check()
        await runner.cleanup()
        with pytest.raises(ValueError, match="no answer"):
            await u.check()
    asyncio.run(run())
