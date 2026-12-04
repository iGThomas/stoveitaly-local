#!/usr/bin/env python3
"""Build (and optionally send) STOVEItaly / Vivace pellet-stove commands.

Protocol (ESP32 Wi-Fi bridge):
  read settings : GET http://<ip>/read?byte=49  -> {"data":"49,0,166,0,..."}
  send command  : GET http://<ip>/serialflush?str=050,000,166,000,...  (3-digit, comma-joined)

Two layouts: length is 16-bit big-endian in bytes 1-2, byte 3 is the version.
  version 0: 49,0,166,0  171 bytes
  version 1: 49,1,95,1   356 bytes (commands untested on a real stove)

A command is the CURRENT settings frame (fresh byte=49 read) with:
  [0]=50 (write),
  the field(s) you change,
  version 0: [167]=132, [168]=12 (fixed marker over CRC-A); version 1: CRC-A kept as read,
  CRC-16/MODBUS over everything before it, little-endian, appended.
Fields (both versions): [4] on/off, [5] program (0 off / 1 on / 2 external thermostat),
        [6] fan 1-5, [7-8] and [11-12] set temperature x10 (16-bit LE, written twice),
        [19] auto-off (0/1). Version 0 schedule: [41-166].

Usage:
  stove_command.py <ip> --set-temp 22.0 [--send]
  stove_command.py <ip> --on | --off [--send]
  stove_command.py <ip> --auto-off on|off [--send]
Without --send it only prints the URL (dry run).
"""
import argparse
import json
import sys
import urllib.parse
import urllib.request


def crc16_modbus(data):
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


LAYOUTS = {166: (0, 167, (132, 12)), 351: (1, 352, None)}  # length: (version, CRC-A index, marker)


def layout(f):
    lay = LAYOUTS.get(f[1] * 256 + f[2])
    if f[0] not in (49, 50) or lay is None or f[3] != lay[0]:
        raise ValueError(f"unexpected settings frame header: {f[:4]}")
    return lay


def read_settings(ip):
    with urllib.request.urlopen(f"http://{ip}/read?byte=49", timeout=8) as r:
        data = json.load(r)["data"]
    frame = [int(x) for x in data.split(",") if x != ""]
    _, n, _ = layout(frame)
    # verify the stove's own checksum before trusting the content
    # (the bridge cuts version-1 frames before the end of CRC-B, so only CRC-A is checked)
    crc_a = crc16_modbus(frame[3:n])
    if frame[n:n + 2] != [crc_a & 0xFF, crc_a >> 8]:
        raise ValueError("settings frame failed its CRC check; not building a command from it")
    return frame[:n + 2]


def build_command(settings, on=None, set_temp=None, auto_off=None):
    f = list(settings)
    _, n, marker = layout(f)
    f[0] = 50
    if on is not None:
        f[4] = 1 if on else 0
    if set_temp is not None:
        v = round(set_temp * 10)
        if not 50 <= v <= 350:
            raise ValueError("set temperature must be between 5.0 and 35.0 °C")
        f[7], f[8] = v & 0xFF, v >> 8
        f[11], f[12] = v & 0xFF, v >> 8
    if auto_off is not None:
        f[19] = 1 if auto_off else 0
    if marker:
        f[n], f[n + 1] = marker
    crc = crc16_modbus(f[0:n + 2])
    return f + [crc & 0xFF, crc >> 8]


def command_url(ip, frame):
    s = ",".join(f"{b:03d}" for b in frame)
    return f"http://{ip}/serialflush?" + urllib.parse.urlencode({"str": s})


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("ip")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--set-temp", type=float)
    g.add_argument("--on", action="store_true")
    g.add_argument("--off", action="store_true")
    g.add_argument("--auto-off", choices=["on", "off"])
    p.add_argument("--send", action="store_true", help="actually send (default: dry run)")
    a = p.parse_args()

    settings = read_settings(a.ip)
    on = True if a.on else False if a.off else None
    auto_off = None if a.auto_off is None else a.auto_off == "on"
    cmd = build_command(settings, on=on, set_temp=a.set_temp, auto_off=auto_off)
    version, n, _ = layout(settings)
    changed = [i for i in range(4, n) if cmd[i] != settings[i]]
    print("current : version=%d on=%d program=%d fan=%d set=%.1f auto-off=%d" % (version, settings[4], settings[5], settings[6], (settings[8] * 256 + settings[7]) / 10, settings[19]))
    print("changed bytes (excluding header/marker/CRC):", changed)
    url = command_url(a.ip, cmd)
    print(url)
    if a.send:
        with urllib.request.urlopen(url, timeout=8) as r:
            print("HTTP", r.status, r.read()[:200])
    else:
        print("(dry run, nothing sent)")


if __name__ == "__main__":
    sys.exit(main())
