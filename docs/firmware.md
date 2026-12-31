# Mini Pro ISO firmware

The HTTP updater is experimental. Only the HTTP v1 update protocol is implemented. Tests use synthetic
images and simulated devices. Inventory was tested over USB. Firmware writes have not been hardware validated.

Use a trusted, isolated wired network. This protocol uses plain HTTP, and a name plus hardware revision
cannot authenticate a device. Confirm the switcher's IP address and unique device name independently.
Back up its configuration, stop recording and streaming, and reserve the switcher for maintenance. Other
controllers must remain idle. Ensure power and network connectivity through the reboot.

## Preflight

Obtain the ATEM Switchers package from [Blackmagic Design](https://www.blackmagicdesign.com/support/family/atem-live-production-switchers).
Use the extracted `data-be56.bin` for the Mini Pro ISO. An installer version need not match the firmware
version of an individual model. See the [model version table](https://openswitcher.org/firmware/).

```sh
pyatemctl firmware status --host 192.0.2.1
pyatemctl firmware inspect data-be56.bin
```

Check the status response against the intended device. Use a trusted SHA-256 of the **entire extracted
file**, established independently before transfer. The inspection digest identifies the file and does
not establish its provenance. The header's internal hash algorithm is unverified. The updater checks
the supplied digest, header magic, layout, lengths and both vendor and product IDs. The header does not
provide a verified mapping to a release or hardware revision. Confirm image suitability and intended
version separately. Use Blackmagic ATEM Setup if any of these checks are unavailable.

Substitute the reported name, hardware revision and installed software version below. The default run
queries the switcher and checks for explicit idle recording and streaming states without issuing any
firmware writes.

```sh
pyatemctl firmware upgrade data-be56.bin --host 192.0.2.1 --name studio \
  --hardware 0100 --installed 9.5.1 --sha256 "$TRUSTED_SHA256"
```

## Apply and verify

Append `--apply` to the preflight command only when ready to update. It repeats the checks and requests
a single upload and finalization. If a write fails or times out, the device state is uncertain. Do not
retry automatically or disconnect power. Check the device with ATEM Setup.

After the switcher has rebooted, compare its reported identity and expected firmware version. A successful
finalization alone does not verify installation.

```sh
pyatemctl firmware verify --host 192.0.2.1 --name studio --hardware 0100 --expected 9.6
```

The HTTP endpoint sequence and image offsets follow the
[PyATEM firmware protocol notes](https://git.sr.ht/~martijnbraam/pyatem/tree/master/item/pyatem/firmware).
