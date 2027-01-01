# Ethernet transport

`pyatemctl.ethernet.Ethernet` opens a synchronous IPv4 session on UDP port 9910.
Supply the switcher's address, including when Linux exposes a USB network link
with a reachable switcher address. The transport uses the host routing table.
Use a trusted control network. ATEM packets have no authentication or encryption.

```python
from pyatemctl.ethernet import Ethernet

with Ethernet("192.168.10.240", timeout=5) as link:
    first_fields = link.receive()
```

Entering the context performs the handshake and queues the first state packet.
A call to `receive()` returns the concatenated field blocks from one in-order
packet, or empty bytes for control traffic, a gap, a duplicate or a keepalive.
Read until the `InCm` field to finish initial synchronization. Continue receiving
while connected so that reliable packets are acknowledged. There is no
background network worker. Use a single caller per session.

`send(fields)` accepts up to 2035 bytes of complete ATEM fields in one packet.
It waits for a transport acknowledgement while retaining incoming state for
later reads. Verify the expected state change at the field layer. Acknowledgement
alone only establishes delivery. A retry in the same session preserves the
packet ID. If delivery remains uncertain, the transport closes the session.
Reconnect and inspect actual state before deciding whether to send again,
particularly for non-idempotent commands such as cuts.

Each handshake and command has a monotonic deadline. A receive timeout signals
an idle socket. An unexpected session ID or malformed datagram raises
`ConnectionError`. Leave the context and reconnect to refresh state after
protocol errors. The switcher assigns the live session ID after the handshake.
The receiver acknowledges the highest contiguous packet, requests missing
packets, buffers later packets and handles the 15-bit sequence wrap.

## References

- [OpenSwitcher UDP framing and handshake](https://docs.openswitcher.org/udptransport.html)
- [ATEM packet encoding and initial synchronization](https://atem.julusian.dev/protocol)
- [Sofie ATEM Connection transport](https://github.com/Sofie-Automation/sofie-atem-connection/blob/de1156fbf46bf8b6baf0c0f5fc62c0e42b187982/src/lib/atemSocketChild.ts) for packet ID wrap, retransmission and timing conventions

The transport tests use simulated switcher datagrams. Confirm handshake,
initial state and command readback with the intended model and firmware before
use in production.

## Provision an isolated control network

Use the [USB link](usb.md) to read the built-in Ethernet MAC. The USB network
adapter has its own MAC. Reserve an unused address on the target subnet first.
Set MAC to the value of macAddress from the physical port.

```sh
pyatemctl network status
pyatemctl network configure --mac "$MAC" --static 192.0.2.4/24
pyatemctl network configure --mac "$MAC" --static 192.0.2.4/24 --apply
pyatemctl network status --host 192.0.2.4
pyatemctl doctor --host switcher.example
pyatemctl status --host switcher.example
```

The static option clears the gateway and DNS servers. Use it only for local
subnet control. Internet streaming and remote services require routing.
Configuration uses USB even after Ethernet is active. It checks identity and
idle state before writing and verifies stored configuration. Confirm the live
link separately with network status over Ethernet. Check physicallyLinked,
currentSpeedBps and activeConfig.address. A link-local address can indicate
a missing DHCP server. To restore dynamic addressing on a DHCP network use
`pyatemctl network configure --mac "$MAC" --dhcp --apply` over USB.

Every CLI --host accepts an IPv4 address or DNS name. Resolution happens once
per invocation. The CLI uses the selected address for UDP control and HTTP
management without falling back to USB on connection failure.

## Capture program over SRT

Install FFmpeg with libsrt on the receiver. Run the command on that machine,
on a trusted private LAN where inbound UDP port 9000 is available.

```sh
pyatemctl capture --host switcher.example --seconds 30 take.mkv
```

The switcher sends the program feed to the IPv4 address routed to the switcher.
Use --port for the UDP port and --bitrate for the requested encoder rate in
bits per second. The default request is 9000000. Encoded size depends on content.
FFmpeg saves video only in Matroska without transcoding. This path provides
encoded presentation times. Use numbered stimuli to verify source frame identity.

Reserve the switcher for the capture. Use an idle service with no key or
authentication settings. The destination is temporary and local SRT is
unencrypted. Record the original service settings before starting. The
receiver stops streaming and restores the service on normal exit. If its
control session drops, it reconnects once and checks the service before
cleanup. After power loss, process termination or a network failure, check
stream state and destination in ATEM Software Control before streaming again.
