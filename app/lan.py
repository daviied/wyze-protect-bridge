"""Gives each camera its own IP and MAC address on the LAN (macvlan).

Protect adopts only one third-party camera for each address, so this is necessary for more than one.
"""
import json, logging, subprocess

log = logging.getLogger("lan")


def ip(*a, check=True):
    r = subprocess.run(["ip", *a], capture_output=True, text=True)
    if check and r.returncode:
        raise RuntimeError(r.stderr.strip() or f"ip {' '.join(a)} failed")
    return r.stdout


def parent():
    """The container's macvlan interface: (name, network prefix length, subnet)."""
    for i in json.loads(ip("-j", "-d", "addr")):
        kind = i.get("linkinfo", {}).get("info_kind")
        if kind == "macvlan" and not i["ifname"].startswith("cam"):
            for a in i["addr_info"]:
                if a["family"] == "inet":
                    return i["ifname"], a["prefixlen"], a["local"]
    return None


def keep_web_port():
    """Docker's port map keeps the client's LAN address. Without this rule, the reply would leave
    through the LAN interface and the client would drop it."""
    import ipaddress
    for i in json.loads(ip("-j", "-d", "addr")):
        if i["ifname"] == "lo" or i.get("linkinfo", {}).get("info_kind") == "macvlan":
            continue
        for a in i["addr_info"]:
            if a["family"] == "inet":
                gw = next(ipaddress.ip_interface(f"{a['local']}/{a['prefixlen']}").network.hosts())   # Docker's default
                ip("route", "replace", "default", "via", str(gw), "dev", i["ifname"], "table", "9000")
                subprocess.run(["ip", "rule", "del", "from", a["local"], "lookup", "9000"], capture_output=True)
                ip("rule", "add", "from", a["local"], "lookup", "9000")
                return


def keep_lan(gateway):
    """Packets from the app's own LAN address must leave through its LAN interface. Without this rule, packets to the internet
    go through Docker and the server, and the router sees this address with the MAC of the server."""
    p = parent()
    if p:
        routes(p[0], p[2], p[1], gateway, "9001")


def routes(d, address, prefix, gateway, t):
    import ipaddress
    ip("route", "replace", str(ipaddress.ip_interface(f"{address}/{prefix}").network), "dev", d, "src", address, "table", t)
    ip("route", "replace", *(["default", "via", gateway, "dev", d] if gateway else ["unreachable", "default"]), "table", t)
    subprocess.run(["ip", "rule", "del", "from", address, "lookup", t], capture_output=True)
    ip("rule", "add", "from", address, "lookup", t)


def own():
    """The addresses of the app itself. The web page must not use the camera addresses: Protect adopts a light on port 8080 there."""
    return [a["local"] for i in json.loads(ip("-j", "addr")) if not i["ifname"].startswith("cam") for a in i["addr_info"] if a["family"] == "inet"]


def dev_name(cam):
    return "cam" + cam["vmac"].replace(":", "")[-8:]


def table(cam):
    return str(10000 + int(cam["vmac"].replace(":", "")[-4:], 16))


def make(cam):
    """A network interface with the MAC of this camera, still with no address."""
    p, d = parent(), dev_name(cam)
    if not p:
        raise RuntimeError("The container has no LAN network. See the compose file")
    down(cam)
    ip("link", "add", d, "link", p[0], "address", cam["vmac"], "type", "macvlan", "mode", "bridge")
    ip("link", "set", d, "up")
    return d


def check(address):
    import ipaddress
    p = parent()
    if not p:
        raise RuntimeError("The container has no LAN network. See the compose file")
    net = ipaddress.ip_interface(f"{p[2]}/{p[1]}").network
    if ipaddress.ip_address(address) not in net or address == p[2]:
        raise RuntimeError(f"{address} is not possible. It must be a free address in {net}")
    return net


def give(cam, address, gateway):
    net, d, t = check(address), dev_name(cam), table(cam)
    ip("addr", "add", f"{address}/{net.prefixlen}", "dev", d, "noprefixroute")
    routes(d, address, net.prefixlen, gateway, t)         # replies from this address must leave through this interface


def up(cam, gateway):
    check(cam["ip"])
    try:
        d = make(cam)
        give(cam, cam["ip"], gateway)
    except RuntimeError:
        down(cam)
        raise
    return d


def down(cam):
    while subprocess.run(["ip", "rule", "del", "lookup", table(cam)], capture_output=True).returncode == 0:
        pass
    ip("link", "del", dev_name(cam), check=False)
