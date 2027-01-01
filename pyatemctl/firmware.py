"""ATEM Mini Pro ISO firmware inspection and guarded Ethernet updates."""

import hashlib
import json
import re
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from ipaddress import IPv4Address
from pathlib import Path
from struct import Struct

from tqdm import tqdm

MODEL = "ATEM Mini Pro ISO"
VENDOR = 0x1EDB
PRODUCT = 0xBE56
HEADER = Struct(">32xH6xIH2xI16xHH8x")
PREFIX = "/admin/api/v1/"


def inspect_image(image: bytes) -> dict:
    """Validate a Mini Pro ISO data file and hash the complete image."""
    if len(image) <= HEADER.size:
        raise ValueError("missing firmware header or payload")
    magic, length, size, payload, vendor, product = HEADER.unpack_from(image)
    if magic != 0xBDBD or size != HEADER.size - 32:
        raise ValueError("unrecognized firmware header")
    if length != size + payload or len(image) != HEADER.size + payload:
        raise ValueError("inconsistent firmware lengths")
    if (vendor, product) != (VENDOR, PRODUCT):
        raise ValueError(f"firmware for {vendor:04x}:{product:04x}, expected Mini Pro ISO")
    return {
        "model": MODEL,
        "product": f"{product:04x}",
        "payload_bytes": payload,
        "sha256": hashlib.sha256(image).hexdigest(),
    }


def admin_request(host, endpoint, data=None):
    """Make one direct request, without proxies, redirection or automatic retries."""
    method = "GET" if data is None else "PUT"
    address = IPv4Address(host)
    if address.is_multicast or address.is_unspecified or address.is_reserved:
        raise ValueError("expected a unicast switcher IPv4 address")
    try:
        with closing(HTTPConnection(str(address), timeout=60)) as conn:
            if isinstance(data, dict):
                conn.request(
                    method, PREFIX + endpoint, json.dumps(data).encode(), {"Content-Type": "application/json"}
                )
            else:
                conn.request(method, PREFIX + endpoint, data)
            with conn.getresponse() as response:
                if response.status != 200:
                    if isinstance(data, dict):
                        raise RuntimeError(f"{endpoint}: HTTP {response.status} {response.read(1024)!r}")
                    raise RuntimeError(f"{endpoint}: HTTP {response.status}")
                body = response.read()
    except (OSError, HTTPException) as exc:
        raise RuntimeError(f"{endpoint}: {exc}") from exc
    if not body and endpoint.startswith("firmware/upload/"):
        return {}
    reply = json.loads(body)
    if not isinstance(reply, dict) or reply.get("success", method == "GET") is not True:
        raise RuntimeError(f"{endpoint}: switcher did not confirm success")
    result = reply.get("response", {} if method == "PUT" else None)
    if not isinstance(result, dict):
        raise ValueError(f"{endpoint}: invalid response")
    return result


def _text(data, field):
    value = data.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"missing or invalid {field}")
    return value


def inventory(host: str) -> dict:
    """Read current device identity, firmware version and HTTP update capability."""
    capabilities = admin_request(host, "capabilities")
    for key in ("setupBasic", "firmware"):
        capability = capabilities.get(key)
        version = capability.get("version") if isinstance(capability, dict) else None
        if not isinstance(version, int) or isinstance(version, bool) or version != 1:
            raise ValueError(f"expected {key} API v1")
    basic = admin_request(host, "setupBasic")
    info = admin_request(host, "firmware/info")
    if basic.get("productName") != MODEL or _text(info, "product id").lower() != f"{PRODUCT:04x}":
        raise ValueError("expected ATEM Mini Pro ISO (be56)")
    return {
        "host": host,
        "model": MODEL,
        "name": _text(basic, "deviceName"),
        "installed": _text(basic, "software"),
        "hardware": _text(info, "hardware version"),
        "filename": f"data-{PRODUCT:04x}.bin",
    }


def _check_identity(current, name, hardware, version):
    for key, expected in (("name", name), ("hardware", hardware), ("installed", version)):
        if current[key] != expected:
            raise ValueError(f"expected {key} {expected!r}, found {current[key]!r}")


def require_idle(host):
    """Reject changes while recording or streaming, including unknown states."""
    from .ethernet import Ethernet
    from .switcher import Switcher

    with Ethernet(host) as transport:
        state = Switcher(transport).sync()
    if state.get("product") != MODEL:
        raise RuntimeError("UDP switcher identity does not match HTTP")
    for key, idle in (("recording", (0, 2)), ("streaming", (1,))):
        status = state.get(key, {})
        flags = status.get("flags")
        if status.get("active") is not False or isinstance(flags, bool) or flags not in idle:
            raise RuntimeError(f"{key} active or unknown")


def _upload(host, image):
    with tqdm(total=3, desc="Firmware", unit="step") as progress:
        session = admin_request(host, "firmware/updateStart", b"")
        token = _text(session, "upload_name")
        if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", token):
            raise ValueError("invalid upload_name")
        progress.update()
        admin_request(host, f"firmware/upload/{token}", memoryview(image)[HEADER.size :])
        progress.update()
        admin_request(host, "firmware/updateFinalize", b"")
        progress.update()


def upgrade(host: str, image: bytes, *, sha256: str, name: str, hardware: str, installed: str, apply=False):
    """Preflight an immutable image. Upload only on explicit opt-in."""
    if not isinstance(image, bytes):
        raise TypeError("pass immutable firmware bytes")
    image_info = inspect_image(image)
    if sha256.lower() != image_info["sha256"]:
        raise ValueError("firmware SHA-256 mismatch")
    current = inventory(host)
    _check_identity(current, name, hardware, installed)
    require_idle(host)
    if apply is True:
        _upload(host, image)
    return {
        "device": current,
        "image": image_info,
        "result": "finalized, verification pending" if apply is True else "dry run",
    }


def _run(args):
    if args.operation == "inspect":
        return inspect_image(args.image.read_bytes())
    if args.operation == "upgrade":
        return upgrade(
            args.host,
            args.image.read_bytes(),
            name=args.name,
            hardware=args.hardware,
            installed=args.installed,
            sha256=args.sha256,
            apply=args.apply,
        )
    current = inventory(args.host)
    if args.operation == "verify":
        _check_identity(current, args.name, args.hardware, args.expected)
    return current


def add_commands(subparsers):
    """Register the firmware CLI."""
    group = subparsers.add_parser("firmware", help="Mini Pro ISO firmware management")
    group.set_defaults(run=_run)
    commands = group.add_subparsers(dest="operation", required=True)
    commands.add_parser("inspect", help="check an extracted image").add_argument("image", type=Path)
    status = commands.add_parser("status", help="read switcher identity and firmware")
    verify = commands.add_parser("verify", help="verify identity and version after reboot")
    update = commands.add_parser("upgrade", help="preflight or apply an image", allow_abbrev=False)
    for command in (status, verify, update):
        command.add_argument("--host", required=True, help="switcher hostname or IPv4 address")
    for command in (verify, update):
        command.add_argument("--name", required=True, help="expected device name")
        command.add_argument("--hardware", required=True, help="hardware revision from status")
    verify.add_argument("--expected", required=True, help="expected installed firmware")
    update.add_argument("image", type=Path)
    update.add_argument("--installed", required=True, help="expected current firmware")
    update.add_argument("--sha256", required=True, help="trusted SHA-256 of the complete extracted file")
    update.add_argument("--apply", action="store_true", help="write to device and trigger reboot")
