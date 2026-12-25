# Protocol notes

Everything here was observed on one stove (STOVEItaly / Vivace pellet stove, Wi-Fi
module firmware recent enough to expose the HTTP API). Offsets are 0-based.
"Verified" means checked against captured data. "From the app" means read in the
decompiled VivaceTheStove 1.12.1 code but not exercised on a stove. "Second stove"
marks what was seen on another version 0 stove, a STOVEItaly Gaio insert (Wi-Fi
firmware 220112), polled every 10 minutes, then every 5, for a few days.

## Transport

The Wi-Fi module is an ESP32 (Espressif MAC prefix). It does two things at the same time:

- Access point `STOVE-<serial>`, open network, module at `192.168.4.1`.
- Client on your home Wi-Fi with whatever IP DHCP gives it.

The app uses the AP when the phone is connected to it and goes through the
STOVEItaly cloud otherwise. The HTTP API below answers on both addresses.

Second stove: the two sides can fail separately. After a flame-out and a re-ignition,
HTTP requests to the home-network address failed for about an hour, from two different
machines, with timeouts or "no route to host", even while it answered ping at times.
Meanwhile `192.168.4.1` on the access point kept serving frames. The home-network side
then came back by itself, with a few missed polls first.

| Request | What it does |
|---|---|
| `GET /read?byte=81` | status frame (live values) |
| `GET /read?byte=49` | settings frame (on/off, set point, fan, schedule...) |
| `GET /serialflush?str=...` | writes a settings frame (see "Commands") |
| `GET /` | 403, empty body |

There is no authentication. Reads return JSON:

```
{"data":"81,0,113,0,0,207,97,95,50,1,0,1,215,0,..."}
```

`data` holds about 355 decimal values separated by commas, with a trailing comma.
Only the first `data[2] + 5` values are the frame. The rest is buffer and usually zeros.

The app also knows `/getBeaconTemp`, `/getBeaconMacAddress`, `/getBeaconOffset` and
`/beaconOffset?beaconOffset=<n>`. These are for an optional wireless room-temperature
probe. Not tested (no probe available).

## Frame layout

```
offset  0      1 .. 2         3 .. len         len+1..len+2   len+3..len+4
        cmd    len (16-bit BE) payload          CRC-A (LE)     CRC-B (LE)
```

Byte 3, the first payload byte, is the layout version: 0 on the test stove. Version 1 is
described [below](#version-1-stoves).

| Frame | cmd | len | total size |
|---|---|---|---|
| status | 81 | 113 | 118 bytes |
| settings | 49 | 166 | 171 bytes |
| command (write) | 50 | 166 | 171 bytes |

## Checksum

Both CRCs are plain CRC-16/MODBUS: reflected poly `0xA001`, init `0xFFFF`, no final
XOR, stored low byte first.

```python
def crc16_modbus(data):
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc
```

- CRC-A covers bytes `3 .. len`, so the payload only.
- CRC-B covers bytes `0 .. len+2`, so everything before it, CRC-A included. On read
  frames CRC-B is constant for a given header, because CRC-A cancels the payload out.
  It's `223,183` for status frames and `68,203` for settings frames.

Verified on 58,447 distinct status frames and every recorded settings frame.
The app's own `calcCRC` is the same function.

On **command** frames there is no CRC-A. Bytes 167-168 hold the fixed value `132,12`
(`0x0C84`), whatever the payload. That's why the forum noticed only bytes 169-170
changing between commands.

## Status frame (`/read?byte=81`)

| Offset | Meaning | Notes |
|---|---|---|
| 5-7 | counter, seconds | 24-bit LE. Doesn't match any known uptime. Second stove: real time, also while the stove is off (about 600 per 10-minute poll). |
| 9 | on/off as commanded | Flips within a poll of the command, even while the stove is still hot. It isn't "flame burning". Second stove: read 0 at the first poll after an E01 flame-out. |
| 10 | program | 0 off, 1 on, 2 external thermostat. Confirmed on the second stove: changing the program from the panel gives these three values. |
| 11 | room fan setting | 1-5 |
| 12-13 | set point ×10 | 16-bit LE. Verified: 25.7 °C reads as `1,1`. |
| 20 | auto-off | 0/1. Second stove: read 0 at the first poll after writing byte 19 of the settings frame. |
| 26 | error code | Always 0 so far on the test stove. Second stove: 1 when the panel showed E01 (empty hopper). See the table below. |
| 34-35 | room temperature ×10 | 16-bit LE. 25.5 °C reads as `255,0`, so only `255,255` means "no value". |
| 38 | structure temperature, °C | |
| 42-43 | smoke temperature, °C | 16-bit LE, goes above 255 °C at full power |
| 46-47 | ? | 16-bit LE. Second stove: about 240-250 with the stove cold, up to about 315 while burning. It follows the structure temperature (byte 38) with a lag, and rose once when the room fan was turned down. Could be a temperature in tenths of °C, maybe the electronics'. |
| 50 | ? | Second stove: moves in step with bytes 54-55, about byte 54 = 65 + 1.22 × byte 50: likely the same reading on another scale. |
| 54-55 | combustion air flow, raw | 16-bit LE. **Not a temperature.** See below. |
| 60 | power demand | Second stove: 80 + 5 × (set point − room temperature, in tenths of °C), kept between 80 and 130. It matched every poll with the stove on over two days, at several set points, sometimes by one less (the stove seems to round down). So the stove modulates over 1 °C: 80 from the set point up, 130 from 1 °C below. Computed during ignition too; frozen while the stove is off. |
| 62 | ? | Second stove: 1 while igniting or burning, 0 in almost every poll where byte 100 is 0 (brazier cleaning, stop). Could mean "auger enabled". |
| 63 | pellet level, 0-5 scale? | The sample in `read_byte_81.txt` has 2 here with byte 64 at 15, which could be the "2/5" of the app's "2/5 - 18 cm". Second stove: 0 while byte 64 is 0-4, 1 from 5 to 8, 2 at 9, in every poll. |
| 64 | pellet level | The app shows it as "2/5 - 18 cm". Max seen: 38. Second stove: neither the app nor the stove's display shows a level. The byte jumps at each refill but never above 9, and reads 0 for most of a load: the physical sensor seems faulty. |
| 96 | igniter | 1 for 2-9 min at each ignition or re-ignition |
| 97-98 | ? | `1,70` in the sample in `read_byte_81.txt`. Second stove: `1,70` at every power, while stopped and during brazier cleaning, when byte 100 drops to 0; `1,20` during ignition, like byte 100. Byte 97 isn't the power level. Byte 98 could be the auger setting for the phase, and byte 100 the current command. |
| 99 | power level | 1-5. Second stove: from byte 60, 90 or less → 1, 100 or less → 2, 110 or less → 3, 120 or less → 4, more → 5. That is steps of 0.2 °C below the set point: 1 at 0.2 °C or less, 5 at 0.9 °C or more. Every tenth from 0 to 1 °C was seen, each always with the same power. Always 1 during ignition. 0 when auto-off stops the auger. |
| 100 | auger (pellet motor) | raw. Second stove: 70 while burning, at every power from 1 to 5; 20 during ignition; 0 during brazier cleaning and when auto-off stops it. At 70, pellets were heard dropping in batches about every 13 s, so 70 doesn't look like a speed in rpm. |
| 101 | room fan speed | raw. About 65 at setting 1, 85 at 2, 130 at 4. Second stove: about 105-110 at setting 3 and 115-130 at 5 once warm, lower while the stove warms up. |
| 102 | smoke fan speed | raw. Hits 255 during ignition. Second stove: also 255 with byte 100 at 0 for one poll while burning, a few times a day: most likely the periodic brazier cleaning. |
| 104 | ? | Small counter (0-3) that resets. Not an ignition counter here. |
| 106-107 | minutes running today | 16-bit LE on the second stove, where it goes past 1,000 (byte 106 alone wraps at 255). +1 per minute while the stove runs, including the shutdown after a flame-out. Frozen while the stove rests, not reset by the next ignition. Back to 0 at midnight, even with the stove running. |
| 108-109 | burning-phase counter | 16-bit LE on the second stove: byte 109 goes to 1 when byte 108 passes 255. +1 every 120 s during ignition, about every 276 s while burning, at power 2 to 5; at a similar rate over the only two hours seen at power 1. Frozen once the flame is out. Since its rate doesn't follow the power level, it doesn't count pellets. Back to 0 at midnight along with bytes 106-107. |
| 114-115 | CRC-A | |
| 116-117 | CRC-B | |

Some community configs call bytes 54-55 "flow temperature". On the test stove they follow
the smoke fan, with a correlation of 0.86 over about 58k samples: about 40 when off,
90 at power 1, 130 at power 5, 250-350 during the ignition blast. The igniter switching
on doesn't move the value. The smoke fan starting does, within the same 15 s poll.
So it reads like an air-flow sensor, in raw units.

## Settings frame (`/read?byte=49`) and commands

| Offset | Meaning | Values |
|---|---|---|
| 4 | on/off | 0/1 |
| 5 | program | 0 off, 1 on, 2 external thermostat |
| 6 | room fan | 1-5. The stove panel doesn't accept 0. |
| 7-8 | set point ×10 | 16-bit LE. The panel allows 5.0-35.0 °C. |
| 11-12 | set point ×10 | same value again |
| 19 | auto-off | 0/1. Written on both stoves, see below. |
| 41-166 | weekly schedule | 7 days × 3 slots × 6 bytes, see below |
| 167-168 | CRC-A on reads, `132,12` on commands | |
| 169-170 | CRC-B | |

Schedule slot for day `d` (0 = Monday) and slot `s` (0-2) starts at `41 + 18*d + 6*s`:
`start hour, start min, stop hour, stop min, temp lo, temp hi` (temp ×10, LE). An
unused slot is six `255` bytes. This is from the app; the test stove had an empty schedule.
The second stove has one, and its settings frame matches the layout: slot 0 of every
day is `0,0,23,59,176,0` (00:00-23:59 at 17.6 °C) and slots 1 and 2 are `255`. See
`samples/stove2_read_byte_49.txt`.

### Writing

A command is the settings frame you just read, with these changes:

1. byte 0 = `50`, bytes 1-3 = `0,166,0`
2. change only the field you want
3. bytes 167-168 = `132,12`
4. bytes 169-170 = CRC-16/MODBUS over bytes 0-168, LE

Then send all 171 values, zero-padded to 3 digits and comma-joined:

```
GET /serialflush?str=050,000,166,000,001,000,001,220,000,000,008,220,000,000,008,...,132,012,194,093
```

The commas are sent URL-encoded as `%2C`. That's what the app does, and the only form
tested. The module answers
`200` with an empty body. The stove applies the change in 3-6 s. Re-read `byte=49`
to confirm.

This is also how the app does it: it keeps the last `byte=49` response in a buffer and
patches it. So **always build a command from a fresh read**. Every byte you don't
touch gets written back, including on/off. A stale copy can switch the stove on or
off, or bring back an old schedule.

Example from the test stove, set point 21.5 -> 22.0 °C. The full frames are in `samples/`.

```
read  49,0,166,0,1,0,1,215,0,0,8,215,0,0,8,10,0,0,8,0,2,1,0,255, ... ,255,116,171,68,203
write 50,0,166,0,1,0,1,220,0,0,8,220,0,0,8,10,0,0,8,0,2,1,0,255, ... ,255,132,12,194,93
```

A diff of the settings frame before and after this command shows that only bytes 7
and 11 changed, plus the CRC-A the stove recomputed.

Test stove: auto-off written from 0 to 1 and back, byte 19 only; status byte 20 followed
within a poll each time.

Second stove: auto-off written the same way, byte 19 from 1 to 0 and nothing else.
The settings frame read back a few seconds later had byte 19 at 0 and every other
setting (bytes 4-166) unchanged; byte 20 of the status frame read 0 at the next poll.
Its bytes 13-22 match the test stove's apart from auto-off.

## Version 1 stoves

Some stoves use a longer layout. The length is 16-bit big-endian in bytes 1-2 and byte 3
is the version, so headers read `81,0,123,1` and `49,1,95,1` (351 = 1×256 + 95). The app
doesn't detect it from the frame: the version comes from the stove's QR code or the
"Version" field at setup.

Offsets below are from the app and match a real frame from a version 1 stove
([issue #1](https://github.com/iGThomas/stoveitaly-local/issues/1), in `samples/`).

Status frame, 128 bytes. Same as version 0 up to byte 11, then:

| v0 | v1 | Meaning |
|---|---|---|
| – | 12 | ducted fan setting (1-5) |
| 12-13 | 13-14 | set point ×10 |
| – | 17-18 | second set point ×10 (22.0 °C in the sample; not sent by any app command) |
| 20 | 25 | auto-off |
| 26 | 31 | error code |
| 34-35 | 40-41 | room temperature ×10 |
| 38 | 48 | structure temperature |
| 42-43 | 52-53 | smoke temperature |
| 54-55 | 64-65 | air flow |
| 64 | 74 | pellet level, cm |
| 96 | 106 | igniter |
| 99 | 109 | power level (by analogy, +10 like its neighbours) |
| 100-102 | 110-112 | auger, room fan, smoke fan |
| – | 113 | ducted fan speed |
| 104, 106 | 114, 116 | counters |
| 114-117 | 124-127 | CRC-A, CRC-B |

Settings frame, 356 bytes. Bytes 4-19 are the same as version 0. Byte 23 is the ducted
fan setting, 24-31 hold the second set point, the schedule starts at
`72 + 40*d + 8*s`, CRC-A is at 352-353. The bridge returns only 355 values, so the last
byte of CRC-B is cut off; check CRC-A only.

A command is the settings frame with byte 0 = `50`, the field changed, CRC-A left as
read (the app doesn't recompute or replace it) and CRC-16/MODBUS over bytes 0-353 in
354-355. 356 bytes are sent. Built the same way as the app; not yet confirmed on a stove.

## Error codes

From the HACF thread. Not verified unless the row says so: the test stove never reported
an error.

| Code | Meaning |
|---|---|
| 1 | Fire went out (no pellets, sawdust in the hopper). Second stove: seen as E01 on the panel after the hopper ran empty, frame in `samples/stove2_e01_read_byte_81.txt`. |
| 2 | Ignition failed |
| 3 | Not enough air intake (door, ash drawer, blocked flue) |
| 4 / 5 | Probe Tc1 / Tc2 disconnected or broken |
| 6 | Mains sync error |
| 7 / 8 | EEPROM error |
| 9 | Pressure sensor fault |
| 10 / 16 | Power cut |

## Open questions

- Byte 104 of the status frame, what bytes 5-7 count from and what bytes 108-109
  count exactly.
- Version 1 commands: reported working by [one user](https://github.com/iGThomas/stoveitaly-local/issues/1), not checked byte by byte.
- The probe ("beacon") endpoints.
- Clock sync, cleaning reset and hour counters (`sendClock`, `sendClean`, `sendHours` in
  the app). They build their own short frames, not the 171-byte settings frame. On the
  second stove, the app's counters screen showed 26,010 ignitions and 46,888 minutes of
  running time. Neither value appears in the status or the settings frame, at any
  offset, as 16 or 24 bits in either byte order, so the app reads them some other way.
- Writing the chrono program and chrono activation (byte 5). The layouts come from the
  app, but neither has been written to a stove yet.
- Whether older Wi-Fi module firmware (before the HTTP API) speaks the same frames
  over raw TCP. The app has a socket fallback for it.
