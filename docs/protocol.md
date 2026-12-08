# The BLE protocol

Measured from a retail DX5 II (firmware 2.58) by capturing the vendor Android app's HCI traffic and
replaying frames. Nothing here is inferred from string tables alone.

## GATT

```
service  000090fb-0000-1000-8000-00805f9b34fb
    char  00008efa-…   value handle 0x000e   props 0x0c   write | write-no-response
    char  00009cf1-...  value handle 0x0010   props 0x10   notify          CCCD 0x0011

service  00001100-d102-11e1-9b23-00025b00a5a5    (Qualcomm GAIA — unused by the vendor app)
    char  00001101-…   0x0027   write
    char  00001102-…   0x0029   read | notify
    char  00001103-…   0x002c   read | write-no-response | notify

service  00001801 / 00001800 / 0000180a    standard GAP / GATT / Device Information
```

The vendor app writes **only** to `0x8efa`. Do not bother with the GAIA service; writing to it
changes nothing.

## Framing

```
5e c7 | seq(2, BE) | 00 | len(1) | body(len) 
body = raw_deflate(JSON, level 9, wbits=-15) + crc32(body_payload) as 4 bytes BIG-ENDIAN
```

`seq` is `0xFFFE` for a single frame. The vendor app also emits `0xFFFF` and numbered fragments
`0x000N` for long messages, where **every fragment carries the same `len`** (the whole message
length) — that is what a small MTU looks like on the wire. You do not need fragmentation if your
MTU is large enough.

**Verify the CRC before trusting a frame.** `crc32` big-endian matched 6/6 frames captured.

## The payload is deflate-compressed JSON

This is the single most useful discovery, because it turns the protocol from a mystery into
something you can generate:

```json
{"cmd": 258, "type": 0, "session_id": 1, "errcode": 0, "errmsg": "", "data": {"volume": 70}}
```

Replies set `"type": 1` and echo `cmd`. The DAC does not validate `session_id`.

If you are looking at a captured payload and wondering why the entropy is only 5.5–6.1 bits/byte
and why long stretches repeat, that is raw deflate — **not** encryption. Decompress it.

## Commands

| cmd | meaning | data | notes |
|---|---|---|---|
| 1 | hello | `{app_version, app_random}` | returns `dev_random`, `vendor_id` 20975, `product_id`, a 64-byte `signature` |
| 2 | auth | `{vendor_id:"62715", signature}` | see [auth.md](auth.md). Required **only** for input |
| 256 | power | `{is_on: 0\|1}` | |
| 258 | volume | `{volume: N}` | **N = −dB × 2**. −35 dB → 70. Range 0..198 |
| 260 | mute | `{is_mute: 0\|1}` | |
| 262 | input | `{input_type: N}` | 0 USB, 1 optical, 2 coax, 3 BT. **Needs the handshake** |
| 278 | status | `{}` | returns ~50 fields, see below |
| 334 | PEQ state | `{}` | |
| 298, 300, 336, 344, 372, 394 | unsolicited state pushes | | sampling, display mode, VU, etc. |

Unidentified: PEQ preset selection, PEQ band editing, crossfeed, balance.

## Status fields (cmd 278)

```
is_on, device_name, volume, is_mute, input_type, output_type, headphone_gain, display_mode,
theme, power_trigger, balance, filter, mode, audio_bt_enable, aptx_enable, remote_enable,
multifunction_key, usb_mode, brightness_type, language, sampling, input_option, spdif_select,
input_options, output_options, step, polarity, volume_memory_mode, peq_memory_mode,
crossfeed_memory_mode, dc_detection_sensitivity, vu_meter_level, vu_display_mode,
remote_a_key_function, remote_b_key_function, crossfeed_type, convolution, simple,
xmos_version, mcu_version, bt_version, dim_screen_timeout, dim_screen_type, trigger_out,
multifunction_double_key, remote_mute, peq_options, pcm_options, crossfeed_options
```

`input_options` is a bitmask of *enabled* inputs. `11` = `0b1011` = USB + optical + BT, with coax
disabled in the device menu. If you get an unexpected `input_type` mapping, check this first — a
disabled input cannot be selected, and the value simply will not change.

## The address

The DAC advertises a **public** address. If you drive `btgatt-client` directly:

```bash
btgatt-client -d <addr> -t public -m 247
```

`-t public` matters. The address can *look* like a resolvable-private one; passing `-t random`
gives `Connection refused` and omitting `-t` gives `Function not implemented`.

Once bonded, the device stops advertising — that is normal for LE peripherals, not a fault.
Connect by address rather than scanning.

## Writing

The setters are **write-without-response** (`0x52`). If you use `btgatt-client`, that is the `-w`
flag, which is absent from its own help text but present in the source.

The DAC silently ignores a write it does not like. **A successful write proves nothing** — confirm
by reading state back. It also does not echo setter replies promptly; the vendor app's own volume
echo in one capture arrived 14 seconds late. Poll `cmd 278` instead of waiting.

## Related: the USB HID transport has a read verb

The community USB documentation (`tcreswick/topping-dx5ii-linux`, `docs/PROTOCOL.md`) states that
all observed frames use header `20 01` and that a request/response verb "presumably exists but has
not been identified". It has now been identified — and `20 01` is not a header at all:

```
byte 2 = verb          0x20 = write,  0x10 = READ
byte 3 = frame count   total frames in the reply
byte 4 = frame index
bytes 5-6 = command    16-bit; high byte is the property "group" (0x71 audio, 0x11 system)
bytes 7-10 = data      32-bit big-endian
```

That document reads bytes `[4:6]` as a big-endian group ID; in reality byte 4 is the frame index
and byte 5 is the command's high byte. The same bytes are on the wire, but the interpretation
differs — `0x7103` is mute, `0x710C` is getSettings.

**Polling the full state:**

```
send  22 33 | 10 01 | 00 71 0c | 00 00 00 00 | 00 00 | 66 77 | 00
                ^ READ     ^ getSettings

reply 52 frames, each carrying total=52 with index counting 0..51
```

Decoded, that block returns volume, mute, input, output, gain, PCM filter, power trigger, the input
and output option masks and the PEQ metadata — the whole of the "cannot read state at startup" gap.
**PEQ enable itself is a separate query, command `0x7132`.**

Two further corrections to the published USB notes:

- **The CRC is not validated.** Working implementations transmit `00 00` in `[11:13]` and the device
  accepts every frame. The CRC-16/MODBUS derivation correctly describes what the vendor sends; it is
  not required in order to write successfully.
- **`getSettings` is a 52-frame block, not a single reply.** A host that reads one frame and stops
  sees nothing useful, which is a likely reason the query appeared not to exist.

## Reference implementation

`src/dx5_ble.py` — ~300 lines, standard library plus `bleak` and `cryptography`. Read it alongside
this document; it is the precise form of everything above.
