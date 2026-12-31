"""ATEM UDP scenarios with independently encoded switcher packets."""

import struct
from unittest.mock import Mock, call

import pytest

from pyatemctl import ethernet
from pyatemctl.ethernet import Ethernet

HELLO = bytes.fromhex("10 14 52 13 00 00 00 00 00 00 00 00 02 00 80 03 00 00 00 00")
INITIAL = bytes.fromhex("08 14 80 03 00 00 00 00 00 00 00 01 00 08 00 00") + b"InCm"
CONFIRM = bytes.fromhex("80 0c 80 03 00 01 00 00 00 00 00 00")
CUT = b"\0\x0c\0\0DCut\0\0\0\0"
PROGRAM = b"\0\x0c\0\0PrgI\0\0\0\x02"


@pytest.fixture(name="wire")
def fake_switcher(monkeypatch):
    """Model a connected datagram socket with deterministic handshake identity."""
    wire = Mock()
    monkeypatch.setattr(ethernet.socket, "socket", Mock(return_value=wire))
    monkeypatch.setattr(ethernet.secrets, "randbelow", lambda _: 0x5213)
    return wire


def state(seq, fields=b"", flags=0x0800):
    """Switcher state datagram for session 0x8003."""
    return struct.pack("!HH6xH", flags | (12 + len(fields)), 0x8003, seq) + fields


def test_handshake(wire):
    """Retry the handshake ACK, adopt the assigned session and acknowledge keepalives."""
    wire.recv.side_effect = [HELLO, HELLO, INITIAL, state(2), state(3), TimeoutError]
    with Ethernet("switcher") as link:
        wire.connect.assert_called_once_with(("switcher", 9910))
        assert link.receive() == INITIAL[12:]
        assert link.receive() == b""
        assert link.receive() == b""
        response = call(bytes.fromhex("80 0c 52 13 00 00 00 00 00 00 00 00"))
        assert wire.send.call_args_list == [
            call(bytes.fromhex("10 14 52 13 00 00 00 00 00 3a 00 00 01 00 00 00 00 00 00 00")),
            response,
            response,
            call(CONFIRM),
            call(bytes.fromhex("80 0c 80 03 00 02 00 00 00 61 00 00")),
            call(bytes.fromhex("80 0c 80 03 00 03 00 00 00 00 00 00")),
        ]
        with pytest.raises(TimeoutError):
            link.receive()
    wire.close.assert_called_once()
    with pytest.raises(ConnectionError, match="with block"):
        link.receive()


@pytest.mark.parametrize(
    "responses",
    [
        [b"short"],
        [HELLO[:-1]],
        [HELLO[:12] + b"\x04" + bytes(7)],
        [HELLO[:2] + b"\x01\x02" + HELLO[4:]],
        [HELLO, CONFIRM],
        [HELLO, state(0x8000)],
    ],
)
def test_reject(wire, responses):
    """Reject invalid framing, wrong nonce and absent initial state."""
    wire.recv.side_effect = responses
    with pytest.raises(ConnectionError):
        with Ethernet("switcher"):
            pytest.fail("unexpected session")
    wire.close.assert_called_once()


def test_wrap_and_gap(wire):
    """Request a missing packet once and deliver retransmissions in order across wrap."""
    wire.recv.side_effect = [
        HELLO[:10] + b"\x7f\xfe" + HELLO[12:],
        state(32767, b"a"),
        state(1, b"c"),
        state(2, b"d"),
        state(0, b"b", flags=0x2800),
        state(0, b"b", flags=0x2800),
    ]
    with Ethernet("switcher") as link:
        assert [link.receive() for _ in range(7)] == [b"a", b"", b"", b"b", b"c", b"d", b""]
        request = call(bytes.fromhex("40 0c 80 03 00 00 00 00 00 00 00 00"))
        assert wire.send.call_args_list.count(request) == 1
        assert (
            wire.send.call_args_list[-2:] == [call(bytes.fromhex("80 0c 80 03 00 02 00 00 00 00 00 00"))] * 2
        )


def test_retransmit_and_state(wire):
    """One command identity survives both retry paths while state updates stay queued."""
    wire.recv.side_effect = [
        HELLO,
        INITIAL,
        state(2, PROGRAM),
        bytes.fromhex("40 0c 80 03 00 00 00 01 00 00 00 00"),
        TimeoutError,
        CONFIRM,
        bytes.fromhex("80 0c 80 03 00 02 00 00 00 00 00 00"),
    ]
    with Ethernet("switcher") as link:
        with pytest.raises(ValueError, match="2035"):
            link.send(bytes(2036))
        link.send(CUT)
        link.send(CUT)
        assert link.receive() == INITIAL[12:]
        assert link.receive() == PROGRAM
    header = bytes.fromhex("08 18 80 03 00 00 00 00 00 00 00")
    assert wire.send.call_args_list.count(call(header + b"\x01" + CUT)) == 3
    assert wire.send.call_args == call(header + b"\x02" + CUT)


def test_wrong_session(wire):
    """Session changes during a command make its result ambiguous."""
    wire.recv.side_effect = [HELLO, INITIAL, CONFIRM[:2] + b"\x80\x04" + CONFIRM[4:]]
    with Ethernet("switcher") as link:
        with pytest.raises(ConnectionError, match="session changed"):
            link.send(CUT)
        wire.close.assert_called_once()
        with pytest.raises(ConnectionError, match="with block"):
            link.receive()


def test_deadline(wire, monkeypatch):
    """A lost command ACK terminates the session without an unbounded resend."""
    wire.recv.side_effect = [HELLO, INITIAL]
    with Ethernet("switcher", timeout=1) as link:
        monkeypatch.setattr(ethernet, "monotonic", Mock(side_effect=[0, 0, 0, 1, 1]))
        with pytest.raises(TimeoutError, match="unknown"):
            link.send(CUT)
        wire.close.assert_called_once()


def test_lifetime(wire):
    """Reject invalid deadlines and recursive use of an open socket."""
    with pytest.raises(ValueError):
        Ethernet("switcher", timeout=0)
    wire.recv.side_effect = [HELLO, INITIAL]
    with Ethernet("switcher") as link:
        with pytest.raises(RuntimeError, match="already open"):
            with link:
                pytest.fail("unexpected nested session")
