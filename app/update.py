"""Updates: look for a new image on GitHub, and ask the "updater" container (Watchtower) to install it.

This app has no access to Docker. Only the updater has it, and it accepts only requests with the token from the compose file.
"""
import asyncio, logging, os, time
from datetime import datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import aiohttp

log = logging.getLogger("update")
REVISION = os.environ.get("REVISION", "")
IMAGE = os.environ.get("UPDATE_IMAGE", "daviied/wyze-protect-bridge")
REGISTRY = os.environ.get("UPDATE_REGISTRY", "https://ghcr.io")
UPDATER = os.environ.get("UPDATER_URL", "http://updater:8080")
TOKEN = os.environ.get("UPDATE_TOKEN", "")
EVERY, HOUR, GIVE_UP = 6 * 3600, 3, 900                   # automatic updates: between 3:00 and 4:00


class UpdateError(ValueError):
    pass


class Updater:
    def __init__(self, cfg, now=None):
        self.cfg, self.now = cfg, now or (lambda: datetime.now(ZoneInfo(cfg["timezone"])))
        self.latest, self.date, self.checked, self.error, self.asked, self.tried = "", "", 0, "", 0, None

    @property
    def new(self):
        return bool(REVISION and self.latest and self.latest != REVISION)

    def status(self):
        busy = bool(self.asked and time.time() - self.asked < GIVE_UP)
        error = self.error or ("The update did not finish. Look at the log of the container “updater”" if self.asked and not busy else "")
        return {"version": REVISION[:7], "latest": self.latest[:7], "date": self.date, "checked": self.checked, "new": self.new,
                "can": bool(TOKEN), "auto": self.cfg["auto_update"], "busy": busy, "error": error}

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
            raise UpdateError(self.error)

    async def install(self):
        if not TOKEN:
            raise UpdateError("The compose file has no updater. The README shows the lines to add")
        if self.asked and time.time() - self.asked < GIVE_UP:
            raise UpdateError("The update already runs")
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
                async with s.post(f"{UPDATER}/v1/update", params={"image": f"{urlsplit(REGISTRY).netloc}/{IMAGE}", "async": "true"},
                                  headers={"Authorization": f"Bearer {TOKEN}"}) as r:
                    if r.status == 401:
                        raise UpdateError("The updater refused the token. UPDATE_TOKEN and WATCHTOWER_HTTP_API_TOKEN must be the same")
                    if r.status not in (200, 202):
                        raise UpdateError(f"The updater answered with an error ({r.status})")
        except (aiohttp.ClientError, asyncio.TimeoutError):
            raise UpdateError("The container “updater” does not answer")
        self.asked, self.error = time.time(), ""
        log.info("update to %s asked", self.latest[:7] or "the newest version")

    async def step(self):
        """Automatic: one try each night, only if there is a new version."""
        now = self.now()
        at_night = self.cfg["auto_update"] and TOKEN and now.hour == HOUR and self.tried != now.date()
        if at_night or time.time() - self.checked > EVERY:
            await self.check()
        if at_night:
            self.tried = now.date()
            if self.new:
                await self.install()

    async def run(self):
        await asyncio.sleep(20)
        while True:
            try:
                await self.step()
            except UpdateError as e:
                self.error = str(e)
                await asyncio.sleep(1200)
            except Exception:
                log.exception("update")
            await asyncio.sleep(300)
