"""One camera: decides when it is live, runs the session, and reports motion."""
import asyncio, logging, time

from .config import HEIGHTS
from .schedule import mode_live
from .video import Output, Session
from .wyze import WyzeError

log = logging.getLogger("camera")
ROTATE = 50 * 60          # the Agora token is good for 60 minutes: change over before that
FIRST_FRAME = 45          # a sleeping camera needs some seconds before video starts
MOTION_FLAG = 15          # seconds that Protect sees "motion" after the last trigger
OUTPUT_KEYS = ("height", "fps", "bitrate")


class Viewers:
    """Finds a newly opened live view. Protect also keeps a permanent connection to record.

    Connections that stay open for `settle` seconds are the baseline. More connections than the
    baseline mean that a person opened a live view.
    """

    def __init__(self, settle=600):
        self.settle, self.base, self.changed, self.last = settle, 0, 0, 0

    def update(self, count, now):
        if count != self.last:
            self.last, self.changed = count, now
        if now - self.changed >= self.settle:
            self.base = count
        return count > self.base


class Camera:
    def __init__(self, cfg, c, wyze, rtsp):
        self.cfg, self.c, self.wyze, self.rtsp = cfg, c, wyze, rtsp
        self.out = self.session = self.next = None
        self.motion_until = self.view_until = self.flag_until = self.cooldown = 0
        self.motion_since = self.retry_at = self.fails = 0
        self.error, self.reason = "", "sleep"
        self.viewers, self.viewing = Viewers(), False
        self.listeners = set()          # ONVIF event subscriptions
        self.flag = False
        self.live_seconds, self.live_day, self.tick_at = 0, "", 0
        self.ptz_cmd = None
        self.starting = None
        self.loop = asyncio.get_running_loop()
        self.open_output()

    def open_output(self):
        self.out = Output({**self.c, "_w": HEIGHTS[self.c["height"]]}, f"{self.rtsp}/{self.c['id']}",
                          lambda: self.loop.call_soon_threadsafe(self.motion, "picture"))

    # ---- triggers
    def motion(self, source):
        now = time.time()
        self.flag_until = now + MOTION_FLAG
        if now >= self.cooldown or source == "wyze":
            if now >= self.motion_until:
                self.motion_since = now
            self.motion_until = now + self.c["hold"]
        self.update_flag()

    def wake(self, seconds=None):
        self.view_until = max(self.view_until, time.time() + (seconds or self.c["view_time"]))

    def sleep(self):
        self.view_until = self.motion_until = 0
        self.cooldown = time.time() + 30

    def update_flag(self):
        flag = time.time() < self.flag_until
        if flag != self.flag:
            self.flag = flag
            for q in self.listeners:
                q.put_nowait(flag)

    def viewer_count(self, n):
        viewing = self.viewers.update(n, time.time())
        if viewing and not self.viewing:
            log.info("%s: live view opened", self.c["name"])
        self.viewing = viewing

    def ptz(self, action, params):
        """Send a pan/tilt command. If the camera sleeps, wake it and send the last command later."""
        self.wake()
        msg = {"cmd": "run_action", "action": f"camera-position::{action}", "params": params}
        if self.session and self.session.first:
            self._send_ptz(msg)
        elif action != "stop-move-position":
            self.ptz_cmd = msg

    def _send_ptz(self, msg):
        self.tid = getattr(self, "tid", 0) % 65000 + 1
        self.out.motion.mute = time.time() + 4      # the turn is not motion
        self.session.send({**msg, "tid": self.tid, "ts": int(time.time() * 1000)})

    # ---- state
    def want(self, now):
        if mode_live(self.c, self.cfg):
            return "mode"
        if now < self.motion_until and now - self.motion_since > self.c["max_clip"]:
            self.motion_until, self.cooldown = 0, now + 60
        if now < self.motion_until:
            return "motion"
        if now < self.view_until or (self.viewing and self.c["wake_on_view"]):
            return "view"
        return "sleep"

    async def tick(self):
        now = time.time()
        self.update_flag()
        day = time.strftime("%F")
        if day != self.live_day:
            self.live_day, self.live_seconds = day, 0
        if self.session and self.tick_at:
            self.live_seconds += now - self.tick_at
        self.tick_at = now
        self.reason = self.want(now)
        if self.reason == "sleep":
            self.fails = self.retry_at = 0
            self.ptz_cmd = None
            return self.stop()
        s, n = self.session, self.next
        if s and (s.dead or (not s.first and now - s.started > FIRST_FRAME) or (s.first and self.out.source is s and now - self.out.t > 15)):
            self.fail(s.error or "No video from the camera")
            self.stop()
            return
        if s and s.first and self.out.source is s:
            self.error, self.fails = "", 0
            if self.ptz_cmd:
                self._send_ptz(self.ptz_cmd)
                self.ptz_cmd = None
        if n and n.first:                    # the new session has video: change over with no gap
            self.out.select(n, self.c["sensitivity"])
            self.session, self.next = n, None
            self.dispose(s)
        elif n and (n.dead or now - n.started > FIRST_FRAME):
            self.next = None
            self.retry_at = now + 60
            self.dispose(n)
        if self.starting is None and self.wyze.ready and now >= self.retry_at:
            if not self.session or (not self.next and now - self.session.started > ROTATE):
                self.starting = asyncio.create_task(self.start())

    async def start(self):
        try:
            info = await self.wyze.session(self.c["mac"], self.c["model"])
            if self.want(time.time()) == "sleep" or not self.out.running:
                return
            info["resolution"] = self.c["source"]
            s = Session(info, self.out.w, self.out.h, self.out.frame)
            if self.session:
                self.next = s
            else:
                self.session = s
                self.out.select(s, self.c["sensitivity"])
        except WyzeError as e:
            self.fail(str(e))
        except Exception as e:                                  # an API change must not stop the app
            log.exception("start failed")
            self.fail(f"Internal error: {type(e).__name__}")
        finally:
            self.starting = None

    def fail(self, msg):
        self.fails += 1
        self.error = msg
        self.retry_at = time.time() + min(120, 5 * 2 ** min(self.fails - 1, 5))
        log.warning("%s: %s", self.c["name"], msg)

    def dispose(self, s):
        if s:
            self.loop.run_in_executor(None, s.close)

    def stop(self):
        if self.session or self.next:
            self.out.select(None, 0)
            self.dispose(self.session)
            self.dispose(self.next)
            self.session = self.next = None

    async def update(self, c):
        old, self.c = self.c, c
        if any(old[k] != c[k] for k in OUTPUT_KEYS):
            self.stop()
            await self.loop.run_in_executor(None, self.out.close)
            self.open_output()
        else:
            self.out.motion.sens = c["sensitivity"]
            if old["source"] != c["source"] and self.session:
                self.session.send({"resolution": c["source"]})

    async def close(self):
        self.stop()
        await self.loop.run_in_executor(None, self.out.close)

    def status(self):
        state = "live" if self.out.live else "sleep" if self.reason == "sleep" else "waking"
        return {"state": state, "reason": self.reason, "motion": self.flag, "error": self.error,
                "live_minutes": round(self.live_seconds / 60), "stream_ok": time.time() - self.out.ok < 5,
                "readers": self.viewers.last}
