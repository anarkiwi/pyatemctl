"""Receive the ATEM program via SRT on the local control interface."""

from contextlib import contextmanager
import socket
import subprocess
import time
from tqdm import tqdm
from .ethernet import Ethernet, PORT
from .switcher import Switcher


def local_address(host):
    """Select the host-side address routed to this switcher."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect((host, PORT))
        return probe.getsockname()[0]


@contextmanager
def listener(address, port, path, seconds):
    """Bound the listener lifetime and refuse to overwrite an existing take."""
    if path.exists():
        raise FileExistsError(path)
    url = f"srt://{address}:{port}?mode=listener&listen_timeout=15000000&timeout=5000000"
    command = [
        "ffmpeg",
        "-nostdin",
        "-n",
        "-hide_banner",
        "-loglevel",
        "warning",
        "-i",
        url,
        "-map",
        "0:v:0",
        "-c:v",
        "copy",
        "-t",
        str(seconds),
        "-f",
        "matroska",
        str(path),
    ]
    with subprocess.Popen(command) as process:
        try:
            yield process
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()


def capture(host, path, seconds, *, port=9000, bitrate=9000000):
    """Control and service an SRT capture while processing switcher updates."""
    if seconds <= 0:
        raise ValueError("Duration must be positive")
    address = local_address(host)
    with Ethernet(host) as link:
        unit = Switcher(link)
        unit.sync()
        with (
            listener(address, port, path, seconds) as process,
            unit.local_stream(address, port, bitrate=bitrate),
        ):
            start = time.monotonic()
            with tqdm(total=seconds, unit="s", desc="Receiving") as progress:
                while process.poll() is None:
                    unit.receive()
                    elapsed = int(time.monotonic() - start)
                    progress.update(min(elapsed, seconds) - progress.n)
                    if elapsed > seconds + 15:
                        raise TimeoutError("SRT capture exceeded deadline")
            if process.returncode:
                raise RuntimeError(f"Receiver exited {process.returncode}")
    return {"path": str(path), "bytes": path.stat().st_size}
