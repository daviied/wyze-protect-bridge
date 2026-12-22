"""Digital zoom. The app cuts out a part of the picture and enlarges it, so this works for each camera."""
import time

import numpy as np

MOST = 4                                                      # times
FULL = 2.0                                                    # seconds from no zoom to the most zoom
HOLD = 10                                                     # seconds: stop if the "stop" message is lost
WHOLE = [0, 0, 1000, 1000]


class Zoom:
    def __init__(self, w, h, back=120):
        self.w, self.h, self.back = w, h, back                # back: seconds until the full picture returns. 0 = never
        self.home()

    def home(self):
        self.at, self.speed, self.until = (1.0, 0.5, 0.5), (0, 0, 0), 0       # at: zoom, center x, center y
        self.last = self.used = time.time()

    def move(self, x, y, z):
        """Start a move, from -1 to 1: right, up and in are positive. Zero = stop."""
        self._step(time.time())
        v = tuple(0 if abs(a) < 0.02 else max(-1, min(1, a)) for a in (x, y, z))
        self.used = time.time()
        self.speed, self.until = v, self.used + HOLD

    def _step(self, now):
        start, self.last = self.last, now
        z, cx, cy = self.at
        if any(self.speed):
            t = max(0, min(now, self.until) - start)
            x, y, v = self.speed
            z = max(1, min(MOST, z * MOST ** (v * t / FULL)))
            cx, cy = cx + x * t * 0.6 / z, cy - y * t * 0.6 / z
            self.used = min(now, self.until)
            if now >= self.until:
                self.speed = (0, 0, 0)
        elif self.back and now - self.used > self.back:
            z = 1
        if z < 1.02 and self.speed[2] <= 0:
            z = 1.0
        half = 0.5 / z
        self.at = z, max(half, min(1 - half, cx)), max(half, min(1 - half, cy))

    @property
    def scale(self):
        return self.at[0]

    def __call__(self, frame):
        self._step(time.time())
        z, cx, cy = self.at
        if z == 1:
            return frame
        from PIL import Image
        w, h, a = self.w, self.h, np.frombuffer(frame, np.uint8)
        out, i = [], 0
        for pw, ph in ((w, h), (w // 2, h // 2), (w // 2, h // 2)):
            p = Image.fromarray(a[i:i + pw * ph].reshape(ph, pw))
            i += pw * ph
            cut = (max(0, (cx - .5 / z) * pw), max(0, (cy - .5 / z) * ph), min(pw, (cx + .5 / z) * pw), min(ph, (cy + .5 / z) * ph))
            out.append(p.resize((pw, ph), Image.Resampling.BILINEAR, box=cut).tobytes())
        return b"".join(out)

    def box(self, coord):
        """The place of a box in the zoomed picture. The full picture if it is not in view: the alert must not get lost."""
        z, cx, cy = self.at
        if z == 1 or coord == WHOLE:
            return coord
        x, y, w, h = coord
        ends = [((v / 1000 - c) * z + 0.5) * 1000 for v, c in ((x, cx), (y, cy), (x + w, cx), (y + h, cy))]
        a, b, c, d = (round(max(0, min(1000, v))) for v in ends)
        return [a, b, c - a, d - b] if c - a > 5 and d - b > 5 else WHOLE
