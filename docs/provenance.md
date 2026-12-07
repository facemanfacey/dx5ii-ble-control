# Provenance, and what is measured vs guessed

## Method

Black-box. Captured the vendor Android app's Bluetooth HCI traffic on a phone whose firmware still
writes the log, replayed frames against a retail DAC, and read state back over USB HID to confirm
every effect. **No firmware was dumped. No vendor software was decompiled** — with the single
exception noted below, where the auth signer was disassembled to recover a key that is otherwise a
black box.

The USB side was not reverse-engineered by us at all; it is documented by
[tcreswick/topping-dx5ii-linux](https://github.com/tcreswick/topping-dx5ii-linux) and was used here
to confirm BLE results against an independent source of truth.

## Confidence levels

| Claim | Basis |
|---|---|
| Frame format, `5e c7` magic, length, sequence | Direct from captured traffic |
| CRC-32 over body, big-endian | 6/6 exact matches against `zlib.crc32` |
| Payload is raw deflate JSON, not encrypted | Decompresses cleanly; entropy 5.5–6.1 bits/byte; long identical runs |
| Volume `cmd 258`, `N = −dB × 2` | Set over BLE, confirmed over USB HID, repeatedly |
| Mute `cmd 260`, power `cmd 256` | Same method |
| Input `cmd 262` values 0/1/3 | Switched each, confirmed over USB HID |
| ECDSA-P256 handshake and key | All 5 captured signatures verify offline; live handshake succeeds |
| BlueZ Client Supported Features write as the root cause | A raw-ATT client that never sends it works; every BlueZ path that does, fails |
| Status fields list | Returned by `cmd 278` on this unit |
| PEQ preset, crossfeed, balance command IDs | **NOT KNOWN** — not captured, not guessed at |

## Known gaps

- **Coax (input 2) was untested** — disabled in the device menu on the test unit. The value is
  inferred from the vendor app's option ordering and from `input_options` being `0b1011`.
- **PEQ band editing** requires a multi-frame exchange with TOPPING Tune that was not captured.
- **Stream status (`cmd` telemetry)** fires on input changes but its value-to-sample-rate mapping is
  not charted.
- Verified on **one unit, firmware 2.58, one host**. Other Topping models in the same family may
  share the framing with different property IDs — unverified.

## A correction worth recording

An early claim in this work was that the payload was "raw binary state" and that individual bytes
could be edited in place. That is wrong — it is deflate-compressed JSON, so byte offsets mean
nothing and must be rebuilt. Two published conclusions had to be retracted:

- `payload[70]` is **not** a checksum. Frames differing only in volume carry an identical value
  there, which a checksum could not do.
- "No notifications is the anomaly" was **wrong**. The device sends no notification on a successful
  set even to a working host. Only queries and device-originated changes produce them.

Both retractions are left in the record rather than tidied away, because each one sent the
investigation in a wrong direction for a while and an accurate account is more useful than a clean
one.

## Legal

Interoperability work on hardware the author owns. This document and the client are independent
implementations. Topping Dongguan Electronics and Thesycon Systemsoftware are not affiliated with
this project and have not endorsed it. Writing unknown property IDs or values to the device may have
unintended effects — the vendor's own protocol has no guard rails.
