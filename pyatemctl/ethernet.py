"""Synchronous ATEM UDP transport. One caller owns a session and its sequence space."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math
import secrets
import socket
import struct
from time import monotonic

PORT = 9910
HEADER = struct.Struct("!6H")
MAX_SIZE = 0x07FF
MODULUS = 1 << 15
RELIABLE = 0x0800
SYN = 0x1000
REQUEST = 0x4000
ACK = 0x8000
RETRY_SECONDS = 0.060


@dataclass(frozen=True)
class _Packet:
    flags: int
    session: int
    payload: bytes = b""
    ack: int = 0
    request: int = 0
    remote: int = 0
    sequence: int = 0

    def encode(self) -> bytes:
        """Pack the ATEM flags and eleven-bit datagram length."""
        length = HEADER.size + len(self.payload)
        if length > MAX_SIZE:
            raise ValueError(f"ATEM payload exceeds {MAX_SIZE - HEADER.size} bytes")
        return (
            HEADER.pack(self.flags | length, self.session, self.ack, self.request, self.remote, self.sequence)
            + self.payload
        )

    @classmethod
    def decode(cls, data: bytes) -> _Packet:
        """Validate a complete datagram and separate the wire header."""
        if len(data) < HEADER.size:
            raise ConnectionError("Truncated ATEM header")
        word, session, ack, request, remote, sequence = HEADER.unpack_from(data)
        if word & MAX_SIZE != len(data) or sequence >= MODULUS:
            raise ConnectionError("Invalid ATEM packet size or sequence")
        return cls(word & ~MAX_SIZE, session, data[HEADER.size :], ack, request, remote, sequence)


class Ethernet:
    """Reliable, ordered ATEM field exchange over IPv4, including USB network links."""

    def __init__(self, host: str, timeout: float = 5):
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Expected a positive finite timeout")
        self.host = host
        self.timeout = timeout
        self._socket: socket.socket | None = None
        self._session = 0
        self._sent = 0
        self._received = 0
        self._initial = True
        self._ahead: dict[int, bytes] = {}
        self._ready: deque[bytes] = deque()

    @property
    def _link(self) -> socket.socket:
        if self._socket is None:
            raise ConnectionError("Use Ethernet within a with block")
        return self._socket

    def __enter__(self) -> Ethernet:
        if self._socket is not None:
            raise RuntimeError("Session already open")
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self._link.settimeout(self.timeout)
            self._link.connect((self.host, PORT))
            self._sent = 0
            self._initial = True
            self._handshake(monotonic() + self.timeout)
            return self
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        """Close the socket without replaying any unconfirmed commands."""
        if self._socket is not None:
            self._socket.close()
            self._socket = None
            self._ahead.clear()
            self._ready.clear()

    def __exit__(self, *_):
        self.close()

    def _read(self, deadline: float) -> _Packet:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("ATEM receive deadline expired")
        self._link.settimeout(remaining)
        return _Packet.decode(self._link.recv(MAX_SIZE + 1))

    def _handshake(self, deadline: float) -> None:
        nonce = secrets.randbelow(MODULUS)
        hello = _Packet(SYN, nonce, b"\x01" + bytes(7), remote=0x3A)
        self._link.send(hello.encode())
        reply = self._read(deadline)
        if not reply.flags & SYN or reply.session != nonce or reply.payload[:1] != b"\x02":
            raise ConnectionError("ATEM rejected session handshake")
        self._received = reply.sequence
        response = _Packet(ACK, nonce, ack=self._received).encode()
        self._link.send(response)
        packet = self._read(deadline)
        while packet == reply:
            self._link.send(response)
            packet = self._read(deadline)
        if packet.flags & SYN or not packet.flags & RELIABLE:
            raise ConnectionError("Expected ATEM initial state")
        self._session = packet.session
        self._accept(packet)

    def _accept(self, packet: _Packet) -> None:
        """Advance the cumulative ACK only through consecutively received packets."""
        distance = (packet.sequence - self._received) % MODULUS
        remote = 0
        if 0 < distance < MODULUS // 2:
            gap = not self._ahead or distance == 1
            self._ahead.setdefault(packet.sequence, packet.payload)
            while (next_id := (self._received + 1) % MODULUS) in self._ahead:
                self._received = next_id
                data = self._ahead.pop(next_id)
                if self._initial and not data:
                    self._initial = False
                    remote = 0x61
                self._ready.append(data)
            if self._ahead and gap:
                self._link.send(_Packet(REQUEST, self._session, request=next_id).encode())
        self._link.send(_Packet(ACK, self._session, ack=self._received, remote=remote).encode())

    def _process(self, deadline: float) -> _Packet:
        packet = self._read(deadline)
        if packet.session != self._session or packet.flags & SYN:
            raise ConnectionError("ATEM session changed, reconnect and refresh state")
        if packet.flags & RELIABLE:
            self._accept(packet)
        return packet

    def receive(self) -> bytes:
        """Read ordered fields, returning empty bytes for control traffic and keepalives."""
        if not self._ready:
            self._process(monotonic() + self.timeout)
        return self._ready.popleft() if self._ready else b""

    def send(self, data: bytes) -> None:
        """Wait for a transport ACK, retaining interleaved state updates for receive()."""
        seq = (self._sent + 1) % MODULUS
        payload = _Packet(RELIABLE, self._session, data, sequence=seq).encode()
        try:
            self._confirm(seq, payload, monotonic() + self.timeout)
        except BaseException:
            self.close()
            raise
        self._sent = seq

    def _confirm(self, seq: int, payload: bytes, deadline: float) -> None:
        while monotonic() < deadline:
            self._link.send(payload)
            retry = min(deadline, monotonic() + RETRY_SECONDS)
            while True:
                try:
                    packet = self._process(retry)
                except TimeoutError:
                    break
                if packet.flags & ACK and packet.ack == seq:
                    return
                if packet.flags & REQUEST and packet.request % MODULUS == seq:
                    break
        raise TimeoutError(f"No ACK for ATEM packet {seq}, command outcome unknown")
