"""Decides when a camera must be live because of its mode (not because of motion)."""
import math
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo


def _m(s):
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def in_window(minute, start, end):
    """True if minute is in [start, end). A window may go past midnight."""
    if start == end:
        return True
    return start <= minute < end if start < end else minute >= start or minute < end


def sun_times(date, lat, lon):
    """Sunrise and sunset (UTC). Returns None for polar day, False for polar night."""
    n = date.toordinal() - datetime(2000, 1, 1).toordinal() + 0.0008
    j = n - lon / 360
    ma = math.radians((357.5291 + 0.98560028 * j) % 360)
    c = 1.9148 * math.sin(ma) + 0.02 * math.sin(2 * ma) + 0.0003 * math.sin(3 * ma)
    lam = math.radians((math.degrees(ma) + c + 180 + 102.9372) % 360)
    noon = j + 0.0053 * math.sin(ma) - 0.0069 * math.sin(2 * lam)
    dec = math.asin(math.sin(lam) * math.sin(math.radians(23.4397)))
    la = math.radians(lat)
    x = (math.sin(math.radians(-0.833)) - math.sin(la) * math.sin(dec)) / (math.cos(la) * math.cos(dec))
    if x < -1:
        return None
    if x > 1:
        return False
    half = math.degrees(math.acos(x)) / 360
    base = datetime(2000, 1, 1, 12, tzinfo=timezone.utc)
    return base + timedelta(days=noon - half), base + timedelta(days=noon + half)


def is_day(cam, now, lat, lon):
    if cam["day_source"] == "sun" and lat is not None and lon is not None:
        t = sun_times(now.date(), lat, lon)
        return t is None if not t else t[0] <= now < t[1]
    return in_window(now.hour * 60 + now.minute, _m(cam["day_start"]), _m(cam["day_end"]))


def mode_live(cam, cfg, now=None):
    now = now or datetime.now(ZoneInfo(cfg["timezone"]))
    mode = cam["mode"]
    if mode == "always":
        return True
    if mode == "daynight":
        return is_day(cam, now, cfg["latitude"], cfg["longitude"])
    if mode == "schedule":
        minute = now.hour * 60 + now.minute
        for w in cam["windows"]:
            s, e = _m(w["start"]), _m(w["end"])
            day = now.weekday()
            if s >= e and minute < e:      # the part after midnight belongs to the day before
                day = (day - 1) % 7
            if day in w["days"] and in_window(minute, s, e):
                return True
    return False
