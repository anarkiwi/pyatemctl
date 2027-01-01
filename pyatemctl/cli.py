"""Inspect and control an ATEM Mini Pro ISO."""

import argparse
import json
import socket
import subprocess
import sys
import time
from pathlib import Path

from . import firmware, usb, network, receiver
from .ethernet import Ethernet
from .switcher import MODES, Switcher


def _watch(switcher, count):
    if count < 1:
        raise ValueError("Expected a positive event count")
    for _ in range(count):
        state = switcher.receive()
        print(json.dumps({"monotonic_ns": time.monotonic_ns(), "state": state}), flush=True)


def _live(args):
    host = args.host or usb.peer(args.usb)
    with Ethernet(host) as transport:
        switcher = Switcher(transport)
        state = switcher.sync()
        if args.command == "status":
            return state
        if args.command == "doctor":
            return {
                "address": host,
                "protocol": state["protocol"],
                "timecode": switcher.timecode(),
                "video_mode": state["video_mode"],
                "firmware": firmware.inventory(host),
            }
        if args.command == "watch":
            return _watch(switcher, args.count)
        return _control(switcher, args)


def _control(switcher, args):
    handlers = {
        "macro": lambda: switcher.macro(None if args.index == "stop" else int(args.index)),
        "video-mode": lambda: switcher.video_mode(args.mode),
        "black": lambda: switcher.black(args.action == "on"),
        "upstream-key": lambda: switcher.upstream_key(args.action == "on"),
        "stream": lambda: switcher.streaming(args.action == "start"),
    }
    if args.command in ("program", "preview", "aux"):
        return switcher.route(args.command, args.source)
    if args.command in ("cut", "auto"):
        return switcher.transition(auto=args.command == "auto")
    if args.command == "record":
        return switcher.recording(args.action == "start", filename=args.filename, iso=args.iso)
    return handlers[args.command]()


def add_commands(parser):
    """Attach the CLI to an existing parser. Call dispatch on its parsed namespace."""
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("devices", help="enumerate attached USB switchers").set_defaults(
        run=lambda _: usb.devices()
    )
    firmware.add_commands(sub)
    network.add_commands(sub)
    capture = sub.add_parser("capture", help="record program via local SRT")
    capture.add_argument("--host", required=True)
    capture.add_argument("--seconds", required=True, type=int)
    capture.add_argument("--port", default=9000, type=int)
    capture.add_argument("--bitrate", default=9000000, type=int)
    capture.add_argument("path", type=Path)
    capture.set_defaults(
        run=lambda a: receiver.capture(a.host, a.path, a.seconds, port=a.port, bitrate=a.bitrate)
    )
    for name in (
        "status",
        "doctor",
        "watch",
        "program",
        "preview",
        "aux",
        "cut",
        "auto",
        "record",
        "macro",
        "black",
        "upstream-key",
        "stream",
        "video-mode",
    ):
        cmd = sub.add_parser(name)
        cmd.set_defaults(run=_live)
        target = cmd.add_mutually_exclusive_group()
        target.add_argument("--host", help="switcher hostname or IPv4 address")
        target.add_argument("--usb", help="USB port from devices (default: unique switcher)")
        if name in ("program", "preview", "aux"):
            cmd.add_argument("source", type=int)
        if name == "watch":
            cmd.add_argument("--count", type=int, default=1)
        if name in ("record", "stream"):
            cmd.add_argument("action", choices=("start", "stop"))
        if name == "record":
            cmd.add_argument("--filename")
            cmd.add_argument("--iso", action=argparse.BooleanOptionalAction)
        if name == "macro":
            cmd.add_argument("index", help="zero-based index or stop")
        if name in ("black", "upstream-key"):
            cmd.add_argument("action", choices=("on", "off"))
        if name == "video-mode":
            cmd.add_argument("mode", choices=MODES.values())


def dispatch(args):
    """Run one parsed command, printing JSON to stdout and failures to stderr."""
    try:
        if getattr(args, "host", None):
            args.host = socket.gethostbyname(args.host)
        result = args.run(args)
        if result is not None:
            print(json.dumps(result, sort_keys=True))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, KeyError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


def main(argv=None):
    """Parse and run the standalone CLI."""
    parser = argparse.ArgumentParser(description=__doc__)
    add_commands(parser)
    return dispatch(parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
