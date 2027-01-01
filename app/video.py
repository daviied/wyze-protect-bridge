"""Video path: Agora receiver -> ffmpeg decode -> frame slot -> ffmpeg encode -> MediaMTX (RTSP).

The encoder runs all the time, so Protect always has a stream. It sends black when there is no live video.
"""
import io, json, logging, os, struct, subprocess, sys, threading, time

import numpy as np

from . import gpu
from .config import second
from .look import Look
from .zoom import Zoom
from .osd import Overlay, Privacy

log = logging.getLogger("video")
RECEIVER = os.environ.get("RECEIVER_CMD", "").split() or [sys.executable, "-m", "app.receiver"]
STALE = 6            # seconds without a new frame before the picture goes black
CODEC = {2: "h264", 3: "hevc"}
# The decoder shows a picture only when the next one starts. This mark (access unit delimiter) after each picture ends it immediately.
END = {2: b"\0\0\0\1\x09\xf0", 3: b"\0\0\0\1\x46\x01\x50"}
# Slice threads and one output thread: with the normal threads, ffmpeg keeps one picture in each step.
FAST = ("-threads", "2", "-thread_type", "slice", "-flags", "low_delay")
RAW = ("-fps_mode", "passthrough", "-threads", "1", "-f", "rawvideo", "-")


def spawn(cmd, **kw):
    return subprocess.Popen(cmd, bufsize=0, **kw)


def kill(p):
    if p and p.poll() is None:
        p.kill()
    if p:
        p.wait()
        for f in (p.stdin, p.stdout, p.stderr):
            if f:
                try:
                    f.close()
                except OSError:
                    pass


def read_exact(f, n):
    buf = bytearray()
    while len(buf) < n:
        b = f.read(n - len(buf))
        if not b:
            return None
        buf += b
    return bytes(buf)


class Motion:
    """Compares small grey pictures. Returns the zones where a sufficient part changed ("*" = no zones are set)."""

    def __init__(self, sensitivity):
        self.sens, self.ref, self.hits, self.mute, self.t = sensitivity, None, {}, time.time() + 4, 0
        self.zones, self.masks = None, {}

    def _masks(self, zones, shape):
        """zones: {id: (points from 0 to 1000, sensitivity or None)}"""
        from PIL import Image, ImageDraw
        self.zones, self.masks, self.hits = zones, {}, {}
        for z, (points, sens) in (zones or {}).items():
            im = Image.new("1", (shape[1] * 4, shape[0] * 4))
            ImageDraw.Draw(im).polygon([(x / 1000 * im.width, y / 1000 * im.height) for x, y in points], fill=1)
            mask = np.array(im).reshape(shape[0], 4, shape[1], 4).mean((1, 3)) >= 0.5      # cells that are mostly in the zone
            if mask.any():
                self.masks[z] = (mask, self.sens if sens is None else sens)
        if not zones:
            self.masks["*"] = (np.ones(shape, bool), self.sens)

    def check(self, frame, w, h, now=None, zones=None):
        now = now or time.time()
        if not self.sens or now - self.t < 0.25:
            return []
        self.t = now
        s = max(1, h // 216)
        g = np.frombuffer(frame, np.uint8, w * h).reshape(h, w)[::s, ::s].astype(np.float32)
        gh, gw = g.shape[0] // 4, g.shape[1] // 4
        g = g[:gh * 4, :gw * 4].reshape(gh, 4, gw, 4).mean((1, 3))
        if self.ref is None or now < self.mute:       # exposure settles, or the camera turns
            self.ref, self.hits = g, {}
            return []
        d = g - self.ref
        changed = np.abs(d - np.median(d)) > 12
        self.ref = self.ref * 0.7 + g * 0.3
        if zones != self.zones or not self.masks:
            self._masks(zones, g.shape)
        for z, (mask, sens) in self.masks.items():
            limit = 0.08 * (0.03 ** (sens / 100))     # 8 % of the zone down to 0.24 %
            n = (changed & mask).sum()
            self.hits[z] = self.hits.get(z, 0) + 1 if sens and n >= 2 and n > limit * mask.sum() else 0
        return [z for z, n in self.hits.items() if n >= 2]


class Pace:
    """Finds the regular time of each picture from the times of arrival, and how long to wait so that late pictures are not too late."""

    KEEP = 8                                      # seconds to remember a late picture

    def __init__(self, most):
        self.most = most                          # gives the longest wait, in seconds
        self.t, self.step, self.wait, self.late, self.n = None, 0.05, 0, [], 0

    def due(self, now):
        if self.t is None or abs(now - self.t - self.step) > 1.5:              # the start, or a long stop
            self.t, self.n, self.late = now, 0, []
        else:
            self.n += 1
            fast = max(0.04, 1 / (self.n + 1))
            error = now - self.t - self.step
            self.t += self.step + fast * error
            self.step = min(0.25, max(0.015, self.step + fast * fast / 2 * error))
        self.late = [x for x in self.late if now - x[0] < self.KEEP] + [(now, now - self.t)]
        want = min(self.most(), max(0, max(x[1] for x in self.late)))
        self.wait = want if want > self.wait else self.wait + (want - self.wait) * 0.02      # longer at once, shorter slowly
        return self.t + self.wait


def newest(read, show, most=lambda: .4, tell=lambda pace: None):
    """Show each picture at its regular time. The network brings them in groups. If the server is too slow, show only the newest one:
    pictures must not stay in a queue, because the video then comes later and later."""
    new, ready, pace = [], threading.Condition(), Pace(most)

    def run():
        more = True
        while more:
            try:
                more = read()
            except (OSError, ValueError):
                more = None
            with ready:
                new.append((pace.due(time.monotonic()) if more else 0, more))                # None = the end, after the last picture
                del new[:-24]
                tell(pace)
                ready.notify()
    threading.Thread(target=run, daemon=True).start()
    while True:
        with ready:
            while True:
                now, end = time.monotonic(), bool(new) and not new[-1][1]
                if end:
                    new[:] = new[-2:]
                    break
                n = sum(t <= now for t, _ in new)
                if n:
                    del new[:n - 1]
                    break
                ready.wait(min(t for t, _ in new) - now if new else None)
            f = new.pop(0)[1]
        if not f:
            return
        show(f)


class Paced:
    """The part that all sessions have: how long pictures can wait for regular movement (seconds), and how long they wait now."""

    most, waits, speed, kbit, taken = 0.4, 0, 0, 0, (0, 0)                # speed: pictures per second

    def paced(self, read):
        newest(read, lambda f: self.on_frame(self, f), lambda: self.most, self._measure)

    def weigh(self, size):
        """The data rate of the camera. A low one is visible as blocks, and no setting of this app can repair that."""
        start, n = self.taken
        now = time.monotonic()
        if start and now - start >= 10:
            self.kbit, start, n = n / 125 / (now - start), now, 0
        self.taken = start or now, n + size

    def _measure(self, pace):
        self.waits, self.speed = pace.wait, 1 / pace.step if pace.n > 60 else 0


class Session(Paced):
    """One live connection to the camera."""

    def __init__(self, info, w, h, on_frame, hear=None):
        self.hear = hear
        self.w, self.h, self.on_frame = w, h, on_frame
        self.started, self.first, self.dead, self.error = time.time(), 0, False, ""
        self.dec = self.hw = None
        self.fed = 0                              # pictures for this decoder
        self.lock = threading.Lock()
        # The SDK libraries are visible only to the receiver, so they cannot replace those of ffmpeg.
        env = {**os.environ, "PYTHONUNBUFFERED": "1", "LD_LIBRARY_PATH": os.environ.get("AGORA_LIBS", "")}
        self.rx = spawn(RECEIVER, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        self.send({**info, "sound": bool(hear)})
        for f in (self._pump, self._stderr):
            threading.Thread(target=f, daemon=True).start()

    def send(self, obj):
        try:
            self.rx.stdin.write((json.dumps(obj) + "\n").encode())
        except (OSError, ValueError):
            pass

    def _stderr(self):
        for line in io.TextIOWrapper(self.rx.stderr, errors="replace"):
            if line.startswith("[receiver] "):
                self.error = line[11:].strip()
                log.info("receiver: %s", self.error)
            else:
                log.debug("sdk: %s", line.rstrip())

    def _pump(self):
        codec = None
        try:
            while head := read_exact(self.rx.stdout, 5):
                c, n = struct.unpack(">BI", head)
                data = read_exact(self.rx.stdout, n)
                if data is None:
                    break
                if c == 1:
                    if self.hear:
                        self.hear(self, data)
                    continue
                if c != codec:
                    codec = c
                    self._decoder(CODEC[c])
                self.weigh(n)
                try:
                    self.dec.stdin.write(data + END[c])
                    self.fed += 1
                    bad = self.hw and not self.seen and self.fed > 90      # some seconds of video, but no picture
                except OSError:                               # the decoder stopped
                    if self.dead or not self.hw:
                        raise
                    bad = True
                if bad:
                    gpu.failed("decode")
                    self._decoder(CODEC[c])
        except (OSError, ValueError, KeyError):
            pass
        self.dead = True

    def _decoder(self, fmt):
        old = self.dec
        vf = (f"scale={self.w}:{self.h}:force_original_aspect_ratio=decrease,"
              f"pad={self.w}:{self.h}:-1:-1,format=yuv420p")
        with self.lock:
            if self.dead:
                raise OSError("closed")
            chip = gpu.chip()
            self.hw = chip and chip["decode"]
            self.fed = self.seen = 0
            self.dec = spawn(["ffmpeg", "-v", "error", *(gpu.decoder(chip) if self.hw else []), *FAST, "-probesize", "32", "-analyzeduration", "0",      # do not lose the first pictures
                              "-f", fmt, "-i", "-", "-an", "-vf", vf, *RAW], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        kill(old)
        threading.Thread(target=self._frames, args=(self.dec,), daemon=True).start()

    def _frames(self, dec):
        size = self.w * self.h * 3 // 2

        def read():
            if f := read_exact(dec.stdout, size):
                self.first = self.first or time.time()
                self.seen += dec is self.dec
            return f
        self.paced(read)

    def close(self):
        with self.lock:
            self.dead = True
        try:
            self.rx.stdin.close()            # the receiver leaves the channel, then exits
            self.rx.wait(4)
        except (OSError, subprocess.TimeoutExpired):
            pass
        kill(self.rx)
        kill(self.dec)


class Sound:
    """Turns the sound of the camera (16 kHz mono, 16 bit) into a stream with no gaps. No sound = silence."""

    RATE, START, MOST = 16000, 3200, 16000                   # bytes: start with 0.1 s in the buffer, keep 0.5 s at most

    def __init__(self):
        self.buf, self.on, self.lock, self.level = bytearray(), False, threading.Lock(), 100

    def add(self, pcm):
        with self.lock:
            self.buf += pcm
            if len(self.buf) > self.MOST:
                del self.buf[:(len(self.buf) - self.MOST // 2) // 2 * 2]

    def take(self, samples):
        n = samples * 2
        with self.lock:
            self.on = len(self.buf) >= (n if self.on else max(n, self.START))
            if not self.on:
                return bytes(n)
            out = bytes(self.buf[:n])
            del self.buf[:n]
        if self.level == 100:
            return out
        return (np.frombuffer(out, "<i2") * (self.level / 100)).astype("<i2").tobytes()

    def clear(self):
        with self.lock:
            self.buf.clear()


class Output:
    """Constant H.264 output with two qualities: main and sub."""

    preset = "superfast"
    HANG = 12                                     # seconds

    def __init__(self, cam, url, on_motion):
        self.url, self.on_motion = url, on_motion
        self.w, self.h, self.fps, self.rate = cam["_w"], cam["height"], cam["fps"], cam["bitrate"]
        self.sub = second(cam)
        self.preset = {"fast": "superfast", "good": "veryfast"}[cam["encoder"]]
        self.black = b"\x10" * (self.w * self.h) + b"\x80" * (self.w * self.h // 2)
        self.slot, self.t, self.source, self.running, self.ok = None, 0, None, True, 0
        self.full = None                          # the picture before the digital zoom, for motion and AI
        self.zoom = Zoom(self.w, self.h)
        # Protect believes that each UniFi camera has a microphone. Its browser player waits for sound, and freezes if there is none.
        self.track, self.sound = cam["sound"] or cam["protocol"] == "unifi", Sound()
        self.zones = None                         # motion zones from Protect
        self.motion = Motion(cam["sensitivity"])
        self.got, self.stats = [], ""
        self.count, self.fresh = 0, threading.Condition()      # pictures from the camera
        self.lost = 0                             # part of the pictures (0 to 1) that a busy server could not send
        self.extras(cam)
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def extras(self, cam):
        look = Look(cam["image"], self.w, self.h)
        # Change both at the same time. If not, a flip can show a hidden part for one picture.
        self.view = look, Privacy([look.box(z) for z in cam["privacy"]], self.w, self.h)
        self.overlay = Overlay(cam["osd"], cam["name"], self.w, self.h)
        self.zoom.back = cam["zoom_back"]
        self.sound.level = cam["mic"]["level"] if cam["mic"]["on"] else 0

    @property
    def look(self):
        return self.view[0]

    def select(self, session, sensitivity):
        """Show the frames of this session only. None = black."""
        self.source = session
        self.sound.clear()
        if session is None:
            self.slot = self.full = None
            self.zoom.home()
        else:
            self.motion = Motion(sensitivity)

    def frame(self, session, data):
        if session is not self.source:
            return
        look, privacy = self.view
        data = privacy(look(data))
        if self.overlay.c["stats"]:
            now = time.time()
            self.got = [t for t in self.got if now - t < 5] + [now]
            if len(self.got) > 1 and int(now) != int(self.got[-2]):
                self.stats = f"{self.w}x{self.h}   {(len(self.got) - 1) / (now - self.got[0]):.0f} fps   {self.rate / 1000:.1f} Mbit/s"
        self.slot, self.full, self.t = self.zoom(data), data, time.time()
        with self.fresh:
            self.count += 1
            self.fresh.notify_all()
        if zones := self.motion.check(data, self.w, self.h, zones=self.zones):
            self.on_motion(zones)

    def hear(self, session, pcm):
        if session is self.source:
            self.sound.add(pcm)

    @property
    def live(self):
        return self.slot is not None and time.time() - self.t < STALE

    def current(self):
        slot = self.slot
        return self.overlay(slot, self.stats) if slot is not None and time.time() - self.t < STALE else self.black

    def _cmd(self, audio=None, chip=None):
        w, h, rate = self.sub
        g = str(self.fps)                                    # a key picture each second: live view opens faster
        x = ["-c:v", "libx264", "-preset", self.preset, "-tune", "zerolatency", "-profile:v", "main", "-pix_fmt", "yuv420p",
             "-g", g, "-keyint_min", g, "-sc_threshold", "0", "-threads", "1" if self.fps <= 20 else "2",      # a second thread adds a delay of one picture
             # One slice for each picture. The live view of Protect shows only the first slice, and smears the rest.
             "-x264-params", "sliced-threads=0:slices=1"]

        def out(label, rate, name):
            sound = ["-map", "1:a", "-c:a", "aac", "-b:a", "32k"] if audio is not None else []
            video = gpu.encoder(chip, self.fps, rate) if chip else [*x, "-b:v", f"{rate}k", "-maxrate", f"{rate}k", "-bufsize", f"{rate}k"]
            return ["-map", label, *sound, *video, "-fps_mode", "vfr",      # do not fill the place of lost pictures
                    "-max_interleave_delta", "1", "-muxdelay", "0",      # do not wait for sound, and do not collect it
                    "-f", "rtsp", "-rtsp_transport", "tcp", f"{self.url}/{name}"]
        return ["ffmpeg", "-v", "error", *(gpu.device(chip) if chip else []), "-thread_queue_size", "1",      # if not, 8 old pictures wait here on a busy server
                "-probesize", "32", "-analyzeduration", "0", "-f", "ivf", "-i", "-",
                *(["-probesize", "32", "-analyzeduration", "0", "-f", "s16le", "-ar", str(Sound.RATE), "-ac", "1", "-i", f"pipe:{audio}"]
                  if audio is not None else []), "-filter_complex", gpu.split(chip, w, h) if chip else f"[0:v]split[a][b];[b]scale={w}:{h}:flags=fast_bilinear[c]",
                *out("[a]", self.rate, "main"), *out("[c]", rate, "sub")]

    def _next(self, start, n, seen):
        """Wait for the next picture and give its number. Send it when it comes: a fixed clock adds a wait, and shows some pictures two times."""
        while True:
            end = start + (n + (2 if self.live else 1)) / self.fps           # no new picture: send the last one again
            with self.fresh:
                self.fresh.wait_for(lambda: self.count != seen, max(0, end - time.monotonic()))
                new, seen = self.count != seen, self.count
            early = n + 1 - (time.monotonic() - start) * self.fps
            if not new or early < .6:                                         # if not, the camera sends more than the user wants
                return n + 1 + max(0, int(.4 - early)), seen

    def _guard(self, p):
        """Stop an encoder that takes no picture for a long time. Then _run starts a new one."""
        while p.poll() is None and self.running:
            if time.monotonic() - self.beat > self.HANG:
                log.warning("the encoder hangs")
                p.kill()
                return
            time.sleep(.5)

    def _say(self, say, p, start):
        """Send the sound by the clock, not with the pictures. ffmpeg can stop to take pictures until it gets more sound: if the sound
        then waits for the next picture, both wait forever."""
        heard, rest = 0, b""
        while p.poll() is None and self.running:
            want = int(Sound.RATE * (time.monotonic() - start + 1 / self.fps))
            rest += self.sound.take(want - heard)
            heard = want
            try:
                rest = rest[os.write(say, rest):]
            except BlockingIOError:
                pass                                          # the pipe is full: try again
            except OSError:
                break
            time.sleep(.02)
        os.close(say)

    def _run(self):
        """Each picture has its real time (IVF format). A busy server then loses pictures, but the video does not come later and later."""
        while self.running:
            hear, say = os.pipe() if self.track else (None, None)
            if self.track:
                os.set_blocking(say, False)       # ffmpeg can wait for a picture before it reads more sound. Never wait for it here.
            chip = gpu.chip()
            p = spawn(self._cmd(hear, chip), stdin=subprocess.PIPE, pass_fds=(hear,) if self.track else ())
            if self.track:
                os.close(hear)
            start, n, last, lost, seen = time.monotonic(), 0, 0, 0, self.count      # n = the number of the picture, by the clock
            self.beat = start
            threading.Thread(target=self._guard, args=(p,), daemon=True).start()
            if self.track:
                voice = threading.Thread(target=self._say, args=(say, p, start), daemon=True)
                voice.start()
            try:
                p.stdin.write(struct.pack("<4sHH4sHHIIQ", b"DKIF", 0, 32, b"I420", self.w, self.h, self.fps, 1, 0))
                while self.running and chip is gpu.chip():     # or the user changed the setting
                    begin = time.monotonic()
                    f = self.current()
                    p.stdin.write(struct.pack("<IQ", len(f), n))
                    p.stdin.write(f)
                    self.beat = time.monotonic()
                    lost += max(0, int((self.beat - begin) * self.fps) - 1)
                    if n - last >= 5 * self.fps:
                        self.lost, last, lost = min(1, lost / (n - last)), n, 0
                    if time.monotonic() - start > 3:
                        self.ok = time.time()
                    n, seen = self._next(start, n, seen)
            except Exception as e:                            # this thread must never end, because Protect then gets no video
                log.warning("encoder stopped, restart (%s)", type(e).__name__)
                if chip and self.running:
                    gpu.failed("encode")
            kill(p)
            if self.track:
                voice.join()
            if self.running:
                time.sleep(1.5)

    def close(self):
        self.running = False
        self.thread.join(5)


def jpeg(output, width=640, full=False):
    """full: without the digital zoom and the text."""
    from PIL import Image
    w, h, f = output.w, output.h, output.full if full and output.full is not None and output.live else output.current()
    a = np.frombuffer(f, np.uint8)
    y = a[:w * h].reshape(h, w)
    u = a[w * h:w * h * 5 // 4].reshape(h // 2, w // 2)
    v = a[w * h * 5 // 4:].reshape(h // 2, w // 2)
    if width * 2 <= w:                                       # a small picture: use half of the pixels, it is faster
        y = y[::2, ::2]
    y, u, v = (Image.fromarray(np.ascontiguousarray(p)) for p in (y, u, v))
    im = Image.merge("YCbCr", [y, u.resize(y.size), v.resize(y.size)])
    if im.width > width:
        im = im.resize((width, width * h // w))
    b = io.BytesIO()
    im.convert("RGB").save(b, "JPEG", quality=80)
    return b.getvalue()
