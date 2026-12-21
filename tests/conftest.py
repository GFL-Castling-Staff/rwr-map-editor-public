"""Helpers for synthetic PNG fixtures."""

from pathlib import Path


def insert_png_chunk(path: Path, chunk_type: bytes, payload: bytes) -> Path:
    """往 PNG 的 IHDR 之后插入一个块。"""
    import struct
    import zlib

    raw = bytearray(path.read_bytes())
    chunk = struct.pack(">I", len(payload)) + chunk_type + payload
    chunk += struct.pack(">I", zlib.crc32(chunk_type + payload) & 0xFFFFFFFF)
    insert_at = 8 + 8 + 13 + 4  # 签名 + IHDR 头 + IHDR 数据 + CRC
    raw[insert_at:insert_at] = chunk
    path.write_bytes(bytes(raw))
    return path


def add_gama(path: Path, gamma: float = 1 / 2.2) -> Path:
    """给 PNG 加 gAMA 块。"""
    import struct

    return insert_png_chunk(path, b"gAMA", struct.pack(">I", round(gamma * 100000)))
