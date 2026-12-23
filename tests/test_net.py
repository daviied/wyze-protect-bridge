"""Addresses from a real DHCP server. The LAN is simulated: two network namespaces and a cable (veth) between them."""
import asyncio, os, shutil, signal, subprocess, sys

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.mark.skipif(os.geteuid() or not (shutil.which("udhcpc") and shutil.which("udhcpd")), reason="needs root, udhcpc and udhcpd")
def test_dhcp(tmp_path):
    r = subprocess.run(["unshare", "-n", sys.executable, __file__, str(tmp_path)], cwd=HERE, env={**os.environ, "PYTHONPATH": HERE + os.pathsep + os.environ.get("PYTHONPATH", "")},
                       capture_output=True, text=True, timeout=90)
    assert r.returncode == 0 and "ALL OK" in r.stdout, r.stdout + r.stderr


LISTEN = """
import socket, struct
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x88cc)); s.bind(("v1", 0)); print("ready", flush=True)
while True:
    d, t = s.recv(2000), {}
    i = 14
    while i < len(d):
        h, = struct.unpack("!H", d[i:i + 2]); k, n = h >> 9, h & 511
        if not k: break
        t[k] = d[i + 2:i + 2 + n]; i += 2 + n
    assert t[1][1:] == d[6:12]
    print(d[6:12].hex(":"), int.from_bytes(t[3]), t.get(5, b"").decode(), sep="|", flush=True)
"""


def sh(*a, check=True):
    return subprocess.run(a, check=check, capture_output=True, text=True).stdout


class Router:
    """The other end of the cable: DHCP server, and a client that connects to the cameras."""

    def __init__(self, folder):
        self.folder, self.dhcp = folder, None
        self.ns = subprocess.Popen(["unshare", "-n", "sh", "-c", "echo ready; exec sleep 80"], stdout=subprocess.PIPE)
        self.ns.stdout.readline()
        sh("ip", "link", "add", "v0", "type", "veth", "peer", "name", "v1")
        sh("ip", "link", "set", "v1", "netns", str(self.ns.pid))
        for a in ("link set lo up", "addr add 192.168.10.1/24 dev v1", "link set v1 up"):
            self.run("ip", *a.split())

    def cmd(self, *a):
        return ["nsenter", "-t", str(self.ns.pid), "-n", *a]

    def run(self, *a, check=True):
        return sh(*self.cmd(*a), check=check)

    def serve(self, first, last):
        self.stop()
        conf, leases = os.path.join(self.folder, "udhcpd.conf"), os.path.join(self.folder, "leases")
        open(leases, "w").close()
        with open(conf, "w") as f:
            f.write(f"start {first}\nend {last}\ninterface v1\nlease_file {leases}\npidfile {self.folder}/pid\nmin_lease 2\n"
                    f"option subnet 255.255.255.0\noption router 192.168.10.1\noption lease 3600\n")
        self.dhcp = subprocess.Popen(self.cmd("udhcpd", "-f", conf), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def stop(self):
        if self.dhcp:
            self.dhcp.terminate()
            self.dhcp.wait()
            self.dhcp = None

    def close(self):
        self.stop()
        self.ns.terminate()


async def main(folder):
    from app import lan, net
    from app.lamp import Lamp
    router = Router(folder)
    procs = lambda: sh("pgrep", "-c", "-P", str(os.getpid()), "-f", "udhcpc -f -i cam", check=False).strip()

    async def answers(address, port):
        """Connect from the router to an address of the app. Returns the MAC that the router sees."""
        srv = await asyncio.start_server(lambda r, w: w.close(), address, port)
        router.run("ip", "neigh", "flush", "all")                                # another device can have had this address before
        await asyncio.to_thread(router.run, "nc", "-z", "-w", "3", address, str(port))
        srv.close()
        return router.run("ip", "neigh", "show", address).split("lladdr ")[1].split()[0]
    try:
        sh("ip", "link", "set", "lo", "up")
        sh("ip", "link", "set", "v0", "up")
        sh("ip", "link", "add", "link", "v0", "name", "eth1", "type", "macvlan", "mode", "bridge")
        sh("ip", "addr", "add", "192.168.10.240/24", "dev", "eth1")
        sh("ip", "link", "set", "eth1", "up")
        for k, v in (("arp_ignore", 1), ("arp_announce", 2), ("rp_filter", 2)):            # as in the compose file
            with open(f"/proc/sys/net/ipv4/conf/all/{k}", "w") as f:
                f.write(str(v))
        sh("ip", "link", "add", "eth0", "type", "veth", "peer", "name", "docker")            # the Docker network, with the default route
        sh("ip", "link", "set", "docker", "up")
        sh("ip", "link", "set", "eth0", "up")
        sh("ip", "addr", "add", "172.18.0.2/16", "dev", "eth0")
        sh("ip", "route", "add", "default", "via", "172.18.0.1")
        way = lambda a, to="8.8.8.8": sh("ip", "route", "get", to, "from", a, check=False)
        assert "dev eth0" in way("192.168.10.240")                               # the fault: it leaves through the server
        lan.keep_lan("")
        assert "dev eth0" not in way("192.168.10.240") and "dev eth1" in way("192.168.10.240", "192.168.10.1")
        lan.keep_lan("192.168.10.1")
        assert "via 192.168.10.1 dev eth1" in way("192.168.10.240") and "dev eth0" in way("172.18.0.2")
        print("own address: ok")
        net.WAIT = 4
        class Cfg(dict):
            def save(self): self.saved = True
        cfg, moves = Cfg(leases={}, topology=True), []
        ear = subprocess.Popen(router.cmd(sys.executable, "-c", LISTEN), stdout=subprocess.PIPE, text=True)
        assert ear.stdout.readline() == "ready\n"
        n = net.Net(cfg)
        cam, light = {"vmac": "02:00:00:00:00:11", "name": "Yard"}, {"vmac": "02:00:00:00:00:22", "name": "Yard light"}

        try:                                                                     # no DHCP server: a clear error, nothing stays
            await n.up(cam, "", moves.append)
            raise AssertionError("an address without a router")
        except net.NoAddress as e:
            assert "gave no address" in str(e)
        assert "cam" not in sh("ip", "link") and procs() == "0" and not n.leases
        print("no server: ok")

        router.serve("192.168.10.50", "192.168.10.59")
        a, _ = await n.up(cam, "", moves.append)
        b, _ = await n.up(light, "", moves.append)
        assert a != b and a.startswith("192.168.10.5") and cfg["leases"] == {cam["vmac"]: a, light["vmac"]: b} and cfg.saved
        assert await answers(a, 443) == cam["vmac"] and await answers(b, 8080) == light["vmac"]
        assert "via 192.168.10.1 dev cam" in way(a) and "via 192.168.10.1 dev cam" in way(b)
        assert a not in lan.own() and "192.168.10.240" in lan.own()
        heard = [ear.stdout.readline().strip().split("|") for _ in range(2)]               # the switch gets the LLDP frame of each one
        assert [h[:3] for h in heard] == [[cam["vmac"], "120", "Yard"], [light["vmac"], "120", "Yard light"]], heard
        n._tell(cam["vmac"], 0)
        assert ear.stdout.readline().split("|")[:2] == [cam["vmac"], "0"]
        ear.terminate()
        print("two devices, two MACs: ok")

        await n.down(cam)                                                        # the same address again, also from a server that forgot
        router.serve("192.168.10.50", "192.168.10.59")
        want = cfg["leases"][cam["vmac"]] = "192.168.10.57"
        assert (await n.up(cam, "", moves.append))[0] == want
        print("same address again: ok")

        got, _ = await n.up(cam, "192.168.10.99", moves.append)                  # typed address: no DHCP
        assert got == "192.168.10.99" and cam["vmac"] not in n.leases and await answers(got, 443) == cam["vmac"]
        try:
            await n.up(cam, "10.0.0.9", moves.append)
            raise AssertionError("wrong network accepted")
        except RuntimeError as e:
            assert "192.168.10.0/24" in str(e)
        print("typed address: ok")

        router.serve("192.168.10.70", "192.168.10.70")
        assert (await n.up(cam, "", moves.append))[0] == "192.168.10.70"
        lease = n.leases[cam["vmac"]]
        lease.ip = "old"                                                         # USR1: renew now. The router confirms the address
        lease.proc.send_signal(signal.SIGUSR1)
        for _ in range(80):
            if moves:
                break
            await asyncio.sleep(0.1)
        assert moves == ["192.168.10.70"], moves
        moves.clear()
        router.serve("192.168.10.80", "192.168.10.80")                           # the router has another range now
        lease.proc.send_signal(signal.SIGUSR1)
        for _ in range(150):
            if moves:
                break
            await asyncio.sleep(0.1)
        assert moves == ["192.168.10.80"], moves
        print("changed address: ok")

        for w in (cam, light):
            await n.down(w)
        assert "cam" not in sh("ip", "link") and procs() == "0" and "lookup 1" not in sh("ip", "rule")

        router.serve("192.168.10.50", "192.168.10.59")                           # the light: address of the camera, or its own
        class Cam:
            light_off = lamp = None
            c = {"name": "Yard", "vmac": cam["vmac"], "lamp_own": False, "lamp_ip": ""}
        lamp = Lamp(Cam, "192.168.10.99", "192.168.10.2", os.path.join(folder, "x-light"), None, lambda: True, n)
        os.makedirs(lamp.folder)
        await lamp._address()
        assert lamp.at == "192.168.10.99" and not lamp.who
        await lamp._leave()
        Cam.c = {**Cam.c, "lamp_own": True}
        await lamp._address()
        from unifi.floodlight import fingerprint
        from pathlib import Path
        mac = "02" + fingerprint(Path(lamp.folder, "light.pem"))[:10]
        got = lamp.at, (await answers(lamp.at, 8080)).replace(":", "")
        assert got[0].startswith("192.168.10.5") and got[1] == mac.lower(), (got, mac)
        await lamp._leave()
        Cam.c = {**Cam.c, "lamp_ip": "192.168.10.98"}
        await lamp._address()
        assert lamp.at == "192.168.10.98" and (await answers(lamp.at, 8080)).replace(":", "") == mac.lower()
        await lamp._leave()
        assert "cam" not in sh("ip", "link") and procs() == "0"
        print("light: ok\nALL OK")
    finally:
        router.close()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
