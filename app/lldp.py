"""LLDP: each camera and light tells the switch who it is. UniFi Network uses this to draw them below the server.

The server must announce itself also (package lldpd on the server), because this container has no part in the server's own address.
"""
import socket, struct

GROUP = bytes.fromhex("0180c200000e")                     # nearest bridge: a switch does not send this to other ports
EVERY, HOLD = 30, 120


def tlv(kind, data):
    return struct.pack("!H", kind << 9 | len(data)) + data


def frame(vmac, name, address, hold=HOLD):
    mac = bytes.fromhex(vmac.replace(":", ""))
    out = GROUP + mac + b"\x88\xcc" + tlv(1, b"\x04" + mac) + tlv(2, b"\x03" + mac) + tlv(3, struct.pack("!H", hold))
    if hold:
        out += (tlv(4, b"eth0") + tlv(5, name.encode()[:200]) + tlv(6, b"Wyze Protect Bridge") + tlv(7, struct.pack("!HH", 0x80, 0x80))      # an end station
                + tlv(8, b"\x05\x01" + socket.inet_aton(address) + b"\x02" + struct.pack("!I", 1) + b"\x00"))
    return (out + tlv(0, b"")).ljust(60, b"\x00")


def send(ifname, *what):
    with socket.socket(socket.AF_PACKET, socket.SOCK_RAW) as s:
        s.bind((ifname, 0))
        s.send(frame(*what))
