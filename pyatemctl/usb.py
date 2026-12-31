"""Discover USB-connected Mini Pro ISO switchers and their Linux NCM interfaces."""

from __future__ import annotations

import ipaddress
import json
from pathlib import Path
import subprocess

SYSFS = Path("/sys/bus/usb/devices")


def _ip(*args):
    return json.loads(subprocess.check_output(["ip", "-j", "-4", *args], timeout=5))


def devices():
    """Match switchers by VID/PID and correlate video nodes with the USB network function."""
    result = []
    for path in sorted(SYSFS.glob("*-*")):
        try:
            if (path / "idVendor").read_text().strip() != "1edb" or (
                path / "idProduct"
            ).read_text().strip() != "be56":
                continue
            nodes = [
                f"/dev/{n.name}"
                for n in path.glob("*/video4linux/video*")
                if (n / "index").read_text().strip() == "0"
            ]
            nic = next(path.glob("*/net/*"), None)
            item = {
                "port": path.name,
                "serial": (path / "serial").read_text().strip(),
                "speed_mbps": int((path / "speed").read_text()),
                "video": nodes,
                "interface": nic.name if nic else None,
            }
        except FileNotFoundError:
            continue
        if nic:
            links = _ip("address", "show", "dev", nic.name)
            item["ipv4"] = [a for link in links for a in link["addr_info"]]
        result.append(item)
    return result


def peer(port=None):
    """Require an unambiguous, directly routed peer on a verified USB interface."""
    cards = [d for d in devices() if port is None or d["port"] == port]
    if len(cards) != 1:
        raise RuntimeError(f"Found {len(cards)} switchers. Check devices or select --usb PORT.")
    card = cards[0]
    targets = set()
    for addr in card.get("ipv4", []):
        if addr.get("address") and addr["address"] != addr["local"]:
            targets.add(addr["address"])
        elif addr["prefixlen"] == 30:
            network = ipaddress.ip_interface(f"{addr['local']}/30").network
            targets.update(str(ip) for ip in network.hosts() if str(ip) != addr["local"])
    if len(targets) != 1:
        raise RuntimeError("Configure USB networking with udhcpc or specify --host IP")
    address = targets.pop()
    routes = _ip("route", "get", address)
    if not routes or routes[0].get("dev") != card["interface"] or "gateway" in routes[0]:
        raise RuntimeError("The switcher address does not route directly over USB")
    return address
