"""Search for the Wyze cameras of the account in another network, for example a security VLAN. go2rtc/find.go does the search."""
import asyncio, ipaddress, json, os, re, time

from .models import paths
from .sources import GO2RTC
from .wyze import WyzeError

MOST = 1024              # addresses


def networks(text):
    """"192.168.20.0/24, 192.168.30.0/24" -> the same text in its normal form."""
    out = []
    for t in filter(None, re.split(r"[,;\s]+", str(text or "").strip())):
        try:
            n = ipaddress.IPv4Network(t, strict=False)
        except ValueError:
            raise ValueError(f"{t[:40]} is not a network. Example: 192.168.20.0/24")
        if not n.is_private:
            raise ValueError(f"{n} is not a private network")
        out.append(n)
    if sum(n.num_addresses for n in out) > MOST:
        raise ValueError(f"These networks are too large. The most is {MOST} addresses, for example one /22 or four /24")
    return ", ".join(map(str, dict.fromkeys(out)))


async def find(nets, devices):
    """devices: {MAC: LAN data}. Returns {MAC: address}."""
    hosts = list(dict.fromkeys(str(h) for n in filter(None, nets.split(", ")) for h in ipaddress.IPv4Network(n).hosts()))
    cams = [{"uid": d["uid"], "enr": d["enr"], "mac": d["mac"]} for d in devices.values() if d.get("uid") and d.get("enr")]
    if not (hosts and cams):
        return {}
    try:
        p = await asyncio.create_subprocess_exec(GO2RTC, env={**os.environ, "WYZE_FIND": "1"}, stdin=asyncio.subprocess.PIPE,
                                                 stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    except OSError:
        raise WyzeError("The search program does not start")
    try:
        out, _ = await asyncio.wait_for(p.communicate(json.dumps({"hosts": hosts, "cams": cams}).encode()), 60)
        return {mac.upper(): ip for mac, ip in json.loads(out).items()}
    except (asyncio.TimeoutError, ValueError):
        raise WyzeError("The search failed")
    finally:
        if p.returncode is None:
            p.kill()


class Finder:
    """Keeps the found addresses in the settings. If a camera does not answer, it searches again."""
    AGAIN = 600

    def __init__(self, cfg):
        self.cfg, self.lock, self.last = cfg, asyncio.Lock(), 0

    async def search(self, devices):
        async with self.lock:
            self.last = time.time()
            got = await find(self.cfg["camera_net"], devices)
            keep = {m: ip for m, ip in self.cfg["found"].items() if m not in devices}
            if {**keep, **got} != self.cfg["found"]:
                self.cfg["found"] = {**keep, **got}
                self.cfg.save()
            return got

    async def lost(self, mac, lan):
        """The local video of this camera does not start."""
        if self.cfg["camera_net"] and lan and time.time() - self.last > self.AGAIN:
            await self.search({mac: lan})


def local(model):
    return "local" in paths(model)
