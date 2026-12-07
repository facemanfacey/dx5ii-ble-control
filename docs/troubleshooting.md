# Troubleshooting — every dead end, and what it actually meant

Written down because these cost hours and each one looks like a different fault.

## "The write succeeds but nothing happens"

**Most likely: BlueZ has wedged the DAC.** It writes `0x05` to the Client Supported Features
characteristic (`0x2B29`, handle `0x0006`) after discovery; this DAC never answers, and its ATT
server then ignores everything. Every BlueZ path shares that code.

Patch it out and rebuild — see the README. You will know you have the unpatched version because
`btmon`/`btgatt-client` show the write to handle `0x0006` immediately after discovery.

Do not chase the MTU, the ATT opcode, the CRC or pairing until you have eliminated this.

## "ATT error 0x0e (Unlikely Error)"

Two different meanings, both real:

- **Write too long for the MTU.** Plain `bleak` on Linux reports an MTU of **23** and never
  negotiates higher. Windows gets 247–263 on the same device. If you need a large write, use a
  client that requests the MTU (`btgatt-client -m 247`) or send fewer bytes.
- **An unanswered request from an earlier step**, if BlueZ is wedged as above.

An 84-byte frame at MTU 23 fails every time. This is why a payload can be proven on one host and
look dead on another.

## `BleakDeviceNotFoundError` / device not advertising

**The DAC accepts exactly one BLE central.** If the vendor phone app is open, it holds the link.
Force-stop it:

```bash
adb shell am force-stop com.topping.home
```

or switch the phone's Bluetooth off. The DAC then advertises again within seconds.

A **bonded** LE peripheral also stops advertising by design — connect by address, do not scan.

## "AuthenticationFailed" when pairing

Blueprint: from a script, BlueZ has no agent registered, so nothing can answer the pairing. Register
one:

```bash
{ echo "agent NoInputNoOutput"; echo "default-agent"; echo "pair <addr>"; } | bluetoothctl
```

Also check for a **stale bond** on the host side: `bluetoothctl remove <addr>` then pair again.

**Note:** you probably do not want to bond at all. The working hosts never do — the vendor app sends
**zero SMP packets**. An unbonded connection is what the happy path looks like.

## `Connection refused` / `Function not implemented` with btgatt-client

The address type. The DAC advertises a **public** address:

```bash
btgatt-client -d <addr> -t public -m 247
```

`-t random` → `Connection refused`. No `-t` → `Function not implemented`.

## `Text file busy` when installing a built bluetoothd

Stop the service first. `cp` cannot overwrite a running binary:

```bash
sudo systemctl stop bluetooth
sudo cp src/bluetoothd /usr/libexec/bluetooth/bluetoothd
sudo systemctl start bluetooth
```

## The DAC stops responding after a minute of testing

**It auto-standbys on signal loss.** While asleep it accepts nothing, drops links, and generally
looks broken. Disable it over USB HID (`power-trigger` → `off`) before testing anything.

Many "the write is ignored" results are this.

## USB HID read commands return nothing

**Firmware below 2.58 does not answer them.** It pushes state unprompted but replies to no read.
Update the firmware (drag-and-drop onto the `TOPPING FW` volume: power off, hold the multifunction
knob, power on, copy the `.Topping` file, power cycle).

**The update resets settings** — the unit comes back with the line outputs muted. Restore your
output mode afterwards or you will spend a while wondering why there is no sound.

## `hid` and `hidapi` both install a module named `hid`

Uninstall `hid`, keep `hidapi`. On Windows also register the DLL before import:

```python
import os; os.add_dll_directory(r"...\venv\Scripts")
```

## `--json` produced human-readable output

If you are adapting a CLI, check the flag actually exists. A `status` implementation that supports
`-v` but silently ignores `--json` leaves a `command_line` sensor permanently unable to parse, and
Home Assistant reports only:

```
Unable to parse output as JSON: power  on
```

## Home Assistant entities do not appear after adding a package

**Restart HA twice.** The first restart after adding a package can silently miss it with no error in
the log and a clean `check_config`. Compare `core.restore_state` before and after.

## "The app is not supported." (errcode -2)

The auth signature was rejected. Either you tried to replay a captured one — impossible, `dev_random`
changes every session — or your signing message or key is wrong. See [auth.md](auth.md).

## Things that are not faults

- **Zero notifications after a successful set.** Normal. The DAC does not push state on a setter;
  it only pushes on *changes it originates* and on queries.
- **Setter replies arriving very late.** One captured volume echo arrived 14 seconds later. Poll
  `cmd 278` rather than waiting on the reply.
- **Long bursts of frames after an input change.** Expected: the device re-broadcasts crossfeed,
  input and stream-status properties together.
- **All-zero 16-byte HID reports.** Padding. Ignore them.

## A method note, if you are debugging something like this

The failure mode that eats the most time is a **fix that is individually verified yet changes
nothing**. When that happens repeatedly, the diagnosis has stopped converging — stop and write down
what has been eliminated rather than reaching for the next variant. In this project the true cause
was found by reading the protocol out of a working host's traffic, not by trying more client
configurations.
