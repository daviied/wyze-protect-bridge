"""Text on the video (name, time, logo, stats) as on a UniFi camera, and privacy zones."""
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFont

PLACES = ("topLeft", "topMiddle", "topRight", "bottomLeft", "bottomMiddle", "bottomRight")
SHOW = ("name", "date", "logo", "stats")
NEUTRAL = {**dict.fromkeys(SHOW, False), "place": "topLeft", "size": 50, "tag": ""}
MIC = {"on": True, "level": 100}


def font_of(px):
    try:
        return ImageFont.truetype("DejaVuSans.ttf", px)
    except OSError:
        return ImageFont.load_default(px)                     # has no accents


def clean(new, old=None):
    c = {**NEUTRAL, **(old or {})}
    c.update({k: bool(new[k]) for k in SHOW if k in new})
    if new.get("place") in PLACES:
        c["place"] = new["place"]
    if "size" in new:
        c["size"] = max(0, min(100, int(new["size"])))
    if "tag" in new:
        c["tag"] = " ".join(str(new["tag"]).split())[:60]
    return c


def clean_mic(new, old=None):
    c = {**MIC, **(old or {})}
    if new.get("on") is not None:
        c["on"] = bool(new["on"])
    if new.get("level") is not None:
        c["level"] = max(0, min(100, int(new["level"])))
    return c


def clean_privacy(zones):
    """Boxes [x, y, w, h] in thousandths of the camera picture, before flips."""
    out = []
    for z in zones[:12]:
        x, y, w, h = (int(v) for v in z)
        x2, y2 = min(1000, x + w), min(1000, y + h)
        x, y = max(0, x), max(0, y)
        if x2 <= x or y2 <= y:
            raise ValueError("Bad privacy zone")
        out.append([x, y, x2 - x, y2 - y])
    return out


def from_protect(p):
    """ChangeOsdSettings to our names. Only the values that Protect sent."""
    one = p.get("_1") if isinstance(p.get("_1"), dict) else {}
    out = {}
    if "tag" in one:
        out["name"] = bool(str(one["tag"] or "").strip())
        if out["name"]:
            out["tag"] = str(one["tag"])
    for key, name in (("enableDate", "date"), ("enableLogo", "logo"), ("enableStreamerStatsLevel", "stats")):
        if one.get(key) is not None:
            out[name] = bool(int(one[key]))
    if p.get("enableOverlay") is not None and not int(p["enableOverlay"]):
        out.update(dict.fromkeys(SHOW, False))
    if p.get("textScale") is not None:
        out["size"] = int(p["textScale"])
    place = p.get("overlayLocation", one.get("overlayLocation"))
    if place in PLACES:
        out["place"] = place
    return out


class Privacy:
    def __init__(self, zones, w, h):
        self.parts = []
        for x, y, zw, zh in zones:                            # whole pixels outward, and even for the color
            x1, y1 = x * w // 1000 // 2, y * h // 1000 // 2
            x2, y2 = ((x + zw) * w + 999) // 1000, ((y + zh) * h + 999) // 1000
            self.parts.append((slice(y1, (y2 + 1) // 2), slice(x1, (x2 + 1) // 2)))
        self.w, self.h = w, h

    def __call__(self, frame):
        if not self.parts:
            return frame
        frame, w, h, n = bytearray(frame), self.w, self.h, self.w * self.h
        a = np.frombuffer(frame, np.uint8)
        y, u, v = a[:n].reshape(h, w), a[n:n * 5 // 4].reshape(h // 2, w // 2), a[n * 5 // 4:].reshape(h // 2, w // 2)
        for r, c in self.parts:
            y[r.start * 2:r.stop * 2, c.start * 2:c.stop * 2] = 16
            u[r, c] = v[r, c] = 128
        return frame


class Overlay:
    def __init__(self, osd, name, w, h):
        self.c, self.name, self.w, self.h = osd, osd["tag"] or name, w, h
        self.on = any(osd[k] for k in SHOW)
        self.made = (None, None)
        self.px = max(11, round(h * (0.018 + osd["size"] * 0.00036)))              # 1080p: 19 to 58 pixels

    def lines(self, stats):
        first = "   ".join([self.name] * self.c["name"] + [time.strftime("%Y-%m-%d  %H:%M:%S")] * self.c["date"])
        return [t for t in (first, stats if self.c["stats"] else "") if t]

    def _draw(self, lines):
        """White text with a black edge. Gives the area and what to mix there."""
        px, mark = self.px, self.px * 3 // 2 if self.c["logo"] else 0
        font = font_of(px)
        wide = max([font.getlength(t) for t in lines] or [0]) + mark + px
        if wide > self.w * 0.94:
            font = font_of(max(8, int(px * self.w * 0.94 / wide)))
        edge, row = max(1, px // 12), px * 5 // 4
        bw = int(min(self.w, max([font.getlength(t) for t in lines] or [0]) + mark + 4 * edge)) + 1 & ~1
        bh = min(self.h, row * max(1, len(lines)) + 4 * edge) + 1 & ~1
        ink, cover = Image.new("L", (bw, bh)), Image.new("L", (bw, bh))
        di, dc = ImageDraw.Draw(ink), ImageDraw.Draw(cover)
        if mark:                                              # the mark of this app: a camera
            m = lambda grow: [(2 * edge - grow, px * .3 - grow, px * .85 + grow, px + grow), (px * .95 - grow, px * .45 - grow, px * 1.2 + grow, px * .85 + grow)]
            for a, b in zip(m(edge), m(0)):
                dc.rounded_rectangle(a, px // 8, 255)
                di.rounded_rectangle(b, px // 8, 255)
        for i, t in enumerate(lines):
            at = (mark + 2 * edge, 2 * edge + i * row)
            dc.text(at, t, 255, font, stroke_width=edge, stroke_fill=255)
            di.text(at, t, 255, font)
        gap = max(4, self.h // 60) & ~1
        x = {"L": gap, "M": (self.w - bw) // 2 & ~1, "R": self.w - bw - gap}["L" if "Left" in self.c["place"] else "M" if "Middle" in self.c["place"] else "R"]
        y = gap if self.c["place"].startswith("top") else self.h - bh - gap
        x, y = max(0, x) & ~1, max(0, y) & ~1
        ca, inks = np.asarray(cover, np.uint32), np.asarray(ink, np.uint32)
        half = ca.reshape(bh // 2, 2, bw // 2, 2).max(axis=(1, 3))
        ca, half = ca + (ca >> 7), half + (half >> 7)                               # 0 to 256
        return x, y, bw, bh, *(p.astype(np.uint16) for p in (256 - ca, (16 + inks * 219 // 255) * ca, 256 - half, 128 * half))

    def __call__(self, frame, stats=""):
        if not self.on:
            return frame
        lines = self.lines(stats)
        key, art = self.made
        if key != lines:
            art = self._draw(lines)
            self.made = lines, art
        x, y, bw, bh, keep, add, keep2, add2 = art
        frame, w, h, n = bytearray(frame), self.w, self.h, self.w * self.h
        a = np.frombuffer(frame, np.uint8)
        part = a[:n].reshape(h, w)[y:y + bh, x:x + bw]
        part[:] = (part * keep + add) >> 8
        for p in (a[n:n * 5 // 4], a[n * 5 // 4:]):
            part = p.reshape(h // 2, w // 2)[y // 2:(y + bh) // 2, x // 2:(x + bw) // 2]
            part[:] = (part * keep2 + add2) >> 8
        return frame
