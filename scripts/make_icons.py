#!/usr/bin/env python3
"""Generate the PWA icons (a white drop on a dark rounded square) with the standard library only."""
import math
import struct
import sys
import zlib
from pathlib import Path

BG = (15, 23, 42)
ACCENT = (56, 189, 248)
WHITE = (240, 249, 255)


def png(path, size, maskable=False):
    rows = []
    r_corner = 0 if maskable else size * 0.22
    scale = 0.62 if maskable else 0.78
    cx, cy = size / 2, size * 0.56
    R = size * 0.25 * scale / 0.78
    for y in range(size):
        row = bytearray([0])
        for x in range(size):
            # rounded-square background (full bleed for maskable)
            inside = True
            if r_corner:
                dx = max(r_corner - x, 0, x - (size - 1 - r_corner))
                dy = max(r_corner - y, 0, y - (size - 1 - r_corner))
                inside = dx * dx + dy * dy <= r_corner * r_corner
            if not inside:
                row += bytes((0, 0, 0, 0))
                continue
            col = BG
            # drop = circle + triangle tip pointing up
            px, py = x + 0.5, y + 0.5
            in_circle = (px - cx) ** 2 + (py - cy) ** 2 <= R * R
            tip_y = cy - R * 2.1
            in_tip = False
            if tip_y <= py <= cy:
                t = (py - tip_y) / (cy - tip_y)
                half = R * math.sin(math.acos(max(-1, min(1, 1 - t)))) if t < 1 else R
                half = R * t ** 0.9
                in_tip = abs(px - cx) <= half
            if in_circle or in_tip:
                col = ACCENT
                # highlight
                if (px - (cx - R * 0.35)) ** 2 + (py - (cy + R * 0.05)) ** 2 <= (R * 0.22) ** 2:
                    col = WHITE
            row += bytes((*col, 255))
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
    data += chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")
    Path(path).write_bytes(data)


if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "web/icons")
    out.mkdir(parents=True, exist_ok=True)
    png(out / "icon-192.png", 192)
    png(out / "icon-512.png", 512)
    png(out / "icon-maskable-512.png", 512, maskable=True)
    print("icons written to", out)
