"""ATEM field framing, state replication and verified control of the first mix/effects bus."""

from __future__ import annotations

from contextlib import contextmanager
from ipaddress import IPv4Address

import struct
import time

from .ethernet import Ethernet

HEADER = struct.Struct(">H2x4s")
MODES = dict(
    zip(
        (8, 9, 10, 11, 12, 13, 26, 27),
        ("1080p23.98", "1080p24", "1080p25", "1080p29.97", "1080p50", "1080p59.94", "1080p30", "1080p60"),
    )
)
MINI_PRO_ISO = 15


def field(code: str, data: bytes) -> bytes:
    """Encode one command, including its eight-byte field header."""
    name = code.encode("ascii")
    if len(name) != 4:
        raise ValueError("Expected a four-character ATEM command")
    return HEADER.pack(len(data) + HEADER.size, name) + data


def fields(packet: bytes):
    """Iterate complete named fields, rejecting truncated or non-advancing lengths."""
    offset = 0
    while offset < len(packet):
        if offset + HEADER.size > len(packet):
            raise ValueError("Truncated ATEM header")
        size, code = HEADER.unpack_from(packet, offset)
        if size < HEADER.size or offset + size > len(packet):
            raise ValueError(f"Invalid {code!r} field length {size}")
        yield code, packet[offset + HEADER.size : offset + size]
        offset += size


def _text(data):
    return data.partition(b"\0")[0].decode("utf8", errors="replace")


def _media(state, key, raw):
    if key in (b"RTMS", b"RMTS"):
        (flags,) = struct.unpack_from(">H", raw)
        remaining = struct.unpack_from(">I", raw, 4)[0] if len(raw) >= 8 else 0xFFFFFFFF
        state["recording"] = {
            "active": bool(flags & 0x81),
            "stopping": bool(flags & 128),
            "flags": flags,
            "seconds_left": None if remaining == 0xFFFFFFFF else remaining,
        }
    elif key == b"StRS":
        (flags,) = struct.unpack_from(">H", raw)
        state["streaming"] = {"active": bool(flags & 0x26), "flags": flags}
    elif key == b"RTMD":
        disk, remaining, flags, name = struct.unpack_from(">IIH64s", raw)
        if flags & 32:
            state["disks"].pop(disk, None)
        else:
            state["disks"][disk] = {"name": _text(name), "flags": flags, "seconds_left": remaining}
    elif key == b"RMSu":
        state["filename"] = _text(struct.unpack_from("128s", raw)[0])
    elif key == b"ISOi":
        state["iso"] = bool(raw[0])
    elif key == b"MRPr":
        status, loop, index = struct.unpack_from(">BBH", raw)
        state["macro"] = {
            "running": bool(status & 1),
            "waiting": bool(status & 2),
            "loop": bool(loop),
            "index": index,
        }
    elif key in (b"Time", b"RTMR"):
        clock = struct.unpack_from(">4B", raw)
        state["timecode" if key == b"Time" else "duration"] = ":".join(f"{v:02d}" for v in clock)


def _apply(state, key, raw):
    if key == b"_pin":
        product, model = struct.unpack_from(">40sB", raw)
        state.update(product=_text(product), model=model)
    elif key == b"_ver":
        major, minor = struct.unpack_from(">HH", raw)
        state["protocol"] = f"{major}.{minor}"
    elif key == b"VidM":
        state["video_mode"] = MODES.get(raw[0], raw[0])
    elif key == b"InPr":
        source, name, short, availability, me = struct.unpack_from(">H20s4s8xBB", raw)
        state["inputs"][source] = {
            "name": _text(name),
            "short": _text(short),
            "aux": bool(availability & 1),
            "me": bool(me & 1),
        }
    elif key in (b"PrgI", b"PrvI", b"AuxS"):
        index, source = struct.unpack_from(">BxH", raw)
        if not index:
            state[{b"PrgI": "program", b"PrvI": "preview", b"AuxS": "aux"}[key]] = source
    elif key == b"KeOn" and raw[:2] == bytes(2):
        state["upstream_key"] = bool(raw[2])
    elif key == b"DskS" and not raw[0]:
        state["downstream_key"] = bool(raw[1])
    elif key == b"FtbS" and not raw[0]:
        state.update(black=bool(raw[1]), fading=bool(raw[2]))
    elif key == b"TrPs" and not raw[0]:
        state["transitioning"] = bool(raw[1])
    else:
        _media(state, key, raw)


class Switcher:
    """One connected switcher. Use with an open Ethernet transport."""

    def __init__(self, transport, timeout=10):
        self.transport = transport
        self.timeout = timeout
        self.state = {"inputs": {}, "disks": {}}
        self.ready = False
        self._service = None

    def receive(self):
        """Apply one ordered update. Ignore unknown fields and never log stream keys."""
        for key, raw in fields(self.transport.receive()):
            try:
                if key == b"SRSU":
                    name, url, key, low, high = struct.unpack(">64s512s512sII", raw)
                    self._service = (
                        name.partition(b"\0")[0],
                        url.partition(b"\0")[0],
                        key.partition(b"\0")[0],
                        low,
                        high,
                    )
                _apply(self.state, key, raw)
            except (IndexError, struct.error) as exc:
                raise ValueError(f"Malformed field {key!r}") from exc
            if key == b"InCm":
                self.ready = True
        return self.state

    def _until(self, predicate):
        deadline = time.monotonic() + self.timeout
        while not predicate(self.state):
            if time.monotonic() >= deadline:
                raise TimeoutError("ATEM state change not confirmed")
            self.receive()
        return self.state

    def sync(self):
        """Wait for the initial state transfer and identify the switcher."""
        self._until(lambda _: self.ready)
        if "model" not in self.state:
            raise RuntimeError("Missing ATEM product identification")
        return self.state

    def _set(self, code, data, predicate):
        if not self.ready or self.state.get("model") != MINI_PRO_ISO:
            raise RuntimeError("Control requires a synchronized ATEM Mini Pro ISO")
        if not predicate(self.state):
            self.transport.send(field(code, data))
            self._until(predicate)
        return self.state

    def route(self, bus: str, source: int):
        """Select a source advertised for program, preview or the HDMI auxiliary output."""
        codes = {"program": "CPgI", "preview": "CPvI", "aux": "CAuS"}
        info = self.state["inputs"].get(source, {})
        if bus not in codes or bus not in self.state or not info.get("aux" if bus == "aux" else "me"):
            raise ValueError(f"Source {source} unavailable on {bus}")
        return self._set(codes[bus], struct.pack(">BxH", bus == "aux", source), lambda s: s[bus] == source)

    def transition(self, *, auto=False):
        """Switch from program to preview and wait for the transition to finish."""
        target = self.state.get("preview")
        if target is None or target == self.state.get("program") or self.state.get("transitioning"):
            raise RuntimeError("Need distinct program and preview sources and an idle transition")
        return self._set(
            "DAut" if auto else "DCut",
            bytes(4),
            lambda s: s.get("program") == target and not s.get("transitioning"),
        )

    def upstream_key(self, enabled: bool):
        """Toggle the upstream keyer used for picture-in-picture and verify on-air state."""
        if "upstream_key" not in self.state or self.state.get("transitioning"):
            raise RuntimeError("Upstream keyer unavailable or transition active")
        return self._set("CKOn", struct.pack(">2x?x", enabled), lambda s: s["upstream_key"] == enabled)

    def black(self, enabled: bool):
        """Fade to or from black without toggling a fade already in progress."""
        if "black" not in self.state or self.state["fading"]:
            raise RuntimeError("Fade state unavailable or changing")
        return self._set("FtbA", bytes(4), lambda s: s["black"] == enabled and not s["fading"])

    def recording(self, enabled: bool, *, filename=None, iso=None):
        """Configure idle recording and wait for start or final stop."""
        status = self.state.get("recording")
        if not status or status["stopping"]:
            raise RuntimeError("Recording is unavailable or stopping")
        if (filename is not None or iso is not None) and (not enabled or status["active"]):
            raise RuntimeError("Set recording options only when starting from idle")
        if enabled and not status["active"] and status["flags"] != 2:
            raise RuntimeError(f"Recording media unavailable, flags {status['flags']:#x}")
        if iso is not None and "iso" not in self.state:
            raise RuntimeError("ISO control unavailable")
        if filename is not None:
            name = filename.encode("utf8")
            if not 1 <= len(name) <= 127 or any(c in name for c in (0, 47, 92)):
                raise ValueError("Use a filename of 1–127 UTF-8 bytes without NUL or path separators")
            self._set("CRMS", struct.pack(">B128s15x", 1, name), lambda s: s.get("filename") == filename)
        if iso is not None:
            self._set("ISOi", struct.pack(">?3x", iso), lambda s: s["iso"] == iso)
        return self._set(
            "RcTM",
            struct.pack(">?3x", enabled),
            lambda s: s["recording"]["active"] == enabled and not s["recording"]["stopping"],
        )

    def streaming(self, enabled: bool):
        """Start or stop the configured stream, confirming its terminal state."""
        if "streaming" not in self.state or self.state["streaming"]["flags"] not in (1, 4):
            raise RuntimeError("Stream state unknown, changing or in error")
        return self._set(
            "StrR", struct.pack(">?3x", enabled), lambda s: s["streaming"]["flags"] == (4 if enabled else 1)
        )

    def macro(self, index: int | None):
        """Run a zero-based macro or stop the current one."""
        if "macro" not in self.state or (index is not None and not 0 <= index < 100):
            raise ValueError("Invalid macro or missing macro state")
        if index is None:
            return self._set("MAct", struct.pack(">HBx", 65535, 1), lambda s: not s["macro"]["running"])
        return self._set(
            "MAct",
            struct.pack(">H2x", index),
            lambda s: s["macro"]["running"] and s["macro"]["index"] == index,
        )

    def timecode(self):
        """Request a fresh timecode and confirm a response."""
        self.state.pop("timecode", None)
        self.transport.send(field("TiRq", b""))
        return self._until(lambda s: "timecode" in s)["timecode"]

    def video_mode(self, mode):
        """Change video standard only while recording and streaming are idle."""
        if (
            self.state.get("recording", {}).get("flags") not in (0, 2)
            or self.state.get("streaming", {}).get("flags") != 1
        ):
            raise RuntimeError("Require idle recording and streaming before changing video standard")
        modes = {value: key for key, value in MODES.items()}
        if mode not in modes:
            raise ValueError("Unknown video mode")
        return self._set("CVdM", struct.pack(">B3x", modes[mode]), lambda s: s.get("video_mode") == mode)

    def _destination(self, service):
        name, url, key, low, high = service
        payload = struct.pack(">B64s512s512s3xII", 15, name, url, key, low, high)

        self._set("CRSS", payload, lambda _: self._service == service)

    def _restore_service(self, temporary, previous):
        if self._service == previous and self.state["streaming"]["flags"] == 1:
            return
        if self._service != temporary or self.state["model"] != MINI_PRO_ISO:
            raise RuntimeError("Streaming service changed externally. Inspect the switcher.")
        if self.state["streaming"]["flags"] != 1:
            self.transport.send(field("StrR", bytes(4)))
            self._until(lambda s: s["streaming"]["flags"] == 1)
        self._destination(previous)

    @contextmanager
    def local_stream(self, address, port, *, bitrate=9000000):
        """Publish program to a private SRT listener, then restore the idle service."""
        ip = IPv4Address(address)
        if not ip.is_private or ip.is_loopback or ip.is_reserved or ip.is_unspecified or ip.is_multicast:
            raise ValueError("Expected a local unicast SRT receiver address")
        if not 1 <= port <= 65535 or not 0 < bitrate <= 0xFFFFFFFF:
            raise ValueError("Invalid port or bitrate")
        if not self._service or self.state.get("streaming", {}).get("flags") != 1:
            raise RuntimeError("Require an idle streaming service")
        previous = self._service
        if previous[2]:
            raise RuntimeError("Clear the configured streaming key before local capture")
        url = f"srt://{ip}:{port}".encode("ascii")
        temporary = (b"Local SRT", url, b"", bitrate, bitrate)
        try:
            self._destination(temporary)
            self.streaming(True)
            yield
        finally:
            try:
                self._restore_service(temporary, previous)
            except OSError:
                with Ethernet(self.transport.host) as link:
                    fresh = type(self)(link)
                    fresh.sync()
                    Switcher._restore_service(fresh, temporary, previous)
