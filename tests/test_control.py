"""Control wire formats and observed switcher state."""

import json
import struct
from unittest.mock import MagicMock
import pytest
from pyatemctl import cli, usb
from pyatemctl.switcher import Switcher, field, fields


def packet(code, *data):
    """Encode byte-valued test fields."""
    return field(code, bytes(data))


INITIAL = b"".join(
    [
        field("_pin", struct.pack(">40sB", b"Mini", 15)),
        packet("_ver", 0, 2, 0, 32),
        packet("VidM", 9),
        field("InPr", struct.pack(">H20s4s8xBB", 2, b"Camera", b"C2", 1, 1)),
        packet("PrgI", 0, 0, 0, 1),
        packet("PrvI", 0, 0, 0, 2),
        packet("AuxS", 0, 0, 0, 1),
        packet("FtbS", 0, 0, 0),
        packet("TrPs", 0, 0),
        packet("RTMS", 0, 2),
        packet("StRS", 0, 1),
        packet("ISOi", 0),
        packet("MRPr", 0, 0, 255, 255),
        packet("InCm"),
    ]
)


def connected(*updates):
    """Synchronize a session with queued changes."""
    link = MagicMock()
    link.receive.side_effect = [INITIAL, *updates]
    unit = Switcher(link)
    unit.sync()
    return unit


@pytest.mark.parametrize("bad", [b"x", bytes(8), b"\x00\x09" + bytes(6)])
def test_bad_fields(bad):
    """Reject incomplete and non-advancing fields."""
    with pytest.raises(ValueError):
        list(fields(bad))


def test_session_errors():
    """Require identification and confirmation."""
    with pytest.raises(ValueError):
        field("abc", b"")
    unit = connected(packet("VidM"))
    with pytest.raises(ValueError, match="Malformed"):
        unit.receive()
    unit.timeout = 0
    with pytest.raises(TimeoutError):
        unit.route("program", 2)
    unit = Switcher(MagicMock())
    unit.transport.receive.return_value = packet("StRS", 0, 1) + packet("InCm")
    with pytest.raises(RuntimeError, match="identification"):
        unit.sync()
    with pytest.raises(RuntimeError, match="synchronized"):
        unit.streaming(True)


@pytest.mark.parametrize(
    "command,response,wire",
    [
        ("program 2", packet("PrgI", 0, 0, 0, 2), b"CPgI" + bytes([0, 0, 0, 2])),
        ("aux 2", packet("AuxS", 0, 0, 0, 2), b"CAuS" + bytes([1, 0, 0, 2])),
        ("cut", packet("PrgI", 0, 0, 0, 2), b"DCut" + bytes(4)),
        ("auto", packet("PrgI", 0, 0, 0, 2), b"DAut" + bytes(4)),
        ("record start", packet("RTMS", 0, 1), b"RcTM" + bytes([1, 0, 0, 0])),
        ("stream start", packet("StRS", 0, 4), b"StrR" + bytes([1, 0, 0, 0])),
        ("macro 3", packet("MRPr", 1, 0, 0, 3), b"MAct" + bytes([0, 3, 0, 0])),
        ("video-mode 1080p30", packet("VidM", 26), b"CVdM" + bytes([26, 0, 0, 0])),
        ("black on", packet("FtbS", 0, 1, 0), b"FtbA" + bytes([0, 0, 0, 0])),
        ("doctor", packet("Time", 1, 2, 3, 4), b"TiRq"),
        ("watch", packet("RTMR", 1, 2, 3, 4), None),
        ("status", b"", None),
    ],
)
def test_commands(command, response, wire, monkeypatch, capsys):
    """Verify CLI dispatch, wire bytes and returned state."""
    link = MagicMock()
    link.__enter__.return_value = link
    link.receive.side_effect = [INITIAL, response]
    monkeypatch.setattr(cli, "Ethernet", lambda _: link)
    monkeypatch.setattr(cli.firmware, "inventory", lambda _: {})
    assert cli.main([*command.split(), "--host", "192.0.2.1"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result.get("state", result)["video_mode"] == (
        "1080p30" if command.startswith("video") else "1080p24"
    )
    if wire:
        link.send.assert_called_once_with(struct.pack(">I", (len(wire) + 4) << 16) + wire)
    else:
        link.send.assert_not_called()


def test_recording():
    """Confirm recording options before start and await final stop."""
    disk = field("RTMD", struct.pack(">IIH64s", 3, 300, 2, b"SSD"))
    unit = connected(
        disk + field("RMSu", b"clip".ljust(128, b"\0")),
        packet("ISOi", 1),
        packet("RMTS", 0, 1),
        packet("RTMS", 0, 128),
        packet("RTMS", 0, 2) + field("RTMD", struct.pack(">IIH64s", 3, 0, 32, b"")),
    )
    with pytest.raises(ValueError):
        unit.recording(True, filename="../clip")
    assert unit.recording(True, filename="clip", iso=True)["disks"][3]["seconds_left"] == 300
    assert [c.args[0][4:8] for c in unit.transport.send.call_args_list] == [b"CRMS", b"ISOi", b"RcTM"]
    with pytest.raises(RuntimeError):
        unit.recording(True, iso=False)
    assert not unit.recording(False)["disks"]


def test_guards():
    """Avoid unsafe, invalid and redundant writes."""
    unit = connected(
        packet("RTMS", 0, 0) + packet("StRS", 0, 2) + packet("FtbS", 0, 0, 1) + packet("TrPs", 0, 1)
    )
    unit.receive()
    unit.route("preview", 2)
    for action in (unit.recording, unit.streaming, unit.black, unit.video_mode):
        with pytest.raises(RuntimeError):
            action(True)
    with pytest.raises(RuntimeError):
        unit.transition()
    with pytest.raises(ValueError):
        unit.route("aux", 400)
    unit.transport.send.assert_not_called()


def test_usb(tmp_path, monkeypatch, capsys):
    """Map capture nodes and require direct routing on the same USB port."""
    root = tmp_path / "1-2"
    (root / "nic/net/usb0").mkdir(parents=True)
    (root / "cam/video4linux/video9").mkdir(parents=True)
    for name, value in {
        "idVendor": "1edb",
        "idProduct": "be56",
        "serial": "test",
        "speed": "480",
        "cam/video4linux/video9/index": "0",
    }.items():
        (root / name).write_text(value)
    monkeypatch.setattr(usb, "SYSFS", tmp_path)
    address = {"local": "192.0.2.1", "prefixlen": 30}
    route = {"dev": "usb0"}
    monkeypatch.setattr(
        usb.subprocess,
        "check_output",
        lambda args, timeout: json.dumps([route if "route" in args else {"addr_info": [address]}]),
    )
    assert cli.main(["devices"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["video"] == ["/dev/video9"]
    assert usb.peer() == "192.0.2.2"
    address.update(address="192.0.2.3", prefixlen=32)
    assert usb.peer("1-2") == "192.0.2.3"
    route["dev"] = "eth0"
    assert cli.main(["status"]) == 1
    with pytest.raises(RuntimeError):
        usb.peer("wrong")
    address.pop("address")
    with pytest.raises(RuntimeError):
        usb.peer()


def test_keyer_state_and_command():
    """Only target the Mini's first upstream keyer, preserving downstream status."""
    unit = connected(packet("KeOn", 0, 0, 1, 0) + packet("DskS", 0, 0, 1, 1), packet("KeOn", 0, 0, 0, 0))
    with pytest.raises(RuntimeError):
        unit.upstream_key(False)
    state = unit.receive()
    assert state["upstream_key"] and not state["downstream_key"]
    unit.upstream_key(False)
    assert not state["upstream_key"]
    unit.transport.send.assert_called_once_with(packet("CKOn", 0, 0, 0, 0))
