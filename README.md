# DX5 II — BLE control from Linux / Home Assistant

Control a **TOPPING DX5 II** DAC over Bluetooth LE from a headless Linux box, with the audio PC
switched off. Volume, mute, power **and input switching**, exposed as Home Assistant entities.

Everything here was reverse-engineered from a retail unit. No firmware was dumped and no vendor
software was decompiled — see [`docs/provenance.md`](docs/provenance.md).

---

## The two things that make this hard

If you have tried to talk to this DAC over BLE from Linux and got nowhere, it is almost certainly
one of these:

### 1. BlueZ wedges the DAC before you send anything

BlueZ's shared GATT client writes `0x05` to the **Client Supported Features** characteristic
(UUID `0x2B29`, handle `0x0006`) immediately after service discovery. **This DAC never acknowledges
that write, and its ATT server then ignores everything that follows.**

Every BlueZ-based path — `bleak`, `bluetoothd`, `btgatt-client`, `bluetoothctl` — shares that code,
so all of them fail silently. Windows and Android never send it, which is why the same frames work
from a phone and die on Linux.

The symptom is maddening: connections succeed, GATT discovery succeeds, writes report no error, and
nothing happens. It is not the MTU, not pairing, not your payload.

**Fix:** patch `bluez` to skip that write and rebuild. See [§ Install](#install).

### 2. Input changes require an ECDSA challenge-response

Volume, mute, power and status work on a bare connection. **`cmd 262` (input) does not** — the DAC
ignores it unless the session first completes a signed handshake:

```
app -> cmd 1  {app_version:"100", app_random:<nonce>}
dev ->        {dev_random:<challenge>, vendor_id, product_id, signature}
app -> cmd 2  {vendor_id:"62715", signature: ECDSA-P256(r||s) over "62715"+dev_random}
dev ->        {}  errcode 0        (otherwise -2, "The app is not supported.")
```

`dev_random` is different every session, so **replaying a captured signature can never work**.
The app's private key is a static constant inside the APK; it is reproduced in
[`docs/auth.md`](docs/auth.md) so this client can sign its own challenges.

---

## Install

### 1. Patch BlueZ

```bash
curl -LO https://www.kernel.org/pub/linux/bluetooth/bluez-5.79.tar.xz
tar xf bluez-5.79.tar.xz && cd bluez-5.79
./configure --prefix=/usr --sysconfdir=/etc --localstatedir=/var \
            --enable-experimental --enable-library --enable-mesh --enable-testing --enable-tools
```

In `src/shared/gatt-client.c`, inside `init_complete()`, wrap the call:

```c
#ifndef ACX_SKIP_CLIENT_FEATURES
	write_client_features(client);
#endif
```

```bash
make -j4
sudo systemctl stop bluetooth                 # REQUIRED: otherwise "Text file busy"
sudo cp src/bluetoothd /usr/libexec/bluetooth/bluetoothd
sudo systemctl start bluetooth
bluetoothd --version                          # expect 5.79
```

**Keep the build tree** and `sudo apt-mark hold bluez`. A BlueZ upgrade silently restores the bug.

### 2. Run the controller

```bash
pip install bleak cryptography

python3 src/dx5_ble.py status
python3 src/dx5_ble.py volume -35
python3 src/dx5_ble.py mute on
python3 src/dx5_ble.py power on
python3 src/dx5_ble.py input optical       # performs the handshake, then switches
```

### 3. Home Assistant (optional)

Copy `src/dx5_ble.py` to `<config>/dx5/dx5_ble.py`, then `src/dx5_ha_package.yaml` to
`<config>/packages/dx5.yaml` and `src/dx5_ha_input.yaml` to `<config>/packages/dx5_input.yaml`.
Ensure `configuration.yaml` contains:

```yaml
homeassistant:
  packages: !include_dir_named packages
```

The container needs `cryptography`:

```bash
docker exec homeassistant pip install cryptography
```

You get `input_number.dx5_volume`, `input_boolean.dx5_mute`, `input_boolean.dx5_power`,
`input_select.dx5_input`, `sensor.dx5_state` and four automations.

**Restart HA twice if the entities do not appear.** The first restart after adding a package can
silently miss it — this cost real debugging time and is not obvious.

---

## Three traps that will waste your evening

**The DAC accepts exactly one BLE central.** After using the vendor phone app it holds that link.
Your Linux box then gets `BleakDeviceNotFoundError` and sees no advertising — which looks exactly
like a hardware failure. Force-stop the app (`am force-stop com.topping.home`) or switch the phone's
Bluetooth off.

**The DAC auto-standbys about a minute after signal loss.** While asleep it accepts nothing and
drops connections. Set `power-trigger off` over USB HID, or every test result is a lie.

**Firmware below 2.58 answers no USB HID read commands.** It pushes state unprompted but replies to
nothing. Check your firmware before concluding anything.

---

## There is a better option if your USB port is free

The USB control protocol is plain **MODBUS over HID** and needs **no authentication at all** — it
also exposes output mode, PCM filter, gain and PEQ, which BLE does not. It is documented by
[tcreswick/topping-dx5ii-linux](https://github.com/tcreswick/topping-dx5ii-linux), who also ships a
kernel driver that gives you native ALSA controls.

Use USB if you can. The only reason this project exists is that the DAC's single USB-B port was
occupied by the audio PC, and the whole point was to control it **with that PC off**.

**Note for USB HID users:** that project's open question — how to poll the current state, since the
driver can start out of sync — is answered in [docs/protocol.md](docs/protocol.md). Byte 2 of the
frame is a verb (`0x10` read, `0x20` write), not part of a fixed header, and `0x710C` returns the
entire settings block on demand.

---

## Contents

```
docs/protocol.md          the BLE protocol: framing, CRC, deflate-JSON, command table
docs/auth.md              the ECDSA handshake and the app's private key
docs/troubleshooting.md   every failure mode found, and what it actually meant
docs/provenance.md        what was measured, and what is conjecture
src/dx5_ble.py            the controller
src/dx5_ha_package.yaml   volume / mute / power for Home Assistant
src/dx5_ha_input.yaml     input selector for Home Assistant
```

## Status

Working and verified on one retail unit (firmware 2.58): volume, mute, power, input, full status
read. Latency ~2 s from a Home Assistant click — that is the debounce plus a fresh connect and
handshake, not something to optimise away.

Not implemented: PEQ band editing, crossfeed, balance. Their BLE command IDs were not identified.

## Licence

MIT for this documentation and client. The protocol itself is Topping's. The embedded app key is
published in the vendor APK and is reproduced here only so independent clients can authenticate.
