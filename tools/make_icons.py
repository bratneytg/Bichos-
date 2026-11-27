"""Genera los iconos PNG de la app web (solo stdlib). Uso: python tools/make_icons.py"""
import math
import struct
import zlib
from pathlib import Path

BG, BODY, DARK, SHINE = (17, 20, 26), (229, 83, 75), (20, 22, 28), (255, 255, 255)
SPOTS = [(-0.13, -0.02, 0.07), (0.13, -0.02, 0.07), (-0.07, 0.13, 0.055), (0.07, 0.13, 0.055)]


def render(size: int) -> bytes:
    ss = 3  # supermuestreo para bordes suaves
    rows = []
    for y in range(size):
        row = bytearray([0])
        for x in range(size):
            acc = [0, 0, 0]
            for sy in range(ss):
                for sx in range(ss):
                    u = (x + (sx + .5) / ss) / size - .5
                    v = (y + (sy + .5) / ss) / size - .5
                    c = BG
                    if math.hypot(u, v + 0.17) < 0.1:  # cabeza
                        c = DARK
                    elif (u / 0.3) ** 2 + ((v - 0.06) / 0.31) ** 2 < 1:  # cuerpo
                        c = BODY
                        if abs(u) < 0.008 and v > -0.2:  # línea central
                            c = DARK
                        for sx0, sy0, r in SPOTS:
                            if math.hypot(u - sx0, v - sy0) < r:
                                c = DARK
                        if math.hypot(u + 0.1, v + 0.1) < 0.025:
                            c = SHINE
                    acc = [a + b for a, b in zip(acc, c)]
            row += bytes(a // (ss * ss) for a in acc)
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


if __name__ == "__main__":
    out = Path(__file__).resolve().parent.parent / "src" / "bicho" / "web"
    for s in (180, 192, 512):
        (out / f"icon-{s}.png").write_bytes(render(s))
        print("icon", s)
