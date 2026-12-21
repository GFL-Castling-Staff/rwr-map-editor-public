"""PNG 元数据读取——只读文件头与块表，不解码像素。"""

from __future__ import annotations

import os
import struct
from dataclasses import dataclass, field
from pathlib import Path

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

#: PNG 色彩类型编号 → 人话
COLOR_TYPES = {
    0: "灰度",
    2: "RGB",
    3: "调色板",
    4: "灰度+alpha",
    6: "RGBA",
}


class PngError(ValueError):
    """不是合法 PNG，或文件损坏。"""


@dataclass(frozen=True)
class PngMeta:
    """一张 PNG 的结构信息。"""

    path: Path
    width: int
    height: int
    bit_depth: int
    color_type: int
    interlace: int
    #: 按出现顺序的块类型（含重复），如 ['IHDR', 'gAMA', 'IDAT', 'IEND']
    chunks: tuple[str, ...] = ()
    #: gAMA 块里的 gamma 值（原始整数 ÷ 100000），无该块则为 None
    gamma: float | None = None
    file_size: int = 0

    @property
    def size(self) -> tuple[int, int]:
        return (self.width, self.height)

    @property
    def color_type_name(self) -> str:
        return COLOR_TYPES.get(self.color_type, f"未知({self.color_type})")

    @property
    def is_grayscale(self) -> bool:
        return self.color_type in (0, 4)

    @property
    def channels(self) -> int:
        return {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(self.color_type, 1)

    def has_chunk(self, name: str) -> bool:
        return name in self.chunks

    @property
    def has_gama(self) -> bool:

        return self.has_chunk("gAMA")

    @property
    def has_iccp(self) -> bool:

        return self.has_chunk("iCCP")

    def describe(self) -> str:
        bits = f"{self.bit_depth}bit×{self.channels}"
        extra = "".join(
            f" +{c}" for c in ("gAMA", "iCCP", "sRGB", "tRNS") if self.has_chunk(c)
        )
        return f"{self.width}×{self.height} {self.color_type_name} {bits}{extra}"


@dataclass
class _Reader:
    data: bytes
    pos: int = 0


def read_png_meta(path: str | os.PathLike[str]) -> PngMeta:
    """读取 PNG 元数据。非 PNG 或损坏时抛 :class:`PngError`。"""
    p = Path(path)
    with p.open("rb") as fh:
        signature = fh.read(8)
        if signature != PNG_SIGNATURE:
            raise PngError(f"{p.name} 不是 PNG（文件头不匹配）")

        header = fh.read(8)
        if len(header) < 8:
            raise PngError(f"{p.name} 在 IHDR 之前就结束了")
        length, ctype = struct.unpack(">I4s", header)
        if ctype != b"IHDR" or length != 13:
            raise PngError(f"{p.name} 的第一个块不是合法 IHDR")
        ihdr = fh.read(13)
        fh.read(4)  # CRC
        width, height, bit_depth, color_type, _, _, interlace = struct.unpack(
            ">IIBBBBB", ihdr
        )

        chunks: list[str] = ["IHDR"]
        gamma: float | None = None
        while True:
            head = fh.read(8)
            if len(head) < 8:
                break
            length, raw_type = struct.unpack(">I4s", head)
            name = raw_type.decode("ascii", "replace")
            chunks.append(name)
            if name == "gAMA" and length == 4:
                gamma = struct.unpack(">I", fh.read(4))[0] / 100000
                fh.seek(4, os.SEEK_CUR)  # CRC
            else:
                fh.seek(length + 4, os.SEEK_CUR)
            if name == "IEND":
                break

    return PngMeta(
        path=p,
        width=width,
        height=height,
        bit_depth=bit_depth,
        color_type=color_type,
        interlace=interlace,
        chunks=tuple(chunks),
        gamma=gamma,
        file_size=p.stat().st_size,
    )
