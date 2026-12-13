#!/usr/bin/env python3
"""Reproduce the freeze: flip one timestamp bit in an MPEG-TS capture.

Usage: flip_timestamp.py input.ts output.ts VIDEO_PID
Flips bit 28 of one PTS (and DTS) halfway through the file, a jump of about
50 minutes, and sets the TEI bit on that packet as a tuner would.
"""
import sys


def flip(data, video_pid):
    """Modify data in place. Returns True if a timestamp was found."""
    start = 0
    while start + 188 < len(data) and not (data[start] == data[start + 188] == 0x47):
        start += 1
    middle = start + len(data) // 2 // 188 * 188
    for i in range(middle, len(data) - 187, 188):
        pid = (data[i + 1] & 0x1F) << 8 | data[i + 2]
        if pid != video_pid or not data[i + 1] & 0x40:
            continue
        p = i + 4
        if data[i + 3] & 0x20:
            p += 1 + data[p]
        if p + 19 > i + 188 or data[p:p + 3] != b"\0\0\1" or not data[p + 7] & 0x80:
            continue
        data[p + 10] ^= 0x40
        if data[p + 7] & 0x40:
            data[p + 15] ^= 0x40
        data[i + 1] |= 0x80
        return True
    return False


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    with open(sys.argv[1], "rb") as f:
        ts = bytearray(f.read())
    if not flip(ts, int(sys.argv[3], 0)):
        sys.exit("no timestamp found on that PID")
    with open(sys.argv[2], "wb") as f:
        f.write(ts)
