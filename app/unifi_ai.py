"""Runs app.protect_cam for one camera and follows its state."""
import asyncio, json, logging, os, re, shutil, socket, sys, time

from .config import HEIGHTS, second
from .lamp import Lamp
from .talk import Talk
from .zoom import MOST
from .unifi_models import BUILD, choose, details, remember

log = logging.getLogger("unifi")
# aresample gives each sound frame an exact time. The browser player of Protect does not start if frames overlap.
# Each picture must wait for the sound of the same time, up to 0.15 s. With the sound a little later, it does not wait.
# Do not add max_interleave_delta here: FLV stops if a picture is written before the first sound, which starts below zero.
COPY = ("-c:v copy -c:a aac -b:a 32k -ar 16000 -af aresample=async=100:min_hard_comp=1.0,asetpts=PTS+0.18/TB -flush_packets 1")
STATES = (("Waiting for Protect", "adopt"), ("rejected the adoption token", "rejected"), ("Creating ws connection", "connecting"),
          ("was closed", "connecting"), ("Processing [", "connected"))


class Firmware:
    """The firmware version that Protect wants, for each type of camera.

    Protect shows "update available" if a camera has an older version than the list of Protect. When the user pushes
    Update, Protect sends the version. Use it from then on. A guess is not possible: a version that is too new
    makes Protect disconnect the camera again and again.
    """

    def __init__(self, path):
        self.path, self.known = path, {}
        try:
            with open(path) as f:
                self.known = {str(k): str(v) for k, v in json.load(f).items() if re.fullmatch(r"\d+\.\d+\.\d+", str(v))}
        except (OSError, ValueError, AttributeError):
            pass

    def learn(self, platform, version):
        self.known[platform] = version
        os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
        with open(self.path, "w") as f:
            json.dump(self.known, f)


def waiting(ip, nvr, table="/proc/net/tcp"):
    """Bytes that wait here because the network or the UniFi console does not take them fast enough."""
    def code(a):
        return "%08X" % int.from_bytes(socket.inet_aton(a), sys.byteorder)
    try:
        with open(table) as f:
            rows = [x.split() for x in f.readlines()[1:]]
        return max((int(r[4].split(":")[0], 16) for r in rows if r[1][:8] == code(ip) and r[2][:8] == code(nvr) and r[3] == "01"), default=0)
    except (OSError, ValueError, IndexError):
        return 0


class UnifiCam:
    port = 443

    def __init__(self, cam, host, nvr, folder, rtsp, internal, firmware=None, learned=None, net=None):
        self.cam, self.host, self.nvr, self.folder, self.rtsp, self.internal = cam, host, nvr, os.path.abspath(folder), rtsp, internal
        self.firmware, self.learned = firmware or Firmware(f"{folder}/firmware.json"), learned or (lambda dev: None)
        self.sysid = choose(cam.c, cam.controls, self.folder)
        self.model, self.platform, _ = details(self.sysid)
        self.talk, self.talk_port = None, 0
        self.lamp = Lamp(cam, host, nvr, folder + "-light", f"{self.folder}/client.pem", lambda: self.state == "connected", net) if cam.has_light and cam.c["lamp"] else None
        self.news = set()                                   # settings that this app does not know, for the log
        self.state, self.sink, self.proc, self.task = "connecting", 0, None, None

    def command(self):
        c, ptz = self.cam.c, self.cam.controls
        sysid, (model, platform, fw) = self.sysid, details(self.sysid)
        self.version = fw = self.firmware.known.get(platform, fw)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.sink = s.getsockname()[1]
        return [sys.executable, "-m", "app.protect_cam", "--host", self.nvr, "--cert", f"{self.folder}/client.pem",
                "--click-to-adopt", f"{self.folder}/token", "--mac", c["vmac"].replace(":", "").upper(), "--ip", self.host,
                "--bind-source", "--name", c["name"], "--model", model, "--sysid", sysid, "--platform", platform,
                "--fw-version", fw, "--fw-build", BUILD, "bridge", "--source", f"{self.rtsp}/{c['id']}/main", f"{self.rtsp}/{c['id']}/sub",
                "--snapshot-url", f"{self.internal}/frame/{c['id']}", "--control-url", f"{self.internal}/ptz/{c['id']}", "--set-url", f"{self.internal}/set/{{}}/{c['id']}", "--restart-url", f"{self.internal}/restart/{c['id']}",
                "--http-bind-address", "127.0.0.1", "--ai-sink-port", str(self.sink), "--ffmpeg-args=" + COPY,
                "--hi-width", str(HEIGHTS[c["height"]]), "--hi-height", str(c["height"]), "--hi-fps", str(c["fps"]),
                "--lo-width", str(second(c)[0]), "--lo-height", str(second(c)[1]), "--lo-fps", str(c["fps"]), *(["--ptz"] if ptz else []), *(["--zoom-ratio", str(MOST)] if self.cam.digital else []),
                *(["--spotlight", "--light-url", f"{self.internal}/light/{c['id']}"] if self.cam.has_light else []),
                *(["--speaker", "--talk-port", str(self.talk_port)] if self.talk_port else [])]

    async def start(self, _bind):
        os.makedirs(self.folder, mode=0o700, exist_ok=True)
        remember(self.cam.c, self.sysid, self.folder)
        if self.cam.can_talk:
            self.talk = Talk(self.cam)
            self.talk_port = await self.talk.start()
        self.task = asyncio.create_task(self._run())
        if self.lamp:
            self.lamp.start()

    async def _run(self):
        delay = 3
        while True:
            self.state, begin = "connecting", asyncio.get_running_loop().time()
            self.proc = await asyncio.create_subprocess_exec(
                *self.command(), stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            line = ""
            async for raw in self.proc.stdout:
                line = re.sub(r"\x1b\[[\d;]*m", "", raw.decode(errors="replace")).strip()
                old, self.state = self.state, next((s for t, s in STATES if t in line), self.state)
                if self.state != "connected":
                    self.cam.protect_since = 0
                elif old != "connected":
                    self.cam.protect_since = time.time()
                new = re.search(r"Pretending to upgrade firmware \S+ -> (\d+\.\d+\.\d+)$", line)
                if new and new[1] != self.version:
                    log.info("%s: Protect wants firmware %s. All cameras of this type use it now", self.cam.c["name"], new[1])
                    self.version = new[1]
                    self.firmware.learn(self.platform, new[1])
                    self.learned(self)
                if "New from Protect" in line and line not in self.news and len(self.news) < 100:
                    self.news.add(line)
                    log.info("%s: %s", self.cam.c["name"], line[line.index("New from Protect"):])
                fn = re.search(r"Processing \[(\w+)\]", line)
                if fn and fn[1] != "ubnt_avclient_time":
                    log.info("%s: message from Protect: %s", self.cam.c["name"], fn[1])
                    self.cam.protect_says(fn[1])
                log.debug("%s: %s", self.cam.c["name"], re.sub(r"//\S+@", "//", line))
            code = await self.proc.wait()
            log.warning("%s: the UniFi connection stopped with code %s: %s", self.cam.c["name"], code, re.sub(r"//\S+@", "//", line)[:200])
            if self.state != "rejected":
                self.state = "stopped"
            delay = 3 if asyncio.get_running_loop().time() - begin > 60 else min(delay * 2, 60)
            await asyncio.sleep(delay)

    def again(self):
        """Connect again, for example with a new firmware version."""
        if self.proc and self.proc.returncode is None:
            self.proc.terminate()

    async def stop(self):
        if self.lamp:
            await self.lamp.stop()
        if self.talk:
            self.talk.close()
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self.proc and self.proc.returncode is None:
            self.proc.terminate()                             # it stops its ffmpeg processes, then exits
            try:
                await asyncio.wait_for(self.proc.wait(), 6)
            except asyncio.TimeoutError:
                self.proc.kill()
                await self.proc.wait()

    def forget(self):
        """Delete the identity, so Protect can adopt the camera again."""
        shutil.rmtree(self.folder, ignore_errors=True)
