"""Transcript tests for a single Mini Pro ISO. No network or real image is used."""

# pylint: disable=missing-function-docstring

import argparse
import hashlib
import json
import struct
from contextlib import nullcontext
from unittest.mock import MagicMock

import pytest

from pyatemctl import firmware

HOST = "192.0.2.1"
IDENTITY = ["--host", HOST, "--name", "studio", "--hardware", "0100"]
PAYLOAD = b"synthetic test payload"


def image_bytes():
    header = bytearray(80)
    struct.pack_into(">H", header, 32, 0xBDBD)
    struct.pack_into(">IH", header, 40, 48 + len(PAYLOAD), 48)
    struct.pack_into(">I", header, 48, len(PAYLOAD))
    struct.pack_into(">HH", header, 68, 0x1EDB, 0xBE56)
    return bytes(header) + PAYLOAD


def run(*argv):
    parser = argparse.ArgumentParser()
    firmware.add_commands(parser.add_subparsers())
    args = parser.parse_args(["firmware", *argv])
    return args.run(args)


@pytest.fixture(name="card")
def switcher_fixture(monkeypatch):
    replies = {
        "capabilities": {"response": {"setupBasic": {"version": 1}, "firmware": {"version": 1}}},
        "setupBasic": {
            "response": {"productName": "ATEM Mini Pro ISO", "deviceName": "studio", "software": "9.5.1"}
        },
        "firmware/info": {"response": {"product id": "BE56", "hardware version": "0100"}},
        "firmware/updateStart": {"success": True, "response": {"upload_name": "u.bin"}},
        "firmware/upload/u.bin": None,
        "firmware/updateFinalize": {"success": True},
    }
    state = {
        "product": "ATEM Mini Pro ISO",
        "recording": {"active": False, "flags": 2},
        "streaming": {"active": False, "flags": 1},
    }
    puts = []

    def request(method, path, data):
        assert path.startswith("/admin/api/v1/")
        key = path.removeprefix("/admin/api/v1/")
        if method == "PUT":
            puts.append((key, bytes(data)))
        reply = replies[key]
        if isinstance(reply, Exception):
            raise reply
        response.status = reply if isinstance(reply, int) else 200
        response.read.return_value = b"" if reply is None else json.dumps(reply).encode()

    response = MagicMock()
    conn = MagicMock()
    conn.request.side_effect = request
    conn.getresponse.return_value = nullcontext(response)
    monkeypatch.setattr(firmware, "HTTPConnection", lambda addr, timeout: conn)
    monkeypatch.setattr("pyatemctl.ethernet.Ethernet", lambda host: nullcontext())
    monkeypatch.setattr("pyatemctl.switcher.Switcher.sync", lambda self: state)
    return replies, state, puts


@pytest.fixture(name="args")
def upgrade_args(tmp_path):
    path = tmp_path / "data-be56.bin"
    path.write_bytes(image_bytes())
    return [
        "upgrade",
        str(path),
        *IDENTITY,
        "--installed",
        "9.5.1",
        "--sha256",
        hashlib.sha256(image_bytes()).hexdigest(),
    ]


def test_status_inspection_and_dry_run(card, args):
    current = run("status", "--host", HOST)
    assert current["filename"] == "data-be56.bin"
    assert current["installed"] == "9.5.1"
    assert run("inspect", args[1])["payload_bytes"] == len(PAYLOAD)
    assert run(*args)["result"] == "dry run"
    assert run("verify", *IDENTITY, "--expected", "9.5.1") == current
    with pytest.raises(ValueError, match="installed"):
        run("verify", *IDENTITY, "--expected", "9.6")
    assert not card[2]


def test_upgrade_sends_only_payload(card, args):
    card[1]["recording"]["flags"] = 0
    assert "verification pending" in run(*args, "--apply")["result"]
    assert card[2] == [
        ("firmware/updateStart", b""),
        ("firmware/upload/u.bin", PAYLOAD),
        ("firmware/updateFinalize", b""),
    ]


@pytest.mark.parametrize("offset", [32, 40, 44, 48, 68, 70])
def test_bad_image_never_reaches_device(offset):
    image = bytearray(image_bytes())
    image[offset] ^= 1
    with pytest.raises(ValueError):
        firmware.inspect_image(bytes(image))


def test_truncation_and_invalid_address():
    with pytest.raises(ValueError, match="missing firmware"):
        firmware.inspect_image(image_bytes()[:80])
    with pytest.raises(ValueError, match="unicast"):
        firmware.inventory("224.0.0.1")


@pytest.mark.parametrize("flag", ["--name", "--hardware", "--installed", "--sha256"])
def test_failed_precondition_blocks_all_puts(card, args, flag):
    args[args.index(flag) + 1] = "mismatch"
    with pytest.raises(ValueError):
        run(*args, "--apply")
    assert not card[2]


@pytest.mark.parametrize("activity", ["recording", "streaming"])
@pytest.mark.parametrize(
    "key,value",
    [("active", True), ("active", None), ("active", 0), ("flags", None), ("flags", True), ("flags", 0x40)],
)
def test_require_positive_idle_state(card, args, activity, key, value):
    card[1][activity][key] = value
    with pytest.raises(RuntimeError, match=activity):
        run(*args, "--apply")
    assert not card[2]


@pytest.mark.parametrize(
    "endpoint,response,count",
    [
        ("capabilities", {"response": []}, 0),
        ("capabilities", {"response": {"setupBasic": {"version": 1}, "firmware": {"version": True}}}, 0),
        ("setupBasic", {"response": {"productName": "ATEM Mini Pro"}}, 0),
        ("firmware/info", {"response": {"product id": "BE7C"}}, 0),
        ("firmware/updateStart", {"success": True, "response": {}}, 1),
        ("firmware/updateStart", {"success": True, "response": {"upload_name": "../elsewhere"}}, 1),
        ("firmware/upload/u.bin", 307, 2),
        ("firmware/upload/u.bin", TimeoutError(), 2),
        ("firmware/upload/u.bin", {"success": False}, 2),
        ("firmware/updateFinalize", {"success": 1}, 3),
    ],
)
def test_fail_closed_without_retry_or_redirect(card, args, endpoint, response, count):
    card[0][endpoint] = response
    with pytest.raises((ValueError, RuntimeError)):
        run(*args, "--apply")
    assert len(card[2]) == count


def test_require_matching_udp_product(card, args):
    card[1]["product"] = "ATEM Mini"
    with pytest.raises(RuntimeError, match="identity"):
        run(*args, "--apply")
    assert not card[2]
