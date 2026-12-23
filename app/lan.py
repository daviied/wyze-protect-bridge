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


def own():
    """The addresses of the app itself. The web page must not use the camera addresses: Protect adopts a light on port 8080 there."""
    return [a["local"] for i in json.loads(ip("-j", "addr")) if not i["ifname"].startswith("cam") for a in i["addr_info"] if a["family"] == "inet"]


def dev_name(cam):
    return "cam" + cam["vmac"].replace(":", "")[-8:]


def up(cam, gateway):
    import ipaddress
    p = parent()
    if not p:
        raise RuntimeError("The container has no LAN network. See the compose file")
    name, bits, own = p
    net = ipaddress.ip_interface(f"{own}/{bits}").network
    if ipaddress.ip_address(cam["ip"]) not in net or cam["ip"] == own:
        raise RuntimeError(f"Address must be a free address in {net}")
    d, table = dev_name(cam), str(10000 + int(cam["vmac"].replace(":", "")[-4:], 16))
    down(cam)
    ip("link", "add", d, "link", name, "address", cam["vmac"], "type", "macvlan", "mode", "bridge")
    try:
        ip("addr", "add", f"{cam['ip']}/{bits}", "dev", d, "noprefixroute")
        ip("link", "set", d, "up")
        # Replies from this address must leave through this interface.
        ip("route", "replace", str(net), "dev", d, "src", cam["ip"], "table", table)
        if gateway:
            ip("route", "replace", "default", "via", gateway, "dev", d, "table", table)
        ip("rule", "add", "from", cam["ip"], "lookup", table)
    except RuntimeError:
        down(cam)
        raise
    return d


def down(cam):
    table = str(10000 + int(cam["vmac"].replace(":", "")[-4:], 16))
    while subprocess.run(["ip", "rule", "del", "lookup", table], capture_output=True).returncode == 0:
        pass
    ip("link", "del", dev_name(cam), check=False)
