"""Runs app.protect_cam for one camera and follows its state."""
import asyncio, logging, os, re, shutil, socket, sys, time

from .config import HEIGHTS

log = logging.getLogger("unifi")
# Protect knows a camera model by these values. The firmware must not be newer than the newest one in Protect's list.
G5_PRO = ("UVC G5 Pro", "0xa598", "sav837gw", os.environ.get("G5PRO_FIRMWARE", "5.5.45"), "92ebf37.260724.1639")
AI_PTZ = ("UVC AI PTZ Industrial", "0xa604", "CV25Z", os.environ.get("AIPTZ_FIRMWARE", "5.3.95"), "92ebf37.260724.1639")
# aresample gives each sound frame an exact time. The browser player of Protect does not start if frames overlap.
# Do not add max_interleave_delta here: FLV stops if a picture is written before the first sound, which starts below zero.
COPY = ("-c:v copy -c:a aac -b:a 32k -ar 16000 -af aresample=async=100:min_hard_comp=1.0 -flush_packets 1")
STATES = (("Waiting for Protect", "adopt"), ("rejected the adoption token", "rejected"), ("Creating ws connection", "connecting"),
          ("was closed", "connecting"), ("Processing [", "connected"))


class UnifiCam:
    port = 443

    def __init__(self, cam, host, nvr, folder, rtsp, internal):
        self.cam, self.host, self.nvr, self.folder, self.rtsp, self.internal = cam, host, nvr, os.path.abspath(folder), rtsp, internal
        self.state, self.sink, self.proc, self.task = "connecting", 0, None, None

    def command(self):
        c, ptz = self.cam.c, self.cam.has_ptz
        model, sysid, platform, fw, build = AI_PTZ if ptz else G5_PRO
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.sink = s.getsockname()[1]
        return [sys.executable, "-m", "app.protect_cam", "--host", self.nvr, "--cert", f"{self.folder}/client.pem",
                "--click-to-adopt", f"{self.folder}/token", "--mac", c["vmac"].replace(":", "").upper(), "--ip", self.host,
                "--bind-source", "--name", c["name"], "--model", model, "--sysid", sysid, "--platform", platform,
                "--fw-version", fw, "--fw-build", build, "bridge", "--source", f"{self.rtsp}/{c['id']}/main", f"{self.rtsp}/{c['id']}/sub",
                "--snapshot-url", f"{self.internal}/frame/{c['id']}", "--control-url", f"{self.internal}/ptz/{c['id']}", "--image-url", f"{self.internal}/image/{c['id']}",
                "--http-bind-address", "127.0.0.1", "--ai-sink-port", str(self.sink), "--ffmpeg-args=" + COPY,
                "--hi-width", str(HEIGHTS[c["height"]]), "--hi-height", str(c["height"]), "--hi-fps", str(c["fps"]),
                "--lo-width", "640", "--lo-height", "360", "--lo-fps", str(c["fps"]), *(["--ptz"] if ptz else [])]

    async def start(self, _bind):
        os.makedirs(self.folder, mode=0o700, exist_ok=True)
        self.task = asyncio.create_task(self._run())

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

    async def stop(self):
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
