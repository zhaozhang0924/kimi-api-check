"""Pure-Python multimodal test media generators (PNG, verified H.264 MP4, SVG)."""

from __future__ import annotations

import base64
import struct
import zlib
from functools import lru_cache

# Genuine 3-second 64x64 5fps yuv420p H.264 pure-red MP4 (1971 bytes, 15 frames, ffmpeg-verified)
_RED_MP4_BASE64 = (
    "AAAAIGZ0eXBpc29tAAACAGlzb21pc28yYXZjMW1wNDEAAAPtbW9vdgAAAGxtdmhkAAAAAAAAAAAAAAAAAAAD6AAAC7gAAQAAAQ"
    "AAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAgAAAxh0cmFrAAAAXHRraGQAAAADAAAAAAAAAAAAAAABAAAAAAAAC7gAAAAAAAAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAA"
    "AAABAAAAAAAAAAAAAAAAAABAAAAAAEAAAABAAAAAAAAkZWR0cwAAABxlbHN0AAAAAAAAAAEAAAu4AAAQAAABAAAAAAKQbWRpYQ"
    "AAACBtZGhkAAAAAAAAAAAAAAAAAAAoAAAAeABVxAAAAAAALWhkbHIAAAAAAAAAAHZpZGUAAAAAAAAAAAAAAABWaWRlb0hhbmRs"
    "ZXIAAAACO21pbmYAAAAUdm1oZAAAAAEAAAAAAAAAAAAAACRkaW5mAAAAHGRyZWYAAAAAAAAAAQAAAAx1cmwgAAAAAQAAAftzdG"
    "JsAAAAv3N0c2QAAAAAAAAAAQAAAK9hdmMxAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAAAAEAAQABIAAAASAAAAAAAAAABFUxhdmM2"
    "Mi4xMS4xMDAgbGlieDI2NAAAAAAAAAAAAAAAGP//AAAANWF2Y0MBZAAK/+EAGGdkAAqs2UQmwEQAAAMABAAAAwAoPEiWWAEABm"
    "jr48siwP34+AAAAAAQcGFzcAAAAAEAAAABAAAAFGJ0cnQAAAAAAAAJkAAAAAAAAAAYc3R0cwAAAAAAAAABAAAADwAACAAAAAAU"
    "c3RzcwAAAAAAAAABAAAAAQAAAIhjdHRzAAAAAAAAAA8AAAABAAAQAAAAAAEAACgAAAAAAQAAEAAAAAABAAAAAAAAAAEAAAgAAA"
    "AAAQAAKAAAAAABAAAQAAAAAAEAAAAAAAAAAQAACAAAAAABAAAoAAAAAAEAABAAAAAAAQAAAAAAAAABAAAIAAAAAAEAABgAAAAA"
    "AQAACAAAAAAcc3RzYwAAAAAAAAABAAAAAQAAAA8AAAABAAAAUHN0c3oAAAAAAAAAAAAAAA8AAALPAAAADgAAAAwAAAAMAAAADA"
    "AAABQAAAAOAAAADAAAAAwAAAAUAAAADgAAAAwAAAAMAAAAFQAAAAwAAAAUc3RjbwAAAAAAAAABAAAEHQAAAGF1ZHRhAAAAWW1l"
    "dGEAAAAAAAAAIWhkbHIAAAAAAAAAAG1kaXJhcHBsAAAAAAAAAAAAAAAALGlsc3QAAAAkqXRvbwAAABxkYXRhAAAAAQAAAABMYX"
    "ZmNjIuMy4xMDAAAAAIZnJlZQAAA55tZGF0AAACnwYF//+b3EXpvebZSLeWLNgg2SPu73gyNjQgLSBjb3JlIDE2NSAtIEguMjY0"
    "L01QRUctNCBBVkMgY29kZWMgLSBDb3B5bGVmdCAyMDAzLTIwMjUgLSBodHRwOi8vd3d3LnZpZGVvbGFuLm9yZy94MjY0Lmh0bW"
    "wgLSBvcHRpb25zOiBjYWJhYz0xIHJlZj0zIGRlYmxvY2s9MTowOjAgYW5hbHlzZT0weDM6MHgxMTMgbWU9aGV4IHN1Ym1lPTcg"
    "cHN5PTEgcHN5X3JkPTEuMDA6MC4wMCBtaXhlZF9yZWY9MSBtZV9yYW5nZT0xNiBjaHJvbWFfbWU9MSB0cmVsbGlzPTEgOHg4ZG"
    "N0PTEgY3FtPTAgZGVhZHpvbmU9MjEsMTEgZmFzdF9wc2tpcD0xIGNocm9tYV9xcF9vZmZzZXQ9LTIgdGhyZWFkcz0yIGxvb2th"
    "aGVhZF90aHJlYWRzPTEgc2xpY2VkX3RocmVhZHM9MCBucj0wIGRlY2ltYXRlPTEgaW50ZXJsYWNlZD0wIGJsdXJheV9jb21wYX"
    "Q9MCBjb25zdHJhaW5lZF9pbnRyYT0wIGJmcmFtZXM9MyBiX3B5cmFtaWQ9MiBiX2FkYXB0PTEgYl9iaWFzPTAgZGlyZWN0PTEg"
    "d2VpZ2h0Yj0xIG9wZW5fZ29wPTAgd2VpZ2h0cD0yIGtleWludD0yNTAga2V5aW50X21pbj01IHNjZW5lY3V0PTQwIGludHJhX3"
    "JlZnJlc2g9MCByY19sb29rYWhlYWQ9NDAgcmM9Y3JmIG1idHJlZT0xIGNyZj0yMy4wIHFjb21wPTAuNjAgcXBtaW49MCBxcG1h"
    "eD02OSBxcHN0ZXA9NCBpcF9yYXRpbz0xLjQwIGFxPTE6MS4wMACAAAAAKGWIhAAT//7q4/zLK6Vc1/klmWpJM25XU09ISRMIWy"
    "/4H1szQgX7lRkAAAAKQZokbEE//rUr7wAAAAhBnkJ4gh8CxwAAAAgBnmF0Q/8ExAAAAAgBnmNqQ/8ExQAAABBBmmhJqEFomUwI"
    "J//+tSvvAAAACkGehkURLBD/AscAAAAIAZ6ldEP/BMUAAAAIAZ6nakP/BMQAAAAQQZqsSahBbJlMCCP//rUr7wAAAApBnspFFSw"
    "Q/wLHAAAACAGe6XRD/wTEAAAACAGe62pD/wTEAAAAEUGa7kmoQWyZTBRMP//+qZ01AAAACAGfDWpD/wTF"
)


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


@lru_cache(maxsize=8)
def make_solid_png_bytes(width: int = 64, height: int = 64, rgb: tuple[int, int, int] = (220, 30, 30)) -> bytes:
    """Build a valid RGB PNG image of a solid color using pure stdlib."""
    r, g, b = rgb
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    row = bytes([0]) + bytes([r, g, b]) * width
    raw = row * height
    idat = zlib.compress(raw, level=9)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def red_png_base64() -> str:
    return base64.b64encode(make_solid_png_bytes(64, 64, (220, 30, 30))).decode("ascii")


def red_png_data_url() -> str:
    return f"data:image/png;base64,{red_png_base64()}"


def blue_png_base64() -> str:
    return base64.b64encode(make_solid_png_bytes(64, 64, (30, 90, 230))).decode("ascii")


def blue_png_data_url() -> str:
    return f"data:image/png;base64,{blue_png_base64()}"


def red_mp4_bytes() -> bytes:
    return base64.b64decode(_RED_MP4_BASE64)


def red_mp4_base64() -> str:
    return _RED_MP4_BASE64


def red_mp4_data_url() -> str:
    return f"data:video/mp4;base64,{_RED_MP4_BASE64}"


def sample_svg_data_url() -> str:
    svg = '<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"><rect width="32" height="32" fill="red"/></svg>'
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")
