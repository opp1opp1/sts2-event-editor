"""Minimal Godot 4 .pck reader (pack format v2 and v3), used to read the
localization JSON inside an already-built mod. Experimental: written from the
public Godot source layout, not tested against a real StS2 mod pck yet.
Encrypted packs are not supported.
"""
from __future__ import annotations

import struct
from pathlib import Path

MAGIC = 0x43504447  # "GDPC"
FLAG_DIR_ENCRYPTED = 1


def _u32(b: bytes, o: int) -> tuple[int, int]:
    return struct.unpack_from("<I", b, o)[0], o + 4


def _u64(b: bytes, o: int) -> tuple[int, int]:
    return struct.unpack_from("<Q", b, o)[0], o + 8


def list_files(path: Path) -> dict[str, tuple[int, int]]:
    """Return {res_path: (absolute_offset, size)}."""
    data = path.read_bytes()
    start = data.find(b"GDPC")
    if start < 0:
        raise ValueError("not a Godot pck")
    o = start + 4
    version, o = _u32(data, o)
    _maj, o = _u32(data, o)
    _min, o = _u32(data, o)
    _pat, o = _u32(data, o)
    if version < 2:
        raise ValueError(f"pck format v{version} (Godot 3) not supported")
    flags, o = _u32(data, o)
    file_base, o = _u64(data, o)
    dir_offset = None
    if version >= 3:
        dir_offset, o = _u64(data, o)
    o += 16 * 4  # reserved
    if flags & FLAG_DIR_ENCRYPTED:
        raise ValueError("encrypted pck not supported")
    if flags & 2:  # relative file base
        file_base += start
    if dir_offset is not None:
        o = start + dir_offset
    count, o = _u32(data, o)
    files: dict[str, tuple[int, int]] = {}
    for _ in range(count):
        ln, o = _u32(data, o)
        name = data[o:o + ln].rstrip(b"\0").decode("utf-8", "replace")
        o += ln
        off, o = _u64(data, o)
        size, o = _u64(data, o)
        o += 16  # md5
        o += 4   # per-file flags (v2+)
        if not name.startswith("res://"):
            name = "res://" + name
        files[name] = (file_base + off, size)
    return files


def read_file(path: Path, entry: tuple[int, int]) -> bytes:
    off, size = entry
    with path.open("rb") as f:
        f.seek(off)
        return f.read(size)
