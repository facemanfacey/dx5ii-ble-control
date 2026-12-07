#!/usr/bin/env python3
"""
dx5_ble.py - TOPPING DX5 II control over BLE, protocol decoded (no frame tables).

Wire format (verified byte-exact against Android vendor-app captures):
    5e c7 | seq(2, BE) | 00 | len(1) | body
    body  = raw-deflate(level 9, wbits -15)(JSON) + crc32(compressed) big-endian
    app -> DAC:  seq = 0xFFFE (single frame)
    DAC -> app:  notifications on 0x9CF1, frames may be split across notifications;
                 long messages are parts seq 0,1,2... then a final part 0xFFFF, bodies concatenated.
JSON: {"cmd":N,"type":0,"session_id":S,"errcode":0,"errmsg":"","data":{...}}
      replies have "type":1 and echo cmd.

Known commands (from captures):
    256 power        {"is_on":0|1}
    258 volume       {"volume":N}    N = -dB * 2   (0 = 0 dB, 98 = -49 dB)
    260 mute         {"is_mute":0|1}
    278 status       {}  -> full state: volume, is_mute, input_type, output_type, ...
    334 PEQ state    {}
    262 input        {"input_type":N}   ** UNVERIFIED guess from numbering; see `input` **

Requires a hub whose bluetoothd does NOT write Client Supported Features (patched BlueZ).

Usage:
    dx5_ble.py status
    dx5_ble.py volume -30.5          (refuses louder than MAX_DB unless --force)
    dx5_ble.py mute on|off
    dx5_ble.py power on|off
    dx5_ble.py input usb|optical|coax|bt|N   (performs the signed handshake, then cmd 262)
    dx5_ble.py send CMD '{"key":val}' (raw command, prints reply)
"""
import asyncio
import json
import os
import struct
import sys
import zlib

ADDRESS = os.environ.get("DX5_ADDR", "")   # set DX5_ADDR, or it is discovered by name
WRITE_UUID = "00008efa-0000-1000-8000-00805f9b34fb"
NOTIFY_UUID = "00009cf1-0000-1000-8000-00805f9b34fb"
MAX_DB = float(os.environ.get("DX5_MAX_DB", "-10"))   # speaker safety ceiling
REPLY_TIMEOUT = 4.0

CMD_POWER, CMD_VOLUME, CMD_MUTE, CMD_INPUT, CMD_STATUS = 256, 258, 260, 262, 278
CMD_HELLO, CMD_AUTH = 1, 2

INPUTS = {"usb": 0, "optical": 1, "fiber": 1, "coax": 2, "bt": 3}   # input_type values (capture 06)

# App authentication, recovered from the vendor APK (Dart AOT, ProtocolClient/SecurityManager).
# The DAC gates privileged commands (input switching, cmd 262) behind a challenge-response:
#   app -> cmd 1 {app_version, app_random}   device -> {dev_random, ...}
#   app -> cmd 2 {vendor_id:"62715", signature}
#   signature = base64( ECDSA-P256( SHA-256( b"62715" + dev_random ) ) )  as r||s (64 bytes)
# The private key is a static constant baked into the app; verified against 5 captured handshakes.
APP_VENDOR_ID = "62715"
APP_PRIVATE_KEY_HEX = "c36a17a0cb9ce01b669b2accfd743d931bce65312f1f62beefbdfb97d5ec7998"


# ---------- framing ----------

def build_frame(cmd, data=None, session_id=0):
    msg = {"cmd": cmd, "type": 0, "session_id": session_id, "errcode": 0, "errmsg": "",
           "data": data or {}}
    js = json.dumps(msg, separators=(",", ":")).encode()
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    payload = c.compress(js) + c.flush()
    body = payload + struct.pack(">I", zlib.crc32(payload))
    if len(body) > 255:
        raise ValueError("message too long for a single frame")
    return b"\x5e\xc7\xff\xfe\x00" + bytes([len(body)]) + body


def decode_body(body):
    payload, crc = body[:-4], body[-4:]
    if zlib.crc32(payload) != struct.unpack(">I", crc)[0]:
        raise ValueError("crc mismatch")
    return json.loads(zlib.decompressobj(-15).decompress(payload))


class Reassembler:
    """Turns a stream of notification chunks into decoded JSON messages."""

    def __init__(self):
        self.stream = b""
        self.parts = b""

    def feed(self, chunk):
        self.stream += chunk
        out = []
        while True:
            i = self.stream.find(b"\x5e\xc7")
            if i < 0:
                self.stream = self.stream[-1:]
                break
            if len(self.stream) < i + 6:
                self.stream = self.stream[i:]
                break
            seq = struct.unpack(">H", self.stream[i + 2:i + 4])[0]
            ln = self.stream[i + 5]
            if len(self.stream) < i + 6 + ln:
                self.stream = self.stream[i:]
                break
            body = self.stream[i + 6:i + 6 + ln]
            self.stream = self.stream[i + 6 + ln:]
            if seq == 0:
                self.parts = b""
            if seq < 0xFFFE:
                self.parts += body
                continue
            whole = self.parts + body if seq == 0xFFFF else body
            self.parts = b""
            try:
                out.append(decode_body(whole))
            except Exception as e:  # corrupt / partial
                out.append({"_error": str(e)})
        return out


# ---------- BLE ----------

class DX5:
    def __init__(self, address=None):
        from bleak import BleakClient, BleakScanner
        self.client = None
        self._address = address or ADDRESS
        self._make_client = BleakClient
        self._scan = BleakScanner
        self.rx = Reassembler()
        self.queue = asyncio.Queue()
        self.session = 0

    async def __aenter__(self):
        if not self._address:
            dev = await self._scan.find_device_by_name("DX5 II", timeout=15.0)
            if not dev:
                raise SystemExit(
                    "DX5 II not found. It is either out of range, or another central "
                    "(usually the vendor phone app) is holding the link -- the DAC "
                    "accepts only one. Set DX5_ADDR to skip the scan.")
            self._address = dev.address
        self.client = self._make_client(self._address, timeout=30.0)
        await self.client.connect()
        await self.client.start_notify(NOTIFY_UUID, self._on_notify)
        return self

    async def __aexit__(self, *a):
        try:
            await self.client.disconnect()
        except Exception:
            pass

    def _on_notify(self, _h, data):
        for msg in self.rx.feed(bytes(data)):
            self.queue.put_nowait(msg)

    async def request(self, cmd, data=None, timeout=REPLY_TIMEOUT):
        """Send a command and wait for the reply with the same cmd. Returns reply dict or None."""
        while not self.queue.empty():
            self.queue.get_nowait()
        self.session = (self.session + 1) & 0xFFFF
        await self.client.write_gatt_char(WRITE_UUID, build_frame(cmd, data, self.session),
                                          response=False)
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while (left := end - loop.time()) > 0:
            try:
                msg = await asyncio.wait_for(self.queue.get(), left)
            except asyncio.TimeoutError:
                break
            if msg.get("cmd") == cmd:
                return msg
        return None

    async def status(self):
        r = await self.request(CMD_STATUS)
        return r["data"] if r else None

    @staticmethod
    def _sign(dev_random):
        from cryptography.hazmat.primitives.asymmetric import ec, utils as au
        from cryptography.hazmat.primitives import hashes
        import base64
        priv = ec.derive_private_key(int(APP_PRIVATE_KEY_HEX, 16), ec.SECP256R1())
        der = priv.sign((APP_VENDOR_ID + str(dev_random)).encode(), ec.ECDSA(hashes.SHA256()))
        r, s = au.decode_dss_signature(der)
        return base64.b64encode(r.to_bytes(32, "big") + s.to_bytes(32, "big")).decode()

    async def handshake(self, verbose=False):
        """Challenge-response so the DAC accepts privileged commands (input switching)."""
        import random
        self.session = -1
        r1 = await self.request(CMD_HELLO, {"app_version": "100",
                                            "app_random": str(random.randint(100000, 999999))})
        dr = (r1 or {}).get("data", {}).get("dev_random")
        if dr is None:
            if verbose:
                print("hello failed:", r1)
            return False
        r2 = await self.request(CMD_AUTH, {"vendor_id": APP_VENDOR_ID, "signature": self._sign(dr)})
        ok = bool(r2) and r2.get("errcode", -1) == 0
        if verbose:
            print(f"handshake: dev_random={dr} -> {'OK' if ok else 'FAILED: ' + str(r2)}")
        return ok


# ---------- CLI ----------

def db_to_raw(db):
    return int(round(-db * 2))


def raw_to_db(raw):
    return -raw / 2


def onoff(s):
    s = s.lower()
    if s in ("on", "1", "true", "yes"):
        return 1
    if s in ("off", "0", "false", "no"):
        return 0
    raise SystemExit(f"expected on/off, got {s!r}")


def show(r):
    if r is None:
        print("no reply (command may still have applied; check `status`)")
        return 1
    err = r.get("errcode", 0)
    print(json.dumps(r["data"]) + ("" if err == 0 else f"   errcode={err} {r.get('errmsg', '')}"))
    return 0 if err == 0 else 2


async def run(argv):
    force = "--force" in argv
    argv = [a for a in argv if a != "--force"]
    if not argv:
        raise SystemExit(__doc__)
    cmd = argv[0]
    async with DX5() as dac:
        if cmd == "status":
            s = await dac.status()
            if not s:
                print("no reply")
                return 1
            if "--json" in argv:
                out = dict(s)
                out["volume_db"] = raw_to_db(s["volume"])
                print(json.dumps(out))
                return 0
            print(f"power  {'on' if s.get('is_on') else 'off'}\n"
                  f"volume {raw_to_db(s['volume']):+.1f} dB (raw {s['volume']})\n"
                  f"mute   {'on' if s.get('is_mute') else 'off'}\n"
                  f"input  {s.get('input_type')}   output {s.get('output_type')}")
            if "-v" in argv:
                print(json.dumps(s, indent=1))
            return 0
        if cmd == "volume":
            db = float(argv[1])
            if db > 0 or db < -99.5:
                raise SystemExit("volume must be between -99.5 and 0 dB")
            if db > MAX_DB and not force:
                raise SystemExit(f"refusing {db} dB: above safety ceiling {MAX_DB} dB "
                                 f"(set DX5_MAX_DB or pass --force)")
            return show(await dac.request(CMD_VOLUME, {"volume": db_to_raw(db)}))
        if cmd == "mute":
            return show(await dac.request(CMD_MUTE, {"is_mute": onoff(argv[1])}))
        if cmd == "power":
            return show(await dac.request(CMD_POWER, {"is_on": onoff(argv[1])}))
        if cmd == "input":
            a = argv[1].lower()
            want = INPUTS[a] if a in INPUTS else int(argv[1])
            if not await dac.handshake(verbose="-v" in argv):
                print("handshake failed - cannot switch input")
                return 1
            r = await dac.request(CMD_INPUT, {"input_type": want})
            after = await dac.status()
            got = after and after.get("input_type")
            ok = got == want
            print(json.dumps({"input_type": want, "verified": got, "ok": ok}))
            return 0 if ok else 2
        if cmd == "send":
            data = json.loads(argv[2]) if len(argv) > 2 else {}
            r = await dac.request(int(argv[1]), data)
            print(json.dumps(r, indent=1) if r else "no reply")
            return 0
    raise SystemExit(__doc__)


if __name__ == "__main__":
    sys.exit(asyncio.run(run(sys.argv[1:])) or 0)
