# Input auth: the ECDSA handshake

Volume, mute, power and status work on a bare connection. **Input (`cmd 262`) is different** — the
DAC ignores it unless the session first proves it is the vendor app.

## The exchange

```
app -> cmd 1  {"app_version": "100", "app_random": "<6 digits>"}
dev ->        {"dev_version": "100", "dev_random": "<10 digits>", "vendor_id": "20975",
               "product_id": "27328", "signature": "<base64, 64 bytes>"}

app -> cmd 2  {"vendor_id": "62715", "signature": "<base64, 64 bytes>"}
dev ->        {}                                    errcode 0
         or   {"errcode": -2, "errmsg": "The app is not supported."}
```

## What is signed

```
message  = ASCII("62715" + str(dev_random))
signature = ECDSA / SECP256R1 (P-256) / SHA-256
encoding  = r || s, each 32 bytes big-endian, base64  (64 bytes total)
```

`app_random` is **not** part of the signed message. Only the vendor id string and the challenge.

## The private key

A static constant in the vendor APK — identical on every install, not per-device:

```
c36a17a0cb9ce01b669b2accfd743d931bce65312f1f62beefbdfb97d5ec7998
```

Derived public key, `04 || X || Y`:

```
0434e6fc6c357fe5aa6e16f73e45c8d53887ffb1057aca77e3151e074bdbc9ff39
  cf07e3864eb1b994b4021cdf2563a4a32cac86ddac68fd30702936a2f2f20525
```

This was verified by checking that all five captured `app_sig` values verify against this public key
over SHA-256 of the expected message. It is published in the app, and reproduced here only so
independent clients can authenticate.

## Why replay does not work

`dev_random` is fresh every session. Observed twice in a row: `2078277725`, then `1866773628`.
A signature captured from an earlier session was computed against a different challenge, so it is
rejected with `errcode -2`. Rotation through several captured pairs has the same defect.

ECDSA is randomised, so you sign fresh each time — the DAC verifies with the matching public key and
does not care that the signature differs from the app's.

## Python

```python
import base64, base64 as b64
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, utils as asy

KEY = int("c36a17a0cb9ce01b669b2accfd743d931bce65312f1f62beefbdfb97d5ec7998", 16)

def sign(dev_random: str) -> str:
    priv = ec.derive_private_key(KEY, ec.SECP256R1())
    der = priv.sign(b"62715" + dev_random.encode(), ec.ECDSA(hashes.SHA256()))
    r, s = asy.decode_dss_signature(der)
    return base64.b64encode(r.to_bytes(32, "big") + s.to_bytes(32, "big")).decode()
```

`cryptography` must be importable **wherever the controller runs**. Inside a Home Assistant
container that means installing it there, not on the host:

```bash
docker exec homeassistant pip install cryptography
```

## The device also signs

`dev_random`'s reply carries the device's own 64-byte signature, which the app verifies with the
device's public key. **You can skip that** — you are the client, and the DAC does not require you to
prove you checked it.

## How this was recovered

For anyone facing the same problem on another Topping model:

1. Build `worawit/blutter` with the [devgo-cn/blutter-dart313](https://github.com/devgo-cn/blutter-dart313)
   patch — Dart 3.13 merged the VM and isolate snapshots into `_kDartSnapshotData`, and upstream
   does not know the new symbol.
2. Run with **`--no-analysis`**. Full analysis dies on this binary (`processLoadStore`,
   `BoxInt64Instr`, `CallLeafRuntime` errors, thousands of them) and takes the process with it.
   `--no-analysis` completes in about 90 seconds and still produces the object pool.
3. Grep the pool and string dump for `ProtocolClient`, `SecurityManager`, `SHA-256`,
   `^(.+)/(DET-)?ECDSA$` and `私钥字节未配置` ("private-key bytes not configured" — which is what
   tells you the key is a static constant rather than per-install).
4. Disassemble the signer with capstone and resolve each object-pool load back to its pool index.
5. Take the 32-byte constants near the protocol strings and test them as a P-256 private key over
   plausible message layouts. One verifies all captured signatures — that is your key.

A constant-only scan for an HMAC key finds nothing, because the scheme is ECDSA and a curve scalar
does not look like a key literal. Do not conclude "no key" from that alone; it is what convinced one
of us to give up, wrongly, twice.
