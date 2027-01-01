# pyatemctl

Linux CLI and Python library for the Blackmagic ATEM Mini Pro ISO. Requires Python 3.12+ and iproute2 for USB discovery. Ethernet capture requires FFmpeg with SRT support.

```sh
pip install pyatemctl
pyatemctl devices
pyatemctl doctor
pyatemctl status
pyatemctl watch --count 10
pyatemctl capture --host switcher.example --seconds 30 take.mkv
```

Follow the [USB setup guide](https://github.com/anarkiwi/pyatemctl/blob/main/docs/usb.md) to configure the switcher's USB network link. Select a device with `--usb PORT` or supply `--host HOST`. Output is JSON, with one line per watch packet.

The following commands change live output or recording state. Check sources and media in `status` first.

```sh
pyatemctl upstream-key off
pyatemctl preview 2
pyatemctl cut
pyatemctl aux 10010
pyatemctl record start --filename take01 --iso
pyatemctl record stop
```

Use `pyatemctl --help` for transitions, streaming, macros and video modes. See [Ethernet setup and transport](https://github.com/anarkiwi/pyatemctl/blob/main/docs/ethernet.md) and [experimental firmware maintenance](https://github.com/anarkiwi/pyatemctl/blob/main/docs/firmware.md).

```python
from pyatemctl import usb
from pyatemctl.ethernet import Ethernet
from pyatemctl.switcher import Switcher

with Ethernet(usb.peer()) as link:
    unit = Switcher(link)
    print(unit.sync()["inputs"])
    print(unit.timecode())
```
