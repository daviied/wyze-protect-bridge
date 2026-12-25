"""One camera: decides when it is live, runs the session, and reports motion."""
import asyncio, logging, secrets, time
from datetime import datetime
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from . import models
from .config import HEIGHTS
from .schedule import is_day, mode_live
from .sources import BlinkSession, Go2rtcSession, VirtualSession
from .video import Output, Session
from .wyze import WyzeError
from .zoom import MOST, WHOLE

log = logging.getLogger("camera")
ROTATE = 50 * 60          # the Agora token is good for 60 minutes: change over before that
BLINK_FIRST = 120          # Blink can need up to 2 minutes to start
TRACK_PAUSE = 10         # seconds without tracking after the user moved the camera
TRACK_WAIT = 3           # seconds between two motor moves: the video through the cloud is late
TRACK_HOME = 30          # seconds without a person, then go to the first saved position
FIRST_FRAME = 45          # a sleeping camera needs some seconds before video starts
TOLD = 30                 # seconds that a result of the Wyze AI is used
MOTION_FLAG = 15          # seconds that Protect sees "motion" after the last trigger
OUTPUT_KEYS = ("height", "small", "fps", "bitrate", "sound", "protocol", "encoder")
WAITS = {"low": 0, "auto": .4, "smooth": 1}      # seconds that a picture can wait, so that the movement is regular
STEADY = {"local": {"speed": 5}}      # for a move by time: the user set the time at this speed
WEAVE = 0.5                             # seconds for each direction in a diagonal move
WALK = 10                 # seconds that the person in the virtual camera walks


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


class Joins:
    """Finds an opened live view from the messages that Protect sends to a UniFi camera.

    Protect 7 sends some settings again when a viewer joins. Some messages have other causes, and one that comes
    again and again is not a person: it must not keep a camera on a battery awake.
    """
    OTHER = {"ubnt_avclient_hello", "ubnt_avclient_paramAgreement", "ubnt_avclient_time", "GetRequest", "NetworkStatus", "AnalyticsTest",
             "UpdateUsernamePassword", "UpdateFirmwareRequest", "Reboot", "ContinuousMove", "GetCurrentPosition", "Preset", "Home"}
    START, MOST = 60, 10                    # seconds after the connection with no result; uses of one message in an hour

    def __init__(self):
        self.times = {}

    def check(self, fn, now, since):
        if fn in self.OTHER or not since or now - since < self.START:
            return False
        t = self.times[fn] = [x for x in self.times.get(fn, []) if now - x < 3600]
        if not t or now - t[-1] > 5:        # some messages at the same time are one use
            t.append(now)
        return len(t) <= self.MOST


STEPPERS = "WYZECP1_JEF", "HL_PAN2"      # local path: one command is one step. The motor of the others turns until it gets a stop
VIEW = 100, 56           # degrees that the picture of a Cam Pan v3 shows
LATE = 2                 # seconds. If the video on the LAN comes this much later than at the start, connect again
SETTLE = 5               # seconds until the motor is at a saved position


class Camera:
    lessons = {}                                            # moves that can show the direction of the positions
    at = None                                               # position of the motor, if the camera tells it (local path)
    deaf_at = 0                                             # last new connection because of the motor
    track_at, track_job, track_error = 0, None, ""          # time of the next try
    away = False                                            # the user moved the camera away from the home position
    drive = place = None                                    # motor direction and its start time; the last preset
    checked, blocked = 0, False                             # last AI check; Protect does not want people

    def __init__(self, cfg, c, wyze, rtsp, signal_url="", blink=None, finder=None):
        self.cfg, self.c, self.wyze, self.rtsp, self.blink = cfg, c, wyze, rtsp, blink
        self.finder = finder
        self.span = (0, 0)                                  # last live session
        self.signal_url, self.signals = signal_url, {}      # one-time WebRTC data for go2rtc
        self.path_no = self.path_fails = 0
        self.found = (0, "", 0)                                # last AI detection: time, type
        self.walk_at, self.auto_at = 0, time.time()
        self.out = self.session = self.next = None
        self.motion_until = self.view_until = self.flag_until = self.cooldown = 0
        self.motion_since = self.retry_at = self.fails = 0
        self.error, self.reason = "", "sleep"
        self.viewers, self.viewing = Viewers(), False
        self.joins, self.protect_since = Joins(), 0  # UniFi mode: when Protect connected
        self.turn = None                            # repeats a pan/tilt command
        self.told = {}                              # what the AI of Wyze found, and until when to use it
        self.listeners = set()          # ONVIF event subscriptions
        self.flag = False
        self.live_seconds, self.live_day, self.tick_at = 0, "", 0
        self.ptz_cmd = self.turning = None
        self.starting = None
        self.battery, self.spots = None, []         # battery level, saved positions
        self.pulse = None                           # a motor move of a limited time
        self.manual = self.followed = self.pulse_end = 0      # times: last command from the user, last person, last motor move
        self.who = None                             # the person to follow
        self.light_off = None                       # the task that turns the light off
        self.lamp = None                            # called when the light changes
        self.color_seen, self.color_lit, self.color_job = 0, None, None     # color night vision
        self.zones, self.zone_until = None, {}  # motion zones from Protect, and until when each one has motion
        self.loop = asyncio.get_running_loop()
        self.open_output()

    def open_output(self):
        self.out = Output({**self.c, "_w": HEIGHTS[self.c["height"]]}, f"{self.rtsp}/{self.c['id']}",
                          lambda zones: self.loop.call_soon_threadsafe(self.motion, "picture", zones))
        self.out.zones = self.zones

    # ---- triggers
    def set_zones(self, zones):
        self.zones = self.out.zones = zones

    def active_zones(self):
        now, on = time.time(), dict(self.zone_until)
        return sorted(z for z in self.zones or {} if on.get("*", 0) > now or on.get(z, 0) > now)

    def motion(self, source, zones=("*",)):
        """"*" = the place is not known, for example motion from the cloud."""
        now = time.time()
        self.zone_until = {**self.zone_until, **{z: now + MOTION_FLAG for z in zones}}
        if source == "wyze":
            self.walk_at = self.auto_at = now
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
        if self.c["protocol"] == "unifi":        # Protect always has one connection for its recordings
            self.viewers.base = max(1, self.viewers.base)
            if time.time() - self.protect_since < Joins.START:      # the streams that Protect starts itself
                self.viewers.base = max(n, self.viewers.base)
        viewing = self.viewers.update(n, time.time())
        if viewing and not self.viewing:
            log.info("%s: live view opened", self.c["name"])
        self.viewing = viewing

    def protect_says(self, fn):
        """A message from Protect in the UniFi mode."""
        if self.c["wake_on_view"] and self.joins.check(fn, time.time(), self.protect_since):
            if time.time() > self.view_until:
                log.info("%s: live view opened (%s)", self.c["name"], fn)
            self.wake()

    def ptz(self, action, params, wake=True):
        """Send a pan/tilt command. If the camera sleeps, wake it and send the last command later."""
        if not self.has_ptz:
            return
        if wake:
            self.wake()
        if params.get("direction"):
            params = {**params, "direction": self.out.look.direction(self._ways(params["direction"]))}
            if self.path == "local":                          # the other cameras have no known speed value
                params = {"speed": self.c["ptz_speed"], **params}
        msg = {"cmd": "run_action", "action": f"camera-position::{action}", "params": params}
        if self.turn:
            self.turn.cancel()
            self.turn = None
        if self.session and self.session.first:
            if " " in params.get("direction", "") and self.path == "lake":
                self.turn = self.loop.create_task(self._weave(msg))
                return
            self._count(action, params)
            self._watch(action, params)
            if self.path == "local" and action == "move-position":
                self.turn = self.loop.create_task(self._hold(msg))
            else:
                self._send_ptz(msg)
        elif wake and action != "stop-move-position":
            if "direction" in params and self.path == "lake":
                msg["params"] = {**params, "direction": params["direction"].split()[0]}
            self.ptz_cmd = msg

    def _ways(self, to):
        """Two directions at the same time are possible only on the local path. The Solar Cam Pan changes between them, see _weave."""
        d = (to or "").split()
        return " ".join(sorted(d) if self.path in ("local", "lake", "virtual") else d[:1]) or None

    def _count(self, action, params):
        """The motor gives no position. Remember how long it turned after the last saved position."""
        now, m = time.time(), self.c["motor"]
        if self.drive:
            d, start, speed = self.drive
            turned = list(m["turned"])
            for axis, sign in ({"left": (0, -1), "right": (0, 1), "up": (1, -1), "down": (1, 1)}[x] for x in d.split()):
                turned[axis] = round(turned[axis] + sign * min(10 if self.path == "local" else 20, now - start) * speed / 5, 2)
            m = {**m, "turned": turned}
        if action == "set-position":
            m = {"base": [params["horizontal"], params["vertical"]], "turned": [0, 0]}
        self.drive = (params["direction"], now, params.get("speed", 5)) if action == "move-position" else None
        if m != self.c["motor"]:
            self.c["motor"] = m
            self.cfg.save()

    def _watch(self, action, params):
        """The numbers of the position do not have the same direction on each camera. The buttons are always correct, so learn from them."""
        s, now = self.session, time.time()
        if self.path != "local" or not getattr(s, "at", None):
            return
        self._learn()
        old = self.lessons
        if action in ("set-position", "go-home"):
            self.lessons = {a: {"end": now} for a in "vh"}
        elif action == "move-position":
            self.lessons = {a: {**x, "end": min(x["end"], now)} for a, x in old.items()}
            for d in params["direction"].split():
                axis, sign = {"left": ("h", -1), "right": ("h", 1), "up": ("v", -1), "down": ("v", 1)}[d]
                sure = s.at_time > old.get(axis, {}).get("end", 0) + 1      # the position is not from before the last move
                self.lessons[axis] = {"sign": sign, "from": s.at["vh".index(axis)] if sure else None, "end": now + 10}
        else:
            self.lessons = {a: {**x, "end": min(x["end"], now)} for a, x in old.items()}

    def _learn(self):
        s = self.session
        for axis, x in self.lessons.items():
            if x.get("from") is None or not getattr(s, "at", None) or s.at_time < x["end"] + .5:
                continue
            d = s.at["vh".index(axis)] - x.pop("from")
            if abs(d) >= 3 and self.c["senses"].get(axis) != (sense := x["sign"] * (1 if d > 0 else -1)):
                self.c["senses"] = {**self.c["senses"], axis: sense}       # 1 = more is right or down
                self.cfg.save()
                log.info("%s: learned the motor direction: %s", self.c["name"], self.c["senses"])

    async def _weave(self, msg):
        """This motor turns on one axis at a time. For a diagonal, change the direction again and again."""
        ways = msg["params"]["direction"].split()
        for n in range(int(20 / WEAVE)):
            p = {**msg["params"], "direction": ways[n % 2]}
            self._count("move-position", p)
            self._send_ptz({**msg, "params": p})
            await asyncio.sleep(WEAVE)
        self._count("stop-move-position", {})
        self._send_ptz({**msg, "action": "camera-position::stop-move-position", "params": {}})
        self.turning = ""                                     # a lost "stop" of the user must not block this direction

    async def _hold(self, msg):
        """On the local path: turn until the user lets go, 10 s at most."""
        for n in range(20):
            if n == 0 or self.c["model"] in STEPPERS:
                self._send_ptz(msg)
            await asyncio.sleep(0.5)
        self._send_ptz({**msg, "action": "camera-position::stop-move-position", "params": {}})
        self.turning = ""                                     # a lost "stop" of the user must not block this direction

    def _send_ptz(self, msg):
        if not self.session:
            return
        self.tid = getattr(self, "tid", 0) % 65000 + 1
        self.out.motion.mute = time.time() + 4      # the turn is not motion
        self.session.send({**msg, "tid": self.tid, "ts": int(time.time() * 1000)})

    # ---- video path
    @property
    def virtual(self):
        return self.c["kind"] == "virtual"

    @property
    def path(self):
        if self.c["kind"] != "wyze":
            return self.c["kind"]
        p = models.paths(self.c["model"], self.c["path"])
        return p[self.path_no % len(p)]

    @property
    def patience(self):
        return BLINK_FIRST if self.c["kind"] == "blink" else FIRST_FRAME

    @property
    def has_ptz(self):
        return self.virtual or models.PTZ.get(self.c["model"]) in models.paths(self.c["model"], self.c["path"])

    @property
    def digital(self):
        """Digital zoom. "auto" = only if the camera has pan/tilt, because then Protect already shows the controls."""
        return self.c["zoom"] == "on" or self.c["zoom"] == "auto" and self.has_ptz

    @property
    def controls(self):
        """Protect shows the pan/tilt/zoom controls."""
        return self.has_ptz or self.digital

    def move(self, to, x, y, z):
        """Pan and tilt with the motor, if there is one. If not, move in the zoomed picture."""
        self.by_user()
        to = self._ways(to)
        if self.has_ptz and to != self.turning:               # Protect repeats the command while the user holds the control
            self.turning = to
            self.ptz(*(("move-position", {"direction": to, "step": 1000}) if to else ("stop-move-position", {})))
        if self.digital:
            if any((x, y, z)):
                self.wake()
            self.out.zoom.move(*((0, 0) if self.has_ptz else (x, y)), z)

    def by_user(self):
        """The user has control: stop to follow a person for some time."""
        self.manual, self.followed, self.who, self.away = time.time(), 0, None, True
        if self.pulse and not self.pulse.done():
            self.pulse.cancel()
            self.ptz("stop-move-position", {}, False)         # now, not later: a late stop would end the next move
        self.pulse = None

    def center(self, x, y):
        """The user clicked on this point of the picture (0 to 1): move it to the center."""
        self.by_user()
        zoom = self.out.zoom
        if self.digital and (zoom.scale > 1.05 or not self.has_ptz):      # the full picture cannot move, so zoom in
            self.wake()
            zoom.aim(zoom.scale if zoom.scale > 1.05 else 2, *zoom.point(x, y))
        elif self.has_ptz:
            self.pulse = self.loop.create_task(self._pulse(x - .5, y - .5))

    # ---- presets. Protect saves only some numbers. "pan" is the number of a place that is saved here.
    def motor_at(self):
        """(vertical, horizontal), or None if the camera does not tell its position."""
        if self.path != "local" or not self.has_ptz:
            return None
        self.at = getattr(self.session, "at", None) or self.at
        return self.at

    async def locate(self):
        """Ask the camera for its position: the Wyze app can also move it."""
        s, t = self.session, time.time()
        if self.motor_at() and s and s.first and t - s.at_time > 3:
            s.locate()
            while s.at_time < t and time.time() - t < 1.5:
                await asyncio.sleep(0.05)

    def here(self):
        z, at = self.out.zoom, self.motor_at()
        motor = {"at": list(at)} if at else self.c["motor"] if self.has_ptz else {}
        place, places = {"view": [round(v, 4) for v in z.goal or z.at], **motor}, self.c["places"]
        n = next((k for k, v in places.items() if v == place), None)
        if n is None:
            n = str(max(map(int, places), default=0) + 1)
            self.c["places"] = {**places, n: place}
            self.cfg.save()
        return int(n)

    def to_place(self, n, wake=True):
        """False = this place is not known."""
        p = self.c["places"].get(str(n))
        if not p:
            return False
        self.by_user()
        self.place = n
        if wake and (self.digital or self.has_ptz):
            self.wake()
        if self.digital:
            self.out.zoom.aim(*p["view"], rest=True)
        if self.has_ptz and ("turned" in p or "at" in p):
            self.pulse = self.loop.create_task(self._turn_to(p, wake))
        return True

    async def _turn_to(self, p, wake=True):
        try:
            for _ in range(80):                                # the camera can be asleep
                if self.session and self.session.first:
                    break
                await asyncio.sleep(0.5)
            else:
                return
            if "at" in p:
                if self.path == "local":
                    self._go(*p["at"], wake)
                return
            m = self.c["motor"]
            if p["base"] and p != {**p, **m}:                  # start from the saved position, so errors do not add up
                self.ptz("set-position", dict(zip(("horizontal", "vertical"), p["base"])), wake)
                await asyncio.sleep(SETTLE)
            elif not p["base"] and m["base"]:
                log.warning("%s: this preset is older than the first saved position. Save the preset again.", self.c["name"])
                return
            for axis, names in enumerate((("left", "right"), ("up", "down"))):
                d = p["turned"][axis] - self.c["motor"]["turned"][axis]
                if abs(d) < 0.15:
                    continue
                # The place is from the view of the camera, the command from the view of the user (mirrored picture).
                self.ptz("move-position", {"direction": self.out.look.direction(names[d > 0]), "step": 1000, **STEADY.get(self.path, {})}, wake)
                await asyncio.sleep(abs(d))
                self.ptz("stop-move-position", {}, wake)
        finally:
            self.turning, self.pulse_end = "", time.time()

    def _go(self, vertical, horizontal, wake=True):
        """The motor goes to this exact position."""
        self.ptz("set-position", {"vertical": vertical, "horizontal": horizontal}, wake)
        self.at = (vertical, horizontal)
        if self.session and hasattr(self.session, "at"):
            self.session.at = self.at                          # until the camera tells it

    def preset(self, d):
        """The presets in this app."""
        items = list(self.c["presets"])
        if "home" in d:
            self.set_home(self.here()) if d["home"] == "set" else self.go_home()
        elif "name" in d:
            name = str(d["name"]).strip()[:30] or f"Preset {len(items) + 1}"
            items = [p for p in items if p["name"] != name][:30] + [{"name": name, "place": self.here()}]
        elif "delete" in d:
            items.pop(int(d["delete"]))
        elif not self.to_place(items[int(d["go"])]["place"]):
            raise ValueError("This preset is not known")
        if items != self.c["presets"]:
            self.c["presets"] = items
            self.cfg.save()

    def zoom_to(self, percent):
        self.by_user()
        if self.digital:
            self.wake()
            self.out.zoom.aim(1 + (MOST - 1) * max(0, min(100, percent)) / 100, *self.out.zoom.at[1:])

    async def _pulse(self, dx, dy, wake=True):
        """Move for a time that agrees with the distance, one direction after the other. If the motor has positions, use them."""
        try:
            if at := self.motor_at():
                self._learn()
            senses = self.c["senses"]
            # If a direction is not known, the slower way below is correct, and shows it.
            if self.c["model"] == "HL_PAN3" and at and all(a in senses for a, d in (("h", dx), ("v", dy)) if abs(d) >= 0.05):
                right, down = (1 if self.out.look.direction(d) == d else -1 for d in ("right", "down"))
                new = max(0, min(180, round(at[0] + dy * down * senses.get("v", 0) * VIEW[1]))), max(0, min(359, round(at[1] + dx * right * senses.get("h", 0) * VIEW[0])))
                if new != at:
                    log.info("%s: motor from %s to %s", self.c["name"], at, new)
                    self._go(*new, wake)
                    await asyncio.sleep(1)
                return
            for d, names, part in ((dx, ("left", "right"), 1), (dy, ("up", "down"), 9 / 16)):
                if abs(d) < 0.05:
                    continue
                self.ptz("move-position", {"direction": names[d > 0], "step": 1000, **STEADY.get(self.path, {})}, wake)
                await asyncio.sleep(abs(d) * part * self.c["pan_time"])
                self.ptz("stop-move-position", {}, wake)
        finally:
            self.turning, self.pulse_end = "", time.time()

    def see(self, boxes):
        """AI results. The AI has its own thread."""
        self.loop.call_soon_threadsafe(self.follow, boxes)

    def follow(self, boxes):
        """Keep a person in the picture. boxes: AI results, in the full picture."""
        now, people = time.time(), [b for b in boxes if b["type"] == "person" and b["coord"] != WHOLE]
        if not (self.c["track"]["on"] and not models.wyze_tracks(self.c) and people and self.out.live) or now - self.manual < TRACK_PAUSE:
            return
        b = next((b for b in people if b["track_id"] == self.who), None) or max(people, key=lambda b: b["coord"][2] * b["coord"][3])
        self.who, self.followed = b["track_id"], now
        x, y, w, h = (v / 1000 for v in b["coord"])
        cx, cy = x + w / 2, y + h / 2
        if self.digital:
            zoom = self.out.zoom
            z = min(MOST, max(1, 0.55 / max(h, w))) if self.c["track"]["zoom"] else zoom.goal[0] if zoom.goal else zoom.scale
            zoom.aim(z, cx, cy, True)
        # The motor only moves if the person is near the edge. Then wait until the video shows the result.
        dx, dy = (d if abs(d) > 0.28 else 0 for d in (cx - .5, cy - .5))
        if self.has_ptz and (dx or dy) and (not self.pulse or self.pulse.done()) and now - self.pulse_end > TRACK_WAIT:
            self.pulse = self.loop.create_task(self._pulse(dx * .8, dy * .8, False))

    def set_home(self, n, protect=None):
        self.c["home"] = n
        self.c["home_protect"] = protect or self.c["home_protect"]
        self.cfg.save()

    def home_from(self, protect):
        """Protect sends its home position again at each connection. Use it only if it is new."""
        if str(protect) in self.c["places"] and protect != self.c["home_protect"]:
            self.set_home(protect, protect)
            log.info("%s: new home position from Protect", self.c["name"])

    def go_home(self, wake=True, protect=None):
        """The home position of the user. If there is none: the first position from the Wyze app, or the start position of the camera.

        protect: the home position in Protect. The last change wins, here or in Protect."""
        self.home_from(protect)
        if not self.to_place(self.c["home"], wake):
            self.by_user()
            self.out.zoom.home()
            self.place = None
            if self.spots:
                self.go_to(0, wake)
            elif self.path == "local":
                self.ptz("go-home", {}, wake)
        self.away = False

    @property
    def ready(self):
        return self.virtual or (self.blink if self.c["kind"] == "blink" else self.wyze).ready

    def was_live(self, t):
        """Blink can save a live view as a clip. Such a clip must not start the camera again."""
        return bool(self.session) and t >= self.session.started - 5 or self.span[0] - 5 <= t <= self.span[1] + 5

    def walking(self):
        """Position of the person in the virtual camera, or None."""
        s = self.session
        t = time.time() - max(self.walk_at, (s.first or s.started) if s and self.walk_at > s.started - 30 else 0)
        return t / WALK if 0 <= t < WALK else None

    async def open(self):
        w, h, frame, mac, model = self.out.w, self.out.h, self.out.frame, self.c["mac"], self.c["model"]
        path, hear = self.path, self.out.hear if self.c["sound"] else None
        if path == "virtual":
            return VirtualSession(self.c["name"], self.c["fps"], w, h, frame, self.walking, hear)
        if path == "blink":
            return BlinkSession(await self.blink.stream(mac), w, h, frame, self.c["hide_logo"], hear)
        if path == "lake":
            return Session({**await self.wyze.session(mac, model), "resolution": self.c["source"], "talk": self.can_talk}, w, h, frame, hear)
        if path == "webrtc":
            data = await self.wyze.signaling(mac, model)
            key = secrets.token_urlsafe(24)
            self.signals = {key: data}
            return Go2rtcSession(f"webrtc:{self.signal_url}/{self.c['id']}/{key}#format=wyze", w, h, frame, hear=hear)
        lan = self.c["lan"]
        try:
            new = await self.wyze.device(mac)
            if new and new != lan:                              # keep it, so local video works with no internet
                lan = self.c["lan"] = new
                self.cfg.save()
        except WyzeError:
            if not lan:
                raise
        if self.path_fails and self.finder:                     # the address can be wrong
            await self.finder.lost(mac, lan)
        if ip := self.cfg["found"].get(mac):
            lan = {**(lan or {}), "ip": ip}
        if not (lan and lan["ip"] and lan["uid"] and lan["enr"]):
            raise WyzeError("Wyze gave no local address for this camera. Is it online?")
        if not lan["dtls"]:
            raise WyzeError("The camera firmware has no DTLS, so local video is not possible. Update the firmware")
        q = urlencode({"uid": lan["uid"], "enr": lan["enr"], "mac": lan["mac"], "model": model, "dtls": "true",
                       "subtype": "sd" if self.c["source"] in ("360p", "SD") else "hd"})
        return Go2rtcSession(f"wyze://{lan['ip']}?{q}", w, h, frame, hear=hear)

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
        if self.virtual and self.c["auto_motion"] and now - self.auto_at > self.c["auto_motion"] * 60:
            self.motion("wyze")
        self.update_flag()
        self.color_night()
        self.wyze_track()
        day = time.strftime("%F")
        if day != self.live_day:
            self.live_day, self.live_seconds = day, 0
        if self.session and self.tick_at:
            self.live_seconds += now - self.tick_at
        self.tick_at = now
        self.reason = self.want(now)
        if self.followed and now - self.followed > TRACK_HOME:
            self.followed, self.who = 0, None
            p = self.c["places"].get(str(self.place)) or self.c["places"].get(str(self.c["home"]))
            if p and self.has_ptz and self.out.live:
                self.pulse = self.loop.create_task(self._turn_to(p, False))
            elif self.spots and self.path == "lake" and self.out.live:
                self.go_to(0, False)
        if self.away and self.c["home_after"] and not self.followed and self.out.live and now - self.manual > self.c["home_after"] * 60:
            log.info("%s: back to the home position", self.c["name"])
            self.go_home(False)
        if self.reason == "sleep":
            self.fails = self.retry_at = 0
            self.ptz_cmd = None
            return self.stop()
        s, n = self.session, self.next
        if s and s.dead and s.first and time.time() - s.first > 20:      # normal end: some cameras limit the time
            return self.stop()
        if self.no_motor(now):
            return
        if s and s.first and getattr(s, "late", 0) >= LATE and now - s.first > 60:
            log.info("%s: the video comes %.1f s too late, connect again", self.c["name"], s.late)
            return self.stop()
        if s and (s.dead or (not s.first and now - s.started > self.patience) or (s.first and self.out.source is s and now - self.out.t > 15)):
            self.fail(s.error or "No video from the camera")
            self.stop()
            return
        if s and s.first and self.out.source is s:
            self.error, self.fails, self.path_fails = "", 0, 0
            if self.ptz_cmd:
                self._send_ptz(self.ptz_cmd)
                self.ptz_cmd = None
        if n and n.first:                    # the new session has video: change over with no gap
            self.out.select(n, self.c["sensitivity"])
            self.session, self.next = n, None
            self.dispose(s)
        elif n and (n.dead or now - n.started > self.patience):
            self.next = None
            self.retry_at = now + 60
            self.dispose(n)
        if self.starting is None and self.ready and now >= self.retry_at:
            if not self.session or (self.path == "lake" and not self.next and now - self.session.started > ROTATE):
                self.starting = asyncio.create_task(self.start())

    async def start(self):
        out, c = self.out, self.c
        try:
            s = await self.open()
            s.most = WAITS[self.c["delay"]]
            if self.want(time.time()) == "sleep" or self.out is not out or not out.running or self.source_changed(c):
                return self.dispose(s)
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
        self.path_fails += 1
        if self.path_fails % 2 == 0:            # another path can be possible for this model
            self.path_no += 1
        self.error = msg
        self.retry_at = time.time() + min(120, 5 * 2 ** min(self.fails - 1, 5))
        log.warning("%s: %s", self.c["name"], msg)

    def dispose(self, s):
        if s:
            self.loop.run_in_executor(None, s.close)

    def stop(self):
        if self.session or self.next:
            self.out.select(None, 0)
            if self.session:
                self.span = (self.session.started, time.time())
            self.dispose(self.session)
            self.dispose(self.next)
            self.session = self.next = None

    # ---- light, positions and talk
    @property
    def has_light(self):
        return self.c["kind"] == "wyze" and self.c["model"] in models.LIGHT

    @property
    def can_talk(self):
        return self.c["talk"] and models.info(self.c["model"], self.c["kind"])["talk"]

    async def light(self, seconds, send=True):
        """Turn the light on for this time. 0 = off, None = as long as possible. send=False: it is on, only change the time.

        On a battery, it does not stay on more than 15 minutes.
        """
        most = 900 if self.c["mode"] != "always" and self.c["model"] != "LD_CFP" else float("inf")
        seconds = most if seconds is None else min(seconds, most)
        if not self.has_light:
            raise ValueError("This camera has no light that the app can use")
        old, self.light_off = self.light_off, None
        if old:
            old.cancel()
        try:
            if send:
                await self.wyze.light(self.c["mac"], self.c["model"], seconds > 0)
        except WyzeError:
            if old:                                           # the light can still be on
                self.light_off = asyncio.create_task(self._light_off(5))
            raise
        self.out.motion.mute = time.time() + 3
        if seconds > 0:
            self.light_off = asyncio.create_task(self._light_off(seconds))
        if self.lamp:
            self.lamp(seconds > 0)

    def dark(self):
        """The sun, if the place is known. If not, the day times of the camera."""
        g = self.cfg
        return not is_day({**self.c, "day_source": "sun"}, datetime.now(ZoneInfo(g["timezone"])), g["latitude"], g["longitude"])

    def wyze_track(self):
        """Turn the tracking of the camera itself on or off, as set in Protect or here. Only after a change, so a change in the Wyze app stays."""
        on = self.c["track"]["on"] and models.wyze_tracks(self.c)
        if on == self.c["track_sent"] or self.c["kind"] != "wyze" or time.time() < self.track_at or self.track_job and not self.track_job.done():
            return
        if self.path == "local" and self.session and self.session.first:
            self.session.send({"action": "camera-position::track", "params": {"on": on}})
            self._tracked(on)
        elif self.path == "lake":                             # the cloud can do this while the camera sleeps
            self.track_job = asyncio.create_task(self._wyze_track(on))

    async def _wyze_track(self, on):
        try:
            await self.wyze.track(self.c["mac"], self.c["model"], on)
            self._tracked(on)
        except WyzeError as e:
            self.track_error, self.track_at = f"Wyze did not change the tracking: {e}", time.time() + 60
            log.warning("%s: %s", self.c["name"], self.track_error)

    def _tracked(self, on):
        self.c["track_sent"], self.track_error = on, ""
        self.cfg.save()
        log.info("%s: tracking of the camera is %s", self.c["name"], "on" if on else "off")

    def no_motor(self, now):
        """The camera sends video, but it does not answer motor commands any more. Only a new connection helps."""
        s = self.session
        if not (s and s.first and getattr(s, "deaf", False) and now - self.deaf_at > 60):
            return False
        log.warning("%s: the camera does not answer motor commands, connect again", self.c["name"])
        self.deaf_at, self.turning = now, ""
        self.stop()
        return True

    def color_night(self):
        """Color night vision as in Protect: each motion in the dark gives light for some seconds."""
        if not (self.c["color"]["on"] and self.flag and self.flag_until != self.color_seen and self.has_light) or (self.color_job and not self.color_job.done()):
            return
        self.color_seen = self.flag_until                     # one time for each motion
        ours = self.light_off and self.light_off is self.color_lit
        if ours or (not self.light_off and self.dark()):      # leave a light that somebody else turned on
            self.color_job = asyncio.create_task(self._color(not ours))

    async def _color(self, send):
        try:
            await self.light(self.c["color"]["seconds"], send)
            self.color_lit = self.light_off
        except WyzeError as e:
            log.warning("%s: no light for color night vision: %s", self.c["name"], e)
            await asyncio.sleep(10)                           # do not ask Wyze again and again

    async def _light_off(self, seconds):
        try:
            await asyncio.sleep(seconds)
        finally:                                              # also if the app stops
            if self.light_off is asyncio.current_task():
                self.light_off = None
                for wait in (2, 10, 0):
                    try:
                        await self.wyze.light(self.c["mac"], self.c["model"], False)
                        self.out.motion.mute = time.time() + 6   # the darker picture is not motion
                        if self.lamp:
                            self.lamp(False)
                        break
                    except WyzeError as e:
                        log.warning("%s: the light did not turn off: %s", self.c["name"], e)
                        await asyncio.sleep(wait)

    def go_to(self, n, wake=True):
        if not (self.path == "lake" and 0 <= n < len(self.spots)):
            raise ValueError("This position is not known")
        self.ptz("set-position", {k: self.spots[n][k] for k in ("horizontal", "vertical")}, wake)

    def speak(self, part):
        """Sound for the speaker: 16 kHz, base64. Empty = the end."""
        if self.session and self.session.first and self.path == "lake":
            self.session.send({"speak": part})

    def restart(self):
        """The user pushed Restart in Protect: connect to the camera again."""
        self.stop()
        self.path_no = self.path_fails = self.fails = self.retry_at = 0
        self.error = ""

    def source_changed(self, old):
        keys = ("kind", "mac", "model", "path", "hide_logo") + (() if self.path == "lake" else ("source",))
        return any(old[k] != self.c[k] for k in keys)

    async def update(self, c):
        old, self.c = self.c, c
        for s in (self.session, self.next):
            if s:
                s.most = WAITS[c["delay"]]                    # no new connection is necessary
        if c["track"]["on"] and not old["track"]["on"]:
            self.manual = 0                                   # start immediately
        if self.source_changed(old):
            self.stop()
            self.path_no = self.path_fails = self.fails = self.retry_at = 0
            self.error = ""
        elif old["talk"] != c["talk"]:
            self.stop()                                       # the next session has the speaker
        if any(old[k] != c[k] for k in OUTPUT_KEYS):
            self.stop()
            await self.loop.run_in_executor(None, self.out.close)
            self.open_output()
        else:
            self.out.motion.sens, self.out.zoom.back = c["sensitivity"], c["zoom_back"]
            if not self.digital:
                self.out.zoom.home()
            if any(old[k] != c[k] for k in ("image", "osd", "mic", "privacy", "name")):
                self.out.motion.mute = time.time() + 2      # the change is not motion
                self.out.extras(c)
            if old["source"] != c["source"] and self.session:
                self.session.send({"resolution": c["source"]})

    async def close(self):
        if self.color_job:
            self.color_job.cancel()
        if self.pulse:
            self.pulse.cancel()
        if self.light_off:
            task = self.light_off
            task.cancel()
            await asyncio.wait([task], timeout=6)
        self.stop()
        await self.loop.run_in_executor(None, self.out.close)

    def damaged(self):
        """Percent of the pictures of this live view that arrived with lost data (Blink only)."""
        g = getattr(self.session, "guard", None)
        return round(100 * g.damaged / g.pictures) if g and g.pictures > 30 else 0

    def status(self):
        state = "live" if self.out.live else "sleep" if self.reason == "sleep" else "waking"
        return {"state": state, "reason": self.reason, "motion": self.flag, "error": self.error,
                "live_minutes": round(self.live_seconds / 60), "stream_ok": time.time() - self.out.ok < 5,
                "readers": self.viewers.last, "path": self.path, "ptz": self.has_ptz, "zoom": round(self.out.zoom.scale, 1) if self.digital else 0, "battery": self.battery, "lit": bool(self.light_off),
                "spots": [s["name"] for s in self.spots] if self.path == "lake" else [], "damaged": self.damaged(), "lost": round(100 * self.out.lost), "waits": round(getattr(self.session, "waits", 0), 1),
                "late": getattr(self.session, "late", 0), "kbit": round(getattr(self.session, "kbit", 0)), "rate": round(getattr(self.session, "rate", 0) or getattr(self.session, "speed", 0)), "real": getattr(self.session, "real", -1),
                "found": self.found[1] if time.time() - self.found[0] < 3 else "",
                "presets": [p["name"] for p in self.c["presets"]], "track_error": self.track_error, "home": str(self.c["home"]) in self.c["places"],
                "ai": {"runs": time.time() - self.checked < 5, "last": [self.found[1], round(self.found[2] * 100), round(time.time() - self.found[0])] if self.found[0] else None,
                       "blocked": self.blocked, "follows": time.time() - self.followed < 2}}
