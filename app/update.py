"""Looks for a new image on GitHub. The app cannot install it: a container cannot replace itself."""
import asyncio, logging, os, time

import aiohttp

log = logging.getLogger("update")
REVISION = os.environ.get("REVISION", "")
IMAGE = os.environ.get("UPDATE_IMAGE", "daviied/wyze-protect-bridge")
REGISTRY = os.environ.get("UPDATE_REGISTRY", "https://ghcr.io")
EVERY = 6 * 3600


class Updates:
    def __init__(self):
        self.latest, self.date, self.checked, self.error = "", "", 0, ""

    def status(self):
        return {"version": REVISION[:7], "latest": self.latest[:7], "date": self.date, "checked": self.checked, "error": self.error,
                "new": bool(REVISION and self.latest and self.latest != REVISION)}

    async def check(self):
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20), raise_for_status=True) as s:
                async with s.get(f"{REGISTRY}/token", params={"scope": f"repository:{IMAGE}:pull"}) as r:
                    token = (await r.json())["token"]
                async with s.get(f"{REGISTRY}/v2/{IMAGE}/manifests/latest", headers={
                        "Authorization": f"Bearer {token}", "Accept": "application/vnd.oci.image.index.v1+json"}) as r:
                    about = (await r.json(content_type=None)).get("annotations") or {}
            self.latest, self.date = about["org.opencontainers.image.revision"], about.get("org.opencontainers.image.created", "")
            self.checked, self.error = int(time.time()), ""
        except (aiohttp.ClientError, asyncio.TimeoutError, KeyError, ValueError) as e:
            log.warning("no answer about updates: %s", type(e).__name__)
            self.error = "GitHub gave no answer about updates. Try again later"
            raise ValueError(self.error)

    async def run(self):
        await asyncio.sleep(20)
        while True:
            try:
                await self.check()
            except ValueError:
                pass
            await asyncio.sleep(EVERY)
