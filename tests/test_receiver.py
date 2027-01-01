"""Verify stream configuration, cleanup and private receiver routing."""

import struct
from unittest.mock import MagicMock
import pytest

from pyatemctl import receiver, switcher
from tests.test_control import INITIAL, field, packet


def service(name=b"original", url=b"rtmps://example.org", key=b"", rates=(6000000, 9000000)):
    """Encode an inbound streaming profile."""
    return field("SRSU", struct.pack(">64s512s512sII", name, url, key, *rates))


LAN = "192.168.1.7"
SRT = service(b"Local SRT", b"srt://192.168.1.7:9000", rates=(9000000, 9000000))
LIVE = packet("StRS", 0, 4)
IDLE = packet("StRS", 0, 1)


def connection(*updates):
    """Connect to an emulated Mini Pro ISO."""
    link = MagicMock()
    link.__enter__.return_value = link
    link.receive.side_effect = [INITIAL + updates[0], *updates[1:]]
    unit = switcher.Switcher(link)
    unit.sync()
    return unit


def test_restore_on_exception():
    """Stop before restoring the previous URL, service name and rates."""
    unit = connection(service(), SRT, LIVE, IDLE, service())
    with pytest.raises(ValueError, match="aborted"):
        with unit.local_stream(LAN, 9000):
            assert unit.state["streaming"]["active"]
            raise ValueError("aborted")
    sent = [call.args[0] for call in unit.transport.send.call_args_list]
    assert [p[4:8] for p in sent] == [b"CRSS", b"StrR", b"StrR", b"CRSS"]
    assert sent[0][8] == 15 and sent[0][73 : 73 + 22].rstrip(b"\x00") == b"srt://192.168.1.7:9000"
    assert sent[2][8:] == bytes(4)
    assert sent[3][9:1097] == service()[8:1096]
    assert sent[3][-8:] == service()[-8:]


def test_recover_control(monkeypatch):
    """A lost stop ACK requires a fresh state check before any recovery."""
    unit = connection(service(), SRT, LIVE)
    unit.transport.send.side_effect = [None, None, TimeoutError()]
    fresh = MagicMock()
    fresh.__enter__.return_value = fresh
    fresh.receive.side_effect = [INITIAL + SRT + LIVE, IDLE, service()]
    monkeypatch.setattr(switcher, "Ethernet", lambda _: fresh)
    with unit.local_stream(LAN, 9000):
        pass
    assert [c.args[0][4:8] for c in fresh.send.call_args_list] == [b"StrR", b"CRSS"]


@pytest.mark.parametrize(
    "profile,host,port",
    [
        (service(key=b"hidden"), LAN, 9000),
        (service(), "8.8.8.8", 9000),
        (service(), LAN, 0),
        (service() + LIVE, LAN, 9000),
    ],
)
def test_refuse(profile, host, port):
    """No secrets in public state and no writes for invalid targets or busy inputs."""
    unit = connection(profile)
    assert "hidden" not in str(unit.state)
    with pytest.raises((RuntimeError, ValueError)), unit.local_stream(host, port):
        pytest.fail("unexpected stream")
    unit.transport.send.assert_not_called()


def test_receive(tmp_path, monkeypatch):
    """Use video stream copy and confirm control cleanup after the file closes."""
    output = tmp_path / "take.mkv"
    link = MagicMock()
    link.__enter__.return_value = link
    link.receive.side_effect = [INITIAL + service(), SRT, LIVE, b"", IDLE, service()]
    monkeypatch.setattr(receiver, "Ethernet", lambda _: link)
    monkeypatch.setattr(receiver, "local_address", lambda _: LAN)
    popen = MagicMock()
    process = popen.return_value.__enter__.return_value
    process.poll.side_effect = [None, 0, 0]
    process.returncode = 0
    monkeypatch.setattr(receiver.subprocess, "Popen", popen)

    def start(*_):
        output.write_bytes(b"video")
        return popen.return_value

    popen.side_effect = start
    assert receiver.capture("switch", output, 5)["bytes"] == 5
    cmd = popen.call_args.args[0]
    assert "copy" in cmd and cmd[cmd.index("-i") + 1].startswith("srt://192.168.1.7:9000?")
    with pytest.raises(FileExistsError), receiver.listener(LAN, 9000, output, 5):
        pytest.fail("overwriting file")
