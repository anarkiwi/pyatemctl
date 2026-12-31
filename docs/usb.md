# USB control on Linux

Connect a data cable to the switcher. Run `pyatemctl devices` on the host.
Linux exposes a CDC NCM network interface alongside UVC video. The control
protocol runs over that USB link with no Ethernet cable. The host needs
the cdc_ncm driver and iproute2. Use `v4l2-ctl --list-formats-ext -d /dev/video0`
with the listed capture node to inspect webcam formats.

If the interface already has an address, try `pyatemctl doctor`. For an
unmanaged interface, run the following from the source checkout, replacing
the example interface with the one reported by devices. Review the helper
before granting network administration access.

```sh
nic=usb0
docker run --rm --network host --cap-add NET_ADMIN -i alpine sh -s -- "$nic" < tools/usb-up
pyatemctl doctor
pyatemctl status
```

The helper checks the USB vendor and product, raises the interface, requests
a DHCP lease once and installs the server as the point-to-point peer. It
does not install DNS or default routes. Reconfigure after reconnect or lease
expiry. For persistent use configure your network manager for DHCP without
DNS or a default route. Check the peer route before specifying an explicit
host. Automatic selection requires a direct peer or a /30 on one matching
device. Use `--usb PORT` to disambiguate.

Doctor queries state, timecode and firmware inventory. Its address can be used
as the firmware command's explicit host. USB inventory and these queries were
tested on firmware 10.3. Live switching, recording and firmware writes require
separate hardware validation. After a timeout inspect state before retrying.
A command with several steps can leave earlier changes in place.

A USB connection to the PC occupies the Mini Pro ISO's single USB-C port.
Onboard recording requires compatible external storage. Plan for another
control path when using that port for a disk. Webcam capture on the PC is
a separate operation from onboard ISO recording.
