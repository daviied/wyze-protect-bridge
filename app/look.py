"""Picture settings (flips, brightness, color...). The app changes the pictures itself, so this works for each camera."""
import numpy as np

SLIDERS = ("brightness", "contrast", "saturation", "hue", "sharpness", "denoise")    # 0 to 100, 50 = no change, as in Protect
FLIPS = ("mirror", "flip")
NEUTRAL = {**dict.fromkeys(SLIDERS, 50), **dict.fromkeys(FLIPS, False)}


def clean(new, old=None):
    """Valid settings only. Unknown names are ignored, because Protect sends many more."""
    c = {**NEUTRAL, **(old or {})}
    for k in SLIDERS:
        if k in new:
            c[k] = max(0, min(100, int(new[k])))
    for k in FLIPS:
        if k in new:
            c[k] = bool(int(new[k]))
    return c


class Look:
    def __init__(self, image, w, h):
        self.c = c = clean(image)
        self.w, self.h, self.last = w, h, None
        x = np.arange(256, dtype=np.float32)
        gain = 2 ** ((c["contrast"] - 50) / 50)                                  # half to double
        self.luma = self._table((x - 126) * gain + 126 + (c["brightness"] - 50) * 1.6, 16, 235) \
            if (c["brightness"], c["contrast"]) != (50, 50) else None
        a, s = np.deg2rad((c["hue"] - 50) * 1.8), c["saturation"] / 50           # hue: -90 to 90 degrees
        self.turn = None
        if (c["hue"], c["saturation"]) != (50, 50):
            v = (x - 128) * s
            self.turn = [np.round(v * f * 64).astype(np.int16) for f in (np.cos(a), np.sin(a))]
        self.sharp = int((c["sharpness"] - 50) * (1.6 if c["sharpness"] > 50 else 1.28))        # of 64
        self.calm = max(0, c["denoise"] - 50) * 0.3                              # differences below this are noise
        self.active = c != NEUTRAL

    @staticmethod
    def _table(v, lo, hi):
        return np.clip(np.round(v), lo, hi).astype(np.uint8)

    def __call__(self, frame):
        if not self.active:
            return frame
        w, h = self.w, self.h
        a, n = np.frombuffer(frame, np.uint8), w * h
        y, u, v = a[:n].reshape(h, w), a[n:n * 5 // 4].reshape(h // 2, w // 2), a[n * 5 // 4:].reshape(h // 2, w // 2)
        if self.calm:
            y = self._still(y)
        if self.sharp:
            y = self._edges(y)
        if self.luma is not None:
            y = self.luma[y]
        if self.turn:
            cos, sin = self.turn
            u, v = (np.clip((p >> 6) + 128, 16, 240).astype(np.uint8) for p in (cos[u] - sin[v], sin[u] + cos[v]))
        step = (slice(None, None, -1 if self.c["flip"] else 1), slice(None, None, -1 if self.c["mirror"] else 1))
        return b"".join(p[step].tobytes() for p in (y, u, v))

    def _still(self, y):
        """Where the picture almost did not change, mix it with the one before."""
        if self.last is not None:
            d = y.astype(np.int16) - self.last
            y = np.where(np.abs(d) < self.calm, self.last + (d >> 2), y).astype(np.uint8)
        self.last = y
        return y

    def _edges(self, y):
        p = y.astype(np.int16)
        m = p[1:-1, 1:-1]
        blur = (p[:-2, 1:-1] + p[2:, 1:-1] + p[1:-1, :-2] + p[1:-1, 2:]) >> 2
        out = y.copy()
        out[1:-1, 1:-1] = np.clip(m + ((np.clip(m - blur, -200, 200) * self.sharp) >> 6), 16, 235)
        return out

    def box(self, coord):
        x, y, w, h = coord
        return [1000 - x - w if self.c["mirror"] else x, 1000 - y - h if self.c["flip"] else y, w, h]

    def direction(self, d):
        """The user turns the picture, so the motor must go the other way if the picture is mirrored."""
        swap = {**({"left": "right", "right": "left"} if self.c["mirror"] else {}), **({"up": "down", "down": "up"} if self.c["flip"] else {})}
        return " ".join(swap.get(x, x) for x in d.split())
