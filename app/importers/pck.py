"""Godot 4 .pck reader and writer (pack format v2 and v3).

Layout follows Godot's core/io/pck_packer.cpp and file_access_pack.cpp
(4.5-stable): header "GDPC", format version, engine major/minor/patch, pack
flags, files base, (v3: directory offset), 16 reserved u32; then for each file
a padded path, offset (relative to the files base), size, md5 and flags.
v2 puts the directory right after the header, v3 after the file data.

Used to read the localization JSON inside a built mod and, for the mod
workshop, to rebuild a mod's pck with some files replaced (new pictures).
Encrypted packs and sparse bundles are refused. Checked against Godot's source
and synthetic packs, not against a real StS2 mod pck yet.
"""
from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass, field
from pathlib import Path

MAGIC = 0x43504447  # "GDPC"
FLAG_DIR_ENCRYPTED = 1
FLAG_REL_FILEBASE = 2
FLAG_SPARSE_BUNDLE = 4
FILE_ENCRYPTED = 1
FILE_REMOVAL = 2
ALIGN = 32


class PckError(ValueError):
    pass


@dataclass
class Entry:
    raw_name: bytes          # as stored (v3 has no "res://", v2 usually has)
    name: str                # always "res://..."
    offset: int              # absolute offset in the pck file
    size: int
    md5: bytes
    flags: int


@dataclass
class Pack:
    start: int
    version: int
    engine: tuple[int, int, int]
    flags: int
    entries: list[Entry] = field(default_factory=list)

    def by_name(self) -> dict[str, Entry]:
        return {e.name: e for e in self.entries if not e.flags & FILE_REMOVAL}


def _norm_name(raw: bytes) -> str:
    name = raw.rstrip(b"\0").decode("utf-8", "replace")
    return name if name.startswith("res://") else "res://" + name


class _FileView:
    """Just enough of bytes (find / unpack_from / slicing) over an open file,
    so the directory can be read without loading the whole pck."""
    def __init__(self, f):
        self.f = f

    def unpack_from(self, fmt: str, o: int):
        n = struct.calcsize(fmt)
        self.f.seek(o)
        b = self.f.read(n)
        if len(b) < n:
            raise PckError("pck is truncated")
        return struct.unpack(fmt, b)

    def read(self, o: int, n: int) -> bytes:
        self.f.seek(o)
        return self.f.read(n)


class _BytesView:
    def __init__(self, data: bytes):
        self.data = data

    def unpack_from(self, fmt: str, o: int):
        try:
            return struct.unpack_from(fmt, self.data, o)
        except struct.error:
            raise PckError("pck is truncated") from None

    def read(self, o: int, n: int) -> bytes:
        return self.data[o:o + n]


_PACK_CACHE: dict[tuple, Pack] = {}


def read_pack(path: Path) -> Pack:
    """The pck's header and directory. Cached per file (path, mtime, size);
    treat the result as read-only."""
    st = path.stat()
    key = (str(Path(path).resolve()), st.st_mtime_ns, st.st_size, st.st_ino)
    hit = _PACK_CACHE.get(key)
    if hit is not None:
        return hit
    with path.open("rb") as f:
        if f.read(4) == b"GDPC":   # a standalone pck: read only the directory
            pack = _parse(_FileView(f), 0)
        else:                      # embedded in an executable: find it
            data = path.read_bytes()
            start = data.find(b"GDPC")
            if start < 0:
                raise PckError("not a Godot pck")
            pack = _parse(_BytesView(data), start)
    if len(_PACK_CACHE) > 64:
        _PACK_CACHE.clear()
    _PACK_CACHE[key] = pack
    return pack


def _parse(v, start: int) -> Pack:
    o = start + 4
    version, maj, mnr, pat, flags = v.unpack_from("<IIIII", o)
    o += 20
    if version < 2:
        raise PckError(f"pck format v{version} (Godot 3) not supported")
    if version > 3:
        raise PckError(f"pck format v{version} is newer than this tool knows")
    if flags & FLAG_DIR_ENCRYPTED:
        raise PckError("encrypted pck not supported")
    if flags & FLAG_SPARSE_BUNDLE:
        raise PckError("sparse-bundle pck not supported")
    file_base = v.unpack_from("<Q", o)[0]
    o += 8
    if version == 3 or flags & FLAG_REL_FILEBASE:
        file_base += start
    if version == 3:
        o = start + v.unpack_from("<Q", o)[0]
    else:
        o += 16 * 4
    count = v.unpack_from("<I", o)[0]
    o += 4
    pack = Pack(start, version, (maj, mnr, pat), flags)
    for _ in range(count):
        ln = v.unpack_from("<I", o)[0]
        o += 4
        raw = v.read(o, ln)
        o += ln
        off, size = v.unpack_from("<QQ", o)
        o += 16
        md5 = v.read(o, 16)
        o += 16
        fl = v.unpack_from("<I", o)[0]
        o += 4
        pack.entries.append(Entry(raw.rstrip(b"\0"), _norm_name(raw), file_base + off, size, md5, fl))
    return pack


def list_files(path: Path) -> dict[str, tuple[int, int]]:
    """Return {res_path: (absolute_offset, size)} (removal markers left out)."""
    return {n: (e.offset, e.size) for n, e in read_pack(path).by_name().items()}


def read_file(path: Path, entry) -> bytes:
    off, size = (entry.offset, entry.size) if isinstance(entry, Entry) else entry
    with path.open("rb") as f:
        f.seek(off)
        return f.read(size)


def _pad(n: int, align: int) -> int:
    return (align - n % align) % align


def write_pack(src: Path, dst: Path, replace: dict[str, bytes]) -> dict:
    """Copy `src` to `dst` with the files named in `replace` (res:// paths)
    swapped for new bytes. Keeps the format version, engine version, flags,
    file order and paths exactly as they were. Returns a short summary."""
    pack = read_pack(src)
    if any(e.flags & FILE_ENCRYPTED for e in pack.entries):
        raise PckError("pck has encrypted files; not supported")
    names = set(pack.by_name())
    unknown = [n for n in replace if n not in names]
    if unknown:
        raise PckError("not in the pck: " + ", ".join(unknown))
    blobs: list[bytes] = []
    with src.open("rb") as f:
        for e in pack.entries:
            if e.flags & FILE_REMOVAL:
                blobs.append(b"")
            elif e.name in replace:
                blobs.append(replace[e.name])
            else:
                f.seek(e.offset)
                blobs.append(f.read(e.size))

    md5s = [hashlib.md5(b).digest() if (e.name in replace and not e.flags & FILE_REMOVAL) else e.md5
            for e, b in zip(pack.entries, blobs)]
    out = _assemble(pack, blobs, md5s)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".tmp")
    tmp.write_bytes(out)
    tmp.replace(dst)
    return {"files": len(pack.entries), "replaced": len(replace), "version": pack.version, "size": len(out)}


def _assemble(pack: Pack, blobs: list[bytes], md5s: list[bytes]) -> bytes:
    def directory(offsets: list[int]) -> bytes:
        out = [struct.pack("<I", len(pack.entries))]
        for e, off, blob, md5 in zip(pack.entries, offsets, blobs, md5s):
            raw, pad = e.raw_name, _pad(len(e.raw_name), 4)
            size = e.size if e.flags & FILE_REMOVAL else len(blob)
            out.append(struct.pack("<I", len(raw) + pad) + raw + b"\0" * pad
                       + struct.pack("<QQ", off, size) + md5 + struct.pack("<I", e.flags))
        return b"".join(out)

    head_len = 4 * 6 + 8 + (8 if pack.version == 3 else 0) + 16 * 4
    flags = pack.flags | (FLAG_REL_FILEBASE if pack.version == 3 else 0)
    offsets, pos = [], 0
    for b in blobs:
        offsets.append(pos)
        pos += len(b) + _pad(len(b), ALIGN)
    body = b"".join(b + b"\0" * _pad(len(b), ALIGN) for b in blobs)
    common = struct.pack("<IIIIII", MAGIC, pack.version, *pack.engine, flags)
    if pack.version == 3:
        file_base = head_len + _pad(head_len, ALIGN)
        dir_offset = file_base + len(body)
        head = common + struct.pack("<QQ", file_base, dir_offset) + b"\0" * 64
        return head + b"\0" * (file_base - head_len) + body + directory(offsets)
    dir_bytes = directory(offsets)
    file_base = head_len + len(dir_bytes)
    file_base += _pad(file_base, ALIGN)
    head = common + struct.pack("<Q", file_base) + b"\0" * 64
    return head + dir_bytes + b"\0" * (file_base - head_len - len(dir_bytes)) + body


def make_pack(dst: Path, files: dict[str, bytes], version: int = 3, engine: tuple[int, int, int] = (4, 5, 1)) -> None:
    """A new pck from {res_path: bytes} (used by tests and examples)."""
    pack = Pack(0, version, engine, FLAG_REL_FILEBASE)
    for name in files:
        raw = name.encode() if version == 2 else name.removeprefix("res://").encode()
        pack.entries.append(Entry(raw, name if name.startswith("res://") else "res://" + name, 0, 0, b"", 0))
    blobs = list(files.values())
    dst.write_bytes(_assemble(pack, blobs, [hashlib.md5(b).digest() for b in blobs]))
