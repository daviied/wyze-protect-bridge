"""Addresses for cameras and lights: typed by the user, or from the router (DHCP).

Each one has its own MAC address, so the router sees it as a device of its own. The last address is saved and asked for again.
"""
import asyncio, logging, os, re

from . import lan, lldp

log = logging.getLogger("net")
SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dhcp.sh")
WAIT = 12


class NoAddress(RuntimeError):
    pass


class Lease:
    """udhcpc keeps the address: it asks for more time before the time ends."""

    def __init__(self, ifname, name, last, changed):
        self.ifname, self.name, self.last, self.changed = ifname, name, last, changed
        self.ip, self.router, self.proc, self.task = "", "", None, None

    async def start(self):
        name = re.sub(r"[^A-Za-z0-9]+", "-", self.name).strip("-")[:40] or "camera"
        try:
            self.proc = await asyncio.create_subprocess_exec(
                "udhcpc", "-f", "-i", self.ifname, "-s", SCRIPT, "-t", "4", "-T", "2", "-x", "hostname:" + name, *(["-r", self.last] if self.last else []),
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        except FileNotFoundError:
            raise NoAddress("The DHCP client is missing. Type an address")
        first = asyncio.get_running_loop().create_future()
        self.task = asyncio.create_task(self._read(first))
        try:
            await asyncio.wait_for(first, WAIT)
        except asyncio.TimeoutError:
            raise NoAddress("Your router gave no address (DHCP). The app tries again. As an alternative, type an address")

    async def _read(self, first):
        async for line in self.proc.stdout:
            p = line.decode(errors="replace").split()
            if p[:1] != ["LEASE"] or len(p) < 4 or p[1] not in ("bound", "renew") or p[2] == "-":
                continue
            old, self.ip, self.router = self.ip, p[2], "" if p[3] == "-" else p[3]
            if not first.done():
                first.set_result(None)
            elif old != self.ip:
                log.info("%s: the router changed the address from %s to %s", self.name, old, self.ip)
                self.changed(self.ip)

    async def stop(self):
        if self.task:
            self.task.cancel()
        if self.proc and self.proc.returncode is None:
            self.proc.terminate()
            await self.proc.wait()


class Net:
    def __init__(self, cfg, gateway=""):
        self.cfg, self.gateway, self.leases, self.shown = cfg, gateway, {}, {}      # shown: MAC -> interface, name, address

    async def up(self, who, ip, changed):
        """who: vmac and name. Returns the address and the network interface."""
        await self.down(who)
        if ip:
            ifname = await asyncio.to_thread(lan.up, {**who, "ip": ip}, self.gateway)
            self._show(who, ifname, ip)
            return ip, ifname
        ifname = await asyncio.to_thread(lan.make, who)
        lease = self.leases[who["vmac"]] = Lease(ifname, who["name"], self.cfg["leases"].get(who["vmac"], ""), changed)
        try:
            await lease.start()
            await asyncio.to_thread(lan.give, who, lease.ip, self.gateway or lease.router)
        except BaseException:
            await self.down(who)
            raise
        if self.cfg["leases"].get(who["vmac"]) != lease.ip:
            self.cfg["leases"][who["vmac"]] = lease.ip
            self.cfg.save()
        log.info("%s: address %s from the router", who["name"], lease.ip)
        self._show(who, ifname, lease.ip)
        return lease.ip, ifname

    def _show(self, who, ifname, address):
        self.shown[who["vmac"]] = ifname, who["name"], address
        if self.cfg.get("topology"):
            self._tell(who["vmac"])

    def _tell(self, vmac, hold=lldp.HOLD):
        ifname, name, address = self.shown[vmac]
        try:
            lldp.send(ifname, vmac, name, address, hold)
        except OSError as e:                                  # only the topology view needs this
            log.debug("%s: LLDP: %s", name, e)

    def tell(self, hold=lldp.HOLD):
        for vmac in list(self.shown):
            self._tell(vmac, hold)

    async def announce(self):
        while True:
            await asyncio.sleep(lldp.EVERY)
            if self.cfg.get("topology"):
                self.tell()

    async def down(self, who):
        if who["vmac"] in self.shown:
            if self.cfg.get("topology"):
                self._tell(who["vmac"], 0)                    # the switch forgets it now
            del self.shown[who["vmac"]]
        lease = self.leases.pop(who["vmac"], None)
        if lease:
            await lease.stop()
        await asyncio.to_thread(lan.down, who)
