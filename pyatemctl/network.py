"""Inspect physical Ethernet and configure local IPv4 access over USB."""

from ipaddress import IPv4Interface

from . import firmware, usb

ENDPOINT = "network/interfaces"


def ethernet(host):
    """Return the built-in Ethernet interface, excluding NCM and USB adapters."""
    entries = firmware.admin_request(host, ENDPOINT)["interfaces"]
    ports = [e for e in entries if e["name"] == "Ethernet" and e["physicallyPresent"]]
    if len(ports) != 1:
        raise RuntimeError("Expected one physical ATEM Ethernet port")
    return ports[0]


def _plan(address):
    if address is None:
        return {"type": "DHCP"}
    ip = IPv4Interface(address)
    if (
        ip.ip in (ip.network.network_address, ip.network.broadcast_address)
        or ip.ip.is_multicast
        or ip.ip.is_reserved
        or ip.ip.is_loopback
        or ip.ip.is_unspecified
    ):
        raise ValueError("Expected a usable unicast IPv4 address with subnet prefix")
    return {
        "type": "Static",
        "manualConfig": {
            "address": str(ip.ip),
            "netmask": str(ip.netmask),
            "gateway": "0.0.0.0",
            "dnsServers": [],
        },
    }


def configure(mac, *, address=None, port=None, apply=False):
    """Plan or apply static local-subnet addressing or DHCP using a verified USB route."""
    host = usb.peer(port)
    firmware.inventory(host)
    before = ethernet(host)
    if not mac or before["macAddress"].lower().replace("-", ":") != mac.lower().replace("-", ":"):
        raise ValueError("Ethernet MAC mismatch")
    desired = _plan(address)
    if address and IPv4Interface(host).ip in IPv4Interface(address).network:
        raise ValueError("Ethernet subnet overlaps USB peer")
    if not apply:
        return {"current": before, "requested": desired}
    if any(before.get(key) != value for key, value in desired.items()):
        firmware.require_idle(host)
        firmware.admin_request(
            host,
            ENDPOINT,
            {
                "interfaces": [
                    {"id": int(before["id"]), "type": desired["type"], **desired.get("manualConfig", {})}
                ]
            },
        )
    after = ethernet(host)
    if after["macAddress"] != before["macAddress"] or any(after.get(k) != v for k, v in desired.items()):
        raise RuntimeError("Ethernet configuration not confirmed. Inspect network status over USB.")
    return after


def add_commands(sub):
    """Register Ethernet status and USB-only provisioning commands."""
    group = sub.add_parser("network").add_subparsers(required=True)
    status = group.add_parser("status")
    target = status.add_mutually_exclusive_group()
    target.add_argument("--host")
    target.add_argument("--usb")
    status.set_defaults(run=lambda a: ethernet(a.host or usb.peer(a.usb)))
    config = group.add_parser("configure", allow_abbrev=False)
    config.add_argument("--usb")
    config.add_argument("--mac", required=True)
    mode = config.add_mutually_exclusive_group(required=True)
    mode.add_argument("--static", metavar="ADDRESS/PREFIX", help="isolated subnet without gateway or DNS")
    mode.add_argument("--dhcp", action="store_true")
    config.add_argument("--apply", action="store_true")
    config.set_defaults(run=lambda a: configure(a.mac, address=a.static, port=a.usb, apply=a.apply))
