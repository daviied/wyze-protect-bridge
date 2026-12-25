"""Video sources other than the Agora receiver: go2rtc (other Wyze cameras), Blink, and a virtual camera.

They have the same interface as video.Session: started, first, dead, error, send(), close().
"""
import asyncio, json, logging, os, queue, re, socket, subprocess, tempfile, threading, time

import numpy as np

from .video import END, FAST, RAW, Paced, kill, read_exact, spawn

log = logging.getLogger("sources")
STEPS = {"left": "1 0", "right": "2 0", "up": "0 1", "down": "0 2"}
GO2RTC = os.environ.get("GO2RTC", "go2rtc")


def clean_error(text):
    """go2rtc can put the source URL in a message. The URL has the camera key, so remove it."""
    return re.sub(r"\b\w+:(//|https?)\S+", "(source)", text)[:200]


class Decoded(Paced):
    """A session whose video comes from ffmpeg."""

    def __init__(self, source, w, h, on_frame, hide_logo=False, hear=None):
        self.hide_logo, self.hear, self.ear = hide_logo, hear, None
        self.source, self.w, self.h, self.on_frame = source, w, h, on_frame
        self.started, self.first, self.dead, self.error = time.time(), 0, False, ""
        self.rx = self.dec = None
        self.lock = threading.Lock()
        self.begin()

    def begin(self):
        threading.Thread(target=self._run, daemon=True).start()

    def send(self, obj):
        pass

    def _spawn(self, name, cmd, **kw):
        with self.lock:                         # do not start a process after close()
            if self.dead:
                raise OSError("closed")
            p = spawn(cmd, **kw)
            setattr(self, name, p)
        return p

    def _decode(self, *args, stdin=subprocess.DEVNULL):
        vf = (f"scale={self.w}:{self.h}:force_original_aspect_ratio=decrease,"
              f"pad={self.w}:{self.h}:-1:-1,format=yuv420p")
        if self.hide_logo:                      # the Blink logo, top left. Fill it with the colors around it
            vf += f",delogo=x=2:y=2:w={self.w * 105 // 1000}:h={self.h * 9 // 100}"
        return self._spawn("dec", ["ffmpeg", "-v", "error", *FAST, *args, "-an", "-vf", vf, *RAW], stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def _frames(self, dec):
        size = self.w * self.h * 3 // 2

        def read():
            f = read_exact(dec.stdout, size)
            if f and not self.first:
                self.first = time.time()
                self.begun()
            return f
        self.paced(read)

    def begun(self):
        """The first picture is here."""

    def _listen(self, *args, feed=None):
        """Sound uses its own process, so a camera with no sound, or a fault, cannot stop the video."""
        try:
            ear = self._spawn("ear", ["ffmpeg", "-v", "error", *args, "-vn", "-ar", "16000", "-ac", "1", "-f", "s16le", "-flush_packets", "1", "-"],
                              stdin=subprocess.PIPE if feed else subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            if feed:
                threading.Thread(target=self._write, args=(ear, feed), daemon=True).start()
            while pcm := read_exact(ear.stdout, 1024):
                self.hear(self, pcm)
            if not self.dead:
                log.info("The camera sends no more sound")
        except (OSError, ValueError):
            pass

    def close(self):
        with self.lock:
            self.dead = True
        kill(self.ear)
        kill(self.dec)
        kill(self.rx)


class Go2rtcSession(Decoded):
    """One go2rtc process for each session. Its only stream is this camera."""

    told = deaf = False                          # the camera told its position; it does not answer now
    at, at_time = None, 0                        # position of the motor: vertical, horizontal
    late, rate, real = 0, 0, -1                  # more delay than at the start, in seconds; pictures per second; full delay (-1 = not known)

    def begun(self):
        if self.source.startswith("wyze:"):
            self.locate()

    def locate(self):
        self._tell("?")

    def _run(self):
        path = ""
        try:
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
            conf = {"api": {"listen": ""}, "webrtc": {"listen": ""}, "srtp": {"listen": ""},
                    "rtsp": {"listen": f"127.0.0.1:{port}"}, "log": {"level": "warn", "format": "json"},
                    "streams": {"cam": self.source}}
            fd, path = tempfile.mkstemp(suffix=".yaml")      # mode 0600: it has the camera key
            with os.fdopen(fd, "w") as f:
                json.dump(conf, f)
            self._spawn("rx", [GO2RTC, "-c", path], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            threading.Thread(target=self._log, args=(self.rx,), daemon=True).start()
            self._wait_port(port)
            if self.hear:
                threading.Thread(target=self._listen, args=("-rtsp_transport", "tcp", "-timeout", "40000000", "-fflags", "nobuffer", "-probesize", "5000",
                                                            "-i", f"rtsp://127.0.0.1:{port}/cam?audio"), daemon=True).start()
            self._frames(self._decode("-rtsp_transport", "tcp", "-timeout", "40000000", "-fflags", "nobuffer",
                                      "-i", f"rtsp://127.0.0.1:{port}/cam?video"))
        except (OSError, ValueError) as e:
            self.error = self.error or clean_error(str(e))
        finally:
            if path:
                os.unlink(path)
            self.dead = True

    def send(self, msg):
        """Pan/tilt for go2rtc/ptz.go."""
        p, action = msg.get("params") or {}, msg.get("action", "").split("::")[-1]
        if action == "stop-move-position":
            self._tell("0 0")
        elif action == "move-position" and p.get("direction"):
            speed = p.get("speed", 5)
            ways = [STEPS[d].split() for d in p["direction"].split()]          # the motor can turn on both axes at the same time
            self._tell(" ".join(max(w) for w in zip(*ways)) + (f" {speed}" if speed != 5 else ""))
        elif action == "track":
            self._tell(f"track {1 if p['on'] else 2}")
        elif action == "go-home":
            self._tell("home")
        elif action == "set-position":
            self._tell(f"go {round(p['vertical'])} {round(p['horizontal'])}")

    def _tell(self, line):
        if self.rx:
            try:
                self.rx.stdin.write((line + "\n").encode())
                self.rx.stdin.flush()
            except (OSError, ValueError):                       # the session ends
                pass

    def _wait_port(self, port):
        end = time.time() + 8
        while time.time() < end and self.rx.poll() is None:
            try:
                socket.create_connection(("127.0.0.1", port), 1).close()
                return
            except OSError:
                time.sleep(0.1)
        raise OSError("go2rtc did not start")

    def _log(self, p):
        try:
            for raw in p.stdout:
                line = raw.decode(errors="replace").strip()
                try:
                    d = json.loads(line)
                    line = str(d.get("error") or d.get("message") or "")
                except ValueError:
                    pass
                if line.startswith("ptz: at "):
                    self.at, self.at_time, self.told, self.deaf = tuple(map(int, line[8:].split())), time.time(), True, False
                elif line.startswith("delay: "):
                    self.late, self.rate, self.real, self.kbit = (*map(float, line[7:].split()), 0)[:4]
                    if self.late >= 1:
                        log.info("The video comes %.1f s later than at the start (%.0f pictures per second)", self.late, self.rate)
                elif line.startswith("ptz: "):
                    self.deaf = self.told and line.startswith("ptz: no position")      # it answered before
                    log.info("pan/tilt: %s", line[5:])
                elif line:
                    self.error = clean_error(line)
                    log.info("go2rtc: %s", self.error)
        except (OSError, ValueError):
            pass


class TsGuard:
    """Lets only undamaged pictures through. After lost data, it waits for the next good key picture.

    A damaged picture has a smeared bottom, and all pictures up to the next key picture show the same damage.
    """

    LONGEST = 5                                  # seconds. Then a damaged picture is better than none

    def __init__(self):
        self.pid, self.hevc, self.cc = None, False, None
        self.buf, self.bad, self.wait = [], False, time.monotonic()
        self.video, self.early, self.ended = [], True, False       # complete pictures, without the MPEG-TS parts
        self.pictures = self.damaged = self.gaps = 0

    def key(self):
        es = b"".join(p[4 + (1 + p[4] if p[3] & 32 else 0):] for p in self.buf)
        i = es.find(b"\0\0\1", 6)
        while 0 <= i < len(es) - 3:
            n = es[i + 3]
            if 16 <= n >> 1 & 63 <= 21 if self.hevc else n & 31 == 5:
                return True
            i = es.find(b"\0\0\1", i + 3)
        return False

    def flush(self):
        """The picture in the buffer is complete."""
        if not self.buf:
            return b""
        self.pictures += 1
        self.damaged += self.bad
        out, now = b"".join(self.buf), time.monotonic()
        if self.bad:
            self.wait = self.wait or now
        elif self.wait and self.key():
            self.wait = 0
        parts, self.buf, self.bad = self.buf, [], False
        if self.wait and now - self.wait < self.LONGEST:
            return b""
        self.video.append(self.picture(parts))
        return out

    @staticmethod
    def picture(parts):
        out = []
        for p in parts:
            load = p[4 + (1 + p[4] if p[3] & 32 else 0):]
            if p[1] & 64 and load[:3] == b"\0\0\1" and len(load) > 8:
                load = load[9 + load[8]:]                                  # the header with the time
            out.append(load)
        return b"".join(out)

    @staticmethod
    def last(p):
        """The last packet of a picture is filled up. So the picture is complete, and there is no need to wait for the next one."""
        if not p[3] & 32 or not p[4]:
            return False
        flags = p[5]
        return p[4] > 1 + 6 * bool(flags & 16) + 6 * bool(flags & 8) + bool(flags & 4) and not flags & 3

    def feed(self, data):
        out = []
        for i in range(0, len(data) - 187, 188):
            p = data[i:i + 188]
            pid, start, load = (p[1] & 31) << 8 | p[2], p[1] & 64, p[3] & 16
            at = 4 + (1 + p[4] if p[3] & 32 else 0)
            if start and load and self.pid is None and p[at:at + 3] == b"\0\0\1" and p[at + 3] & 0xF0 == 0xE0:
                self.pid = pid
            if pid != self.pid:
                if start and load and p[at + 1:at + 2] == b"\2":            # program map: find the codec
                    self.hevc = b"\x24" in p[at + 13:at + 14]
                out.append(p)
                continue
            if load:
                cc, jump = p[3] & 15, p[3] & 32 and p[4] and p[5] & 128
                if p[1] & 128 or self.cc is not None and not jump and cc not in (self.cc, self.cc + 1 & 15):
                    self.gaps += 1
                    self.bad = True                                        # the end of this picture is lost
                    if start:                                              # maybe the start of this one also
                        out.append(self.flush())
                        self.wait = self.wait or time.monotonic()
                self.cc = cc
            if start:
                out.append(self.flush())
            elif self.ended and load and not self.bad:                     # this camera fills up other packets also
                self.early = False
                log.info("Blink video: wait for the next picture")
            self.buf.append(p)
            self.ended = self.early and bool(load) and self.last(p)
            if self.ended:
                out.append(self.flush())
        return b"".join(out)


class BlinkSession(Decoded):
    """`source` is a blinkpy live stream. It gives MPEG-TS data on the event loop."""

    def begin(self):
        self.loop, self.q, self.guard = asyncio.get_running_loop(), queue.Queue(400), TsGuard()
        self.heard = queue.Queue(400)
        self.task = asyncio.create_task(self._read())
        threading.Thread(target=self._run, daemon=True).start()

    async def _read(self):
        try:
            async for data in self.source.iter_mpegts():
                data = self.guard.feed(data)
                if data and self.hear and not self.heard.full():
                    self.heard.put_nowait(data)
                for p in self.guard.video:
                    self.weigh(len(p))
                    self.q.put_nowait(p + END[3 if self.guard.hevc else 2])
                self.guard.video.clear()
        except queue.Full:
            self.error = "The computer is too slow to decode the video"
        except (OSError, ValueError, asyncio.TimeoutError) as e:
            self.error = f"Blink stream: {type(e).__name__}"
        finally:
            g = self.guard
            log.info("Blink video: %s pictures, %s damaged, %s gaps, %s extra bytes", g.pictures, g.damaged, g.gaps, getattr(self.source, "dropped", 0))
            self.dead = True
            self.loop.run_in_executor(None, self.close)

    def _write(self, dec, q=None):
        q = q or self.q
        try:
            while not self.dead or not q.empty():
                try:
                    dec.stdin.write(q.get(timeout=1))
                except queue.Empty:
                    pass
        except (OSError, ValueError):
            pass

    def _run(self):
        try:
            while self.q.empty():                              # the first picture tells the codec
                if self.dead:
                    return
                time.sleep(.02)
            dec = self._decode("-probesize", "32", "-analyzeduration", "0", "-f", "hevc" if self.guard.hevc else "h264", "-i", "-", stdin=subprocess.PIPE)
            threading.Thread(target=self._write, args=(dec,), daemon=True).start()
            if self.hear:
                threading.Thread(target=self._listen, args=("-probesize", "200000", "-analyzeduration", "500000", "-fflags", "nobuffer", "-f", "mpegts", "-i", "-"),
                                 kwargs={"feed": self.heard}, daemon=True).start()
            self._frames(dec)
        except (OSError, ValueError):
            pass
        self.dead = True

    def close(self):
        try:
            self.loop.call_soon_threadsafe(self.task.cancel)   # this also tells Blink that the live view ended
        except RuntimeError:                                   # the app stops
            pass
        super().close()


class VirtualSession:
    """A drawn scene. It wakes, moves and turns as a real camera does. No account is necessary."""

    WAKE = 2                                     # a real camera also needs time to wake

    def __init__(self, name, fps, w, h, on_frame, walking, hear=None):
        self.name, self.fps, self.w, self.h, self.on_frame, self.walking = name, fps, w, h, on_frame, walking
        self.started, self.first, self.dead, self.error = time.time(), 0, False, ""
        self.hear, self.beat = hear, 0
        self.x, self.y, self.v = w // 4, h // 8, (0, 0)
        threading.Thread(target=self._run, daemon=True).start()

    def send(self, msg):
        d = (msg.get("params") or {}).get("direction") if "move-position" in msg.get("action", "") else None
        ways = [{"left": (-1, 0), "right": (1, 0), "up": (0, -1), "down": (0, 1)}.get(x, (0, 0)) for x in (d or "").split()]
        self.v = tuple(map(sum, zip(*ways))) or (0, 0)

    def truth(self):
        """The person in the picture, in the format of the AI detector."""
        p = self.walking()
        if p is None or not self.first:
            return []
        fw = 1000 / 16
        return [{"type": "person", "confidence": 0.95, "coord": [int(p * (1000 - fw) + fw / 4), 445, int(fw / 2), 388]}]

    def _planes(self, im):
        y, cb, cr = (np.array(p) for p in im.convert("YCbCr").split())
        lim = lambda a: (16 + a.astype(np.uint16) * 219 // 255).astype(np.uint8)
        return lim(y), cb[::2, ::2], cr[::2, ::2]

    def _world(self):
        from PIL import Image, ImageDraw
        w, h = self.w * 3 // 2 // 4 * 4, self.h * 5 // 4 // 4 * 4
        im = Image.new("RGB", (w, h), "#87b5d6")
        d = ImageDraw.Draw(im)
        d.rectangle([0, h * .55, w, h], fill="#5d8a4c")
        d.polygon([(w * .4, h), (w * .47, h * .55), (w * .53, h * .55), (w * .7, h)], fill="#8a8a86")
        d.rectangle([w * .12, h * .33, w * .36, h * .62], fill="#b5673f")
        d.polygon([(w * .1, h * .33), (w * .24, h * .18), (w * .38, h * .33)], fill="#6b3d2a")
        d.rectangle([w * .22, h * .45, w * .27, h * .62], fill="#e8dcc0")
        d.rectangle([w * .77, h * .42, w * .79, h * .62], fill="#5b4330")
        d.ellipse([w * .71, h * .22, w * .85, h * .48], fill="#3c6b35")
        return self._planes(im)

    def _run(self):
        from PIL import Image, ImageDraw, ImageFont
        world, size = self._world(), max(14, self.h // 24)
        font, label, text = ImageFont.load_default(size), None, ""
        time.sleep(self.WAKE)
        nxt = time.monotonic()
        W, H = self.w, self.h
        while not self.dead:
            step = max(2, W // self.fps // 4)
            self.x = min(max(self.x + self.v[0] * step, 0), world[0].shape[1] - W) // 2 * 2
            self.y = min(max(self.y + self.v[1] * step, 0), world[0].shape[0] - H) // 2 * 2
            x, y = self.x, self.y
            Y = world[0][y:y + H, x:x + W].copy()
            U, V = (p[y // 2:(y + H) // 2, x // 2:(x + W) // 2].copy() for p in world[1:])
            p = self.walking()                    # 0 to 1 while a person walks through the picture
            if p is not None:
                fw, fh = W // 16 // 2 * 2, H // 3 // 2 * 2
                fx, fy = int(p * (W - fw)) // 2 * 2, H // 2 // 2 * 2
                Y[fy:fy + fh, fx + fw // 4:fx + fw * 3 // 4] = 40
                Y[fy - fw // 2:fy, fx + fw // 4:fx + fw * 3 // 4] = 170
                U[fy // 2:(fy + fh) // 2, (fx + fw // 4) // 2:(fx + fw * 3 // 4) // 2] = 150
            now = time.strftime(f"VIRTUAL  {self.name}  %H:%M:%S")
            if now != text:
                text = now
                im = Image.new("L", (min(W, int(font.getlength(now)) + size), size * 3 // 2 // 2 * 2), 16)
                ImageDraw.Draw(im).text((size // 2, 0), now, fill=235, font=font)
                label = np.array(im)
            lh, lw = label.shape
            Y[:lh, :lw] = label
            U[:lh // 2, :lw // 2] = V[:lh // 2, :lw // 2] = 128
            self.first = self.first or time.time()
            self.on_frame(self, Y.tobytes() + U.tobytes() + V.tobytes())
            if self.hear:                         # a short, quiet beep each 2 seconds
                t = (self.beat + np.arange(16000 // self.fps)) / 16000
                self.beat += len(t)
                self.hear(self, (np.sin(t * 2 * np.pi * 800) * 3000 * (t % 2 < 0.15)).astype("<i2").tobytes())
            nxt = max(nxt + 1 / self.fps, time.monotonic() - 1)
            time.sleep(max(0, nxt - time.monotonic()))

    def close(self):
        self.dead = True
