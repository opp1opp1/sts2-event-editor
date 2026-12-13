"""Built-mod import via a synthetic Godot 4 pck (v2 and v3 layouts).
This checks our reader against our understanding of the format, not against
a real StS2 mod; treat built-mod import as experimental until it is."""
import json
import struct
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.importers import import_path  # noqa: E402


def make_pck(path: Path, files: dict[str, bytes], version: int) -> None:
    names = list(files)
    def entry(name, off, size):
        b = name.encode()
        pad = (4 - len(b) % 4) % 4
        return struct.pack("<I", len(b) + pad) + b + b"\0" * pad + struct.pack("<QQ", off, size) + b"\0" * 16 + struct.pack("<I", 0)
    # first pass to size the directory
    dir_bytes = struct.pack("<I", len(names)) + b"".join(entry(n, 0, 0) for n in names)
    header_len = 4 * 6 + 8 + (8 if version >= 3 else 0) + 64
    blob, offs = b"", []
    for n in names:
        offs.append(len(blob)); blob += files[n]
    if version >= 3:
        file_base = header_len
        dir_offset = header_len + len(blob)
        head = struct.pack("<IIIIII", 0x43504447, version, 4, 5, 1, 0) + struct.pack("<QQ", file_base, dir_offset) + b"\0" * 64
        dir_bytes = struct.pack("<I", len(names)) + b"".join(entry(n, o, len(files[n])) for n, o in zip(names, offs))
        path.write_bytes(head + blob + dir_bytes)
    else:
        file_base = header_len + len(dir_bytes)
        head = struct.pack("<IIIIII", 0x43504447, version, 4, 3, 0, 0) + struct.pack("<Q", file_base) + b"\0" * 64
        dir_bytes = struct.pack("<I", len(names)) + b"".join(entry(n, o, len(files[n])) for n, o in zip(names, offs))
        path.write_bytes(head + dir_bytes + blob)


loc = {"MODA-OLD_WELL.title": "Old Well", "MODA-OLD_WELL.pages.INITIAL.description": "A dry well.",
       "MODA-OLD_WELL.pages.INITIAL.options.DROP_COIN.title": "Drop a coin",
       "MODA-OLD_WELL.pages.INITIAL.options.DROP_COIN.description": "Lose 10 Gold.",
       "MODA-OLD_WELL.pages.DONE.description": "Nothing."}
for ver, prefix in ((2, "res://"), (3, "")):
    d = Path(tempfile.mkdtemp()) / "ModA"
    d.mkdir()
    (d / "ModA.json").write_text(json.dumps({"id": "ModA", "name": "Mod A", "has_pck": True, "has_dll": True}))
    make_pck(d / "ModA.pck", {f"{prefix}ModA/localization/eng/events.json": json.dumps(loc).encode(),
                              f"{prefix}ModA/images/x.png": b"\x89PNG"}, ver)
    r = import_path(d)
    ev = r.project.events[0]
    assert r.kind == "built" and r.project.manifest.id == "ModAAddon" and "ModA" in r.project.manifest.dependencies
    assert ev.loc_key == "MODA-OLD_WELL" and ev.title["eng"] == "Old Well", ev
    assert ev.pages[0].options[0].id == "DROP_COIN"
    print(f"pck v{ver}: ok ->", ev.id, r.report)
    # the directory is cached per file and re-read when the file changes;
    # a pck embedded after other bytes (as in an exported exe) is still found
    from app.importers import pck as P
    pk = d / "ModA.pck"
    a1 = P.read_pack(pk)
    assert P.read_pack(pk) is a1 and P.read_file(pk, a1.by_name()["res://ModA/images/x.png"]) == b"\x89PNG"
    P.write_pack(pk, pk, {"res://ModA/images/x.png": b"\x89PNG-new"})
    a2 = P.read_pack(pk)
    assert a2 is not a1 and P.read_file(pk, a2.by_name()["res://ModA/images/x.png"]) == b"\x89PNG-new"
    if ver == 2:   # v2 offsets are absolute unless flagged relative; v3 always relative, so only test v3 embedding
        continue
    emb = d / "game.exe"
    emb.write_bytes(b"MZ" + b"\0" * 1000 + pk.read_bytes())
    e = P.read_pack(emb)
    assert e.start == 1002 and P.read_file(emb, e.by_name()["res://ModA/images/x.png"]) == b"\x89PNG-new"
print("ALL OK")
