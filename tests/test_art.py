"""Changing someone else's mod without a compiler: pictures in its pck, and the
"change it the way I describe" AI mode.

- pck writer: rebuild a pack with some files swapped, v2 and v3 layouts,
  everything else byte-for-byte the same (packs built by an independent
  writer that follows Godot's PCKPacker).
- .ctex (CompressedTexture2D): read lossless / raw / S3TC, write lossless with
  mipmaps, round trip.
- picture list from .import remaps (incl. GPU variants), raw pngs, stray ctex.
- REST flow on a pck-only Workshop mod in a fake game: open (no decompiler or
  .NET needed), list, preview, replace (fitted to the original size), install
  as a local copy, reset, restore; the Workshop files never change.
- modify mode: in-game names from the pck's localization point at the class,
  the AI picks the rest, edits come back as a proposal (AI faked).

This checks against Godot 4.5's source layout, not against the real game.
"""
import asyncio
import hashlib
import io
import json
import os
import struct
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="sts2art_"))
os.environ["STS2_DATA_DIR"] = str(TMP / "data")
os.environ["STS2_AI_BASE_URL"] = "http://ai.invalid/v1"
os.environ["STS2_AI_MODEL"] = "fake-model"
os.environ["STS2_LOG_DIR"] = str(TMP / "logs")
os.environ["STS2_DOTNET"] = str(TMP / "no-dotnet-here")
for k in ("STS2_GODOT", "STS2_IMAGE_API", "STS2_ILSPYCMD"):
    os.environ.pop(k, None)

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

from app.config import settings  # noqa: E402
from app.importers import pck as P  # noqa: E402
from app.main import app  # noqa: E402
from app.repair import art, fix, workspace  # noqa: E402

c = TestClient(app)


def ok(r):
    assert r.status_code < 300, (r.status_code, r.text[:3000])
    return r.json()


def godot_pck(path: Path, files: dict, version: int = 3, engine=(4, 5, 1)) -> None:
    """Independent writer, line by line after Godot's PCKPacker (alignment 32)."""
    def pad(n, a):
        return (a - n % a) % a
    names = list(files)
    out = bytearray(struct.pack("<IIIIII", 0x43504447, version, *engine, 2))
    fb_pos = len(out); out += struct.pack("<Q", 0)
    if version == 3:
        dir_pos = len(out); out += struct.pack("<Q", 0)
    out += b"\0" * 64
    def entries(offs):
        b = bytearray(struct.pack("<I", len(names)))
        for n, o in zip(names, offs):
            raw = n.encode() if version == 2 else n.removeprefix("res://").encode()
            b += struct.pack("<I", len(raw) + pad(len(raw), 4)) + raw + b"\0" * pad(len(raw), 4)
            b += struct.pack("<QQ", o, len(files[n])) + hashlib.md5(files[n]).digest() + struct.pack("<I", 0)
        return bytes(b)
    if version == 2:   # directory first; size it, then files
        probe = entries([0] * len(names))
        base = len(out) + len(probe); base += pad(base, 32)
        offs, pos = [], 0
        for n in names:
            offs.append(pos); pos += len(files[n]) + pad(len(files[n]), 32)
        out += entries(offs); out += b"\0" * (base - len(out))
        struct.pack_into("<Q", out, fb_pos, base)
        for n in names:
            out += files[n] + b"\0" * pad(len(files[n]), 32)
    else:
        out += b"\0" * pad(len(out), 32)
        base = len(out); struct.pack_into("<Q", out, fb_pos, base)
        offs = []
        for n in names:
            offs.append(len(out) - base); out += files[n] + b"\0" * pad(len(out) + len(files[n]), 32)
        out += b"\0" * pad(len(out), 32)
        struct.pack_into("<Q", out, dir_pos, len(out))
        out += entries(offs)
    path.write_bytes(bytes(out))


def solid(size, color):
    return Image.new("RGBA", size, color)


def import_text(src: str, ctex: list[str], vram=False) -> bytes:
    lines = ["[remap]", "", 'importer="texture"', 'type="CompressedTexture2D"', 'uid="uid://abc"']
    if vram:
        lines += [f'path.{v}="{p}"' for v, p in zip(("s3tc", "etc2"), ctex)]
    else:
        lines.append(f'path="{ctex[0]}"')
    lines += ['metadata={', f'"vram_texture": {"true" if vram else "false"}', "}"]
    return "\n".join(lines).encode()


def dxt1_red(w, h) -> bytes:
    """DXT1 blocks that are all pure red (color0 = 0xF800, indices 0)."""
    block = struct.pack("<HHI", 0xF800, 0x0000, 0)
    return block * (((w + 3) // 4) * ((h + 3) // 4))


def raw_ctex(w, h, fmt, data, flags=0) -> bytes:
    return b"GST2" + struct.pack("<IIIIi", 1, w, h, flags, -1) + b"\0" * 12 + struct.pack("<IHHII", 0, w, h, 0, fmt) + data


def sample_files():
    card = art.ctex_encode(solid((100, 76), (0, 0, 255, 255)))
    return {
        "res://ArtPack/images/card.png.import": import_text("res://ArtPack/images/card.png",
                                                            ["res://.godot/imported/card.png-0123456789abcdef0123456789abcdef.ctex"]),
        "res://.godot/imported/card.png-0123456789abcdef0123456789abcdef.ctex": card,
        "res://ArtPack/images/relic.png.import": import_text("res://ArtPack/images/relic.png",
                                                             ["res://.godot/imported/relic.png-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.s3tc.ctex",
                                                              "res://.godot/imported/relic.png-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.etc2.ctex"], vram=True),
        "res://.godot/imported/relic.png-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.s3tc.ctex": raw_ctex(8, 8, 17, dxt1_red(8, 8)),
        "res://.godot/imported/relic.png-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.etc2.ctex": raw_ctex(8, 8, 30, b"\0" * 32),
        "res://ArtPack/raw/banner.png": (lambda b: (solid((20, 10), (0, 255, 0, 255)).save(b, "PNG"), b.getvalue())[1])(io.BytesIO()),
        "res://ArtPack/localization/zhs/cards.json": json.dumps({
            "ARTPACK-STEEL_HEART.title": "钢铁之心", "ARTPACK-STEEL_HEART.description": "造成 10 点伤害。",
            "ARTPACK-FEATHER.title": "羽毛", "ARTPACK-FEATHER.description": "获得 {Block} 点格挡。"}, ensure_ascii=False).encode(),
        "res://ArtPack/scene.tscn": b"[gd_scene format=3]\n",
    }


# ------------------------------------------------------------------ tests

def test_pck_rewrite():
    files = sample_files()
    for ver in (2, 3):
        src = TMP / f"v{ver}.pck"
        godot_pck(src, files, ver)
        pk = P.read_pack(src)
        assert pk.version == ver and pk.engine == (4, 5, 1) and len(pk.entries) == len(files)
        for n, data in files.items():
            assert P.read_file(src, pk.by_name()[n]) == data, n
        # nothing replaced -> identical bytes (our writer matches Godot's layout)
        same = TMP / f"v{ver}.same.pck"
        P.write_pack(src, same, {})
        assert same.read_bytes() == src.read_bytes(), f"v{ver} rewrite is not byte-identical"
        dst = TMP / f"v{ver}.new.pck"
        P.write_pack(src, dst, {"res://ArtPack/scene.tscn": b"changed scene, longer than before" * 3})
        nk = P.read_pack(dst)
        assert [e.raw_name for e in nk.entries] == [e.raw_name for e in pk.entries]
        assert nk.version == ver and nk.engine == pk.engine and nk.flags == pk.flags
        for n, data in files.items():
            got = P.read_file(dst, nk.by_name()[n])
            want = b"changed scene, longer than before" * 3 if n.endswith("scene.tscn") else data
            assert got == want, n
            assert nk.by_name()[n].md5 == hashlib.md5(want).digest(), n
        try:
            P.write_pack(src, dst, {"res://nope.txt": b"x"})
            raise AssertionError("unknown file accepted")
        except P.PckError:
            pass
    print("ok test_pck_rewrite")


def test_ctex():
    img = solid((50, 30), (255, 0, 0, 255))
    b = art.ctex_encode(img, {"width": 50, "height": 30, "flags": art.BIT_HAS_MIPMAPS, "mipmap_limit": -1})
    info = art.ctex_info(b)
    assert (info["width"], info["height"], info["data_format"], info["format"], info["mipmaps"]) == (50, 30, 1, 5, 5), info
    assert info["flags"] & art.BIT_HAS_MIPMAPS
    # the PNG level carries Godot's "PNG " prefix (ImageLoaderPNG::lossless_pack_png)
    assert b[56:60] == b"PNG ", b[52:64]
    d = art.ctex_decode(b)
    assert d.size == (50, 30) and d.getpixel((3, 3)) == (255, 0, 0, 255)
    assert art.ctex_decode(raw_ctex(2, 2, 5, bytes([0, 255, 0, 255]) * 4)).getpixel((1, 1)) == (0, 255, 0, 255)
    red = art.ctex_decode(raw_ctex(8, 8, 17, dxt1_red(8, 8)))
    assert red is not None and red.getpixel((4, 4))[:3] == (255, 0, 0), red and red.getpixel((4, 4))
    assert art.ctex_decode(raw_ctex(8, 8, 30, b"\0" * 32)) is None   # ETC2: no preview
    big = art.ctex_encode(solid((10, 10), (1, 2, 3, 255)), info)     # resized to the original size
    assert art.ctex_info(big)["width"] == 50 and art.ctex_decode(big).size == (50, 30)
    f = art.fit_image(solid((200, 100), (9, 9, 9, 255)), (50, 50), "contain")
    assert f.size == (50, 50) and f.getpixel((25, 2))[3] == 0 and f.getpixel((25, 25))[3] == 255
    f = art.fit_image(solid((200, 100), (9, 9, 9, 255)), (50, 50), "cover")
    assert f.size == (50, 50) and f.getpixel((0, 0))[3] == 255
    print("ok test_ctex")


def test_list_images():
    src = TMP / "list.pck"
    files = sample_files()
    files["res://.godot/imported/orphan.png-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb.ctex"] = art.ctex_encode(solid((4, 4), (0, 0, 0, 255)))
    godot_pck(src, files, 3)
    items = {i["id"]: i for i in art.list_images(src)}
    assert set(items) == {"res://ArtPack/images/card.png", "res://ArtPack/images/relic.png", "res://ArtPack/raw/banner.png",
                          "res://.godot/imported/orphan.png-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb.ctex"}, list(items)
    card, relic, banner = items["res://ArtPack/images/card.png"], items["res://ArtPack/images/relic.png"], items["res://ArtPack/raw/banner.png"]
    assert (card["width"], card["height"], card["previewable"]) == (100, 76, True), card
    assert len(relic["targets"]) == 2 and relic["previewable"] and relic["preview_from"].endswith(".s3tc.ctex"), relic
    assert "DXT1" in relic["format"]
    assert banner["kind"] == "raw" and (banner["width"], banner["height"]) == (20, 10)
    assert items["res://.godot/imported/orphan.png-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb.ctex"]["label"] == "orphan.png"
    print("ok test_list_images")


def fake_game():
    lib = TMP / "SteamLibrary"
    game = lib / "steamapps" / "common" / "Slay the Spire 2"
    data = game / "data_sts2_linux_x86_64"
    data.mkdir(parents=True)
    (data / "sts2.dll").write_bytes(b"MZ not a real dll")
    (game / "mods").mkdir()
    mod = lib / "steamapps" / "workshop" / "content" / "2868840" / "888001" / "ArtPack"
    mod.mkdir(parents=True)
    (mod / "ArtPack.json").write_text(json.dumps({"id": "ArtPack", "name": "Art Pack", "author": "someone", "version": "1.0",
                                                  "has_pck": True, "has_dll": False}))
    godot_pck(mod / "ArtPack.pck", sample_files(), 3)
    os.environ["STS2_GAME_DIR"] = str(game)
    return game, mod


def test_art_flow():
    game, mod = fake_game()
    ws_sha = hashlib.sha256((mod / "ArtPack.pck").read_bytes()).hexdigest()
    mods = ok(c.get("/api/repair/mods"))
    m = [x for x in mods if x["id"] == "ArtPack"][0]
    assert m["pck"] and not m["dll"]
    job = ok(c.post("/api/repair/workspaces", json={"mod_id": "ArtPack", "wait": True}))   # no ilspycmd, no .NET
    assert job["status"] == "succeeded", job
    w = ok(c.get("/api/repair/workspaces/ArtPack"))
    assert w["code"] is False and w["files"] == []
    assert c.post("/api/repair/workspaces/ArtPack/build", json={}).status_code == 400
    assert c.post("/api/repair/workspaces/ArtPack/ai-fix", json={"mode": "modify", "instructions": "x"}).status_code == 400

    imgs = ok(c.get("/api/repair/workspaces/ArtPack/images"))
    ids = {i["id"]: i for i in imgs["images"]}
    assert imgs["pck"] == "ArtPack.pck" and len(ids) == 3, ids
    card_v = ids["res://ArtPack/images/card.png"]["v"]
    r = c.get("/api/repair/workspaces/ArtPack/images/preview", params={"id": "res://ArtPack/images/card.png", "max": 50, "v": card_v})
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp", r.headers
    assert "immutable" in r.headers["cache-control"] and Image.open(io.BytesIO(r.content)).size == (50, 38)
    wsd = workspace.ws_dir(settings.data_dir, "ArtPack")
    thumbs = list((wsd / "cache" / "thumbs").glob("*.webp"))
    assert len(thumbs) == 1 and list((wsd / "cache").glob("images-*.json"))
    # served from the cache: no decoding, no listing the pck again
    real_decode, real_list = art.decode_item, art._list_images
    art.decode_item = art._list_images = lambda *a: (_ for _ in ()).throw(AssertionError("not cached"))
    art._LIST_CACHE.clear()   # the disk copy of the list must be enough
    try:
        assert c.get("/api/repair/workspaces/ArtPack/images/preview", params={"id": "res://ArtPack/images/card.png", "max": 50, "v": card_v}).content == r.content
        assert ok(c.get("/api/repair/workspaces/ArtPack/images"))["images"][0]["v"]
    finally:
        art.decode_item, art._list_images = real_decode, real_list
    assert c.get("/api/repair/workspaces/ArtPack/images/preview", params={"id": "res://ArtPack/images/card.png"}).headers["cache-control"] == "no-cache"
    assert c.post("/api/repair/workspaces/ArtPack/install-art").status_code == 409   # nothing changed yet

    # replace the card art with a picture of another size, and the GPU-compressed relic
    up = io.BytesIO(); solid((300, 300), (255, 255, 0, 255)).save(up, "PNG")
    ok(c.post("/api/repair/workspaces/ArtPack/images/replace", data={"id": "res://ArtPack/images/card.png", "fit": "contain"},
              files={"file": ("new.png", up.getvalue(), "image/png")}))
    up2 = io.BytesIO(); solid((16, 16), (0, 255, 255, 255)).save(up2, "PNG")
    ok(c.post("/api/repair/workspaces/ArtPack/images/replace", data={"id": "res://ArtPack/images/relic.png"},
              files={"file": ("r.png", up2.getvalue(), "image/png")}))
    bad = c.post("/api/repair/workspaces/ArtPack/images/replace", data={"id": "res://ArtPack/images/card.png"},
                 files={"file": ("x.png", b"not an image", "image/png")})
    assert bad.status_code == 400
    imgs = ok(c.get("/api/repair/workspaces/ArtPack/images"))
    assert sum(i["replaced"] for i in imgs["images"]) == 2
    new_v = [i for i in imgs["images"] if i["id"] == "res://ArtPack/images/card.png"][0]["v"]
    assert new_v != card_v   # a replaced picture gets a new URL, so the browser fetches it
    th = Image.open(io.BytesIO(c.get("/api/repair/workspaces/ArtPack/images/preview",
                                     params={"id": "res://ArtPack/images/card.png", "max": 50, "v": new_v}).content))
    assert th.getpixel((25, 19))[:3] == (255, 255, 0) and len(list((wsd / "cache" / "thumbs").glob("*.webp"))) == 1
    cur = Image.open(io.BytesIO(c.get("/api/repair/workspaces/ArtPack/images/preview", params={"id": "res://ArtPack/images/card.png"}).content))
    orig = Image.open(io.BytesIO(c.get("/api/repair/workspaces/ArtPack/images/preview", params={"id": "res://ArtPack/images/card.png", "which": "original"}).content))
    assert cur.size == (100, 76) and cur.getpixel((50, 38))[:3] == (255, 255, 0) and cur.getpixel((2, 38))[3] == 0
    assert orig.getpixel((50, 38))[:3] == (0, 0, 255)

    res = ok(c.post("/api/repair/workspaces/ArtPack/install-art"))
    dst = game / "mods" / "ArtPack"
    assert Path(res["installed_to"]) == dst and (dst / "ArtPack.json").exists() and (dst / ".sts2edit-repair.txt").exists()
    pk = P.read_pack(dst / "ArtPack.pck").by_name()
    new_card = art.ctex_decode(P.read_file(dst / "ArtPack.pck", pk["res://.godot/imported/card.png-0123456789abcdef0123456789abcdef.ctex"]))
    assert new_card.size == (100, 76) and new_card.getpixel((50, 38))[:3] == (255, 255, 0)
    for v in ("s3tc", "etc2"):   # every GPU variant gets the lossless replacement
        t = P.read_file(dst / "ArtPack.pck", pk[f"res://.godot/imported/relic.png-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.{v}.ctex"])
        assert art.ctex_info(t)["data_format"] == art.DATA_PNG and art.ctex_decode(t).getpixel((1, 1))[:3] == (0, 255, 255)
    assert P.read_file(dst / "ArtPack.pck", pk["res://ArtPack/scene.tscn"]) == b"[gd_scene format=3]\n"
    assert hashlib.sha256((mod / "ArtPack.pck").read_bytes()).hexdigest() == ws_sha, "Workshop files must not change"
    mods = ok(c.get("/api/repair/mods"))
    loc = [x for x in mods if x["id"] == "ArtPack" and x["source"] == "local"][0]
    assert loc["repaired"] and not [x for x in mods if x["id"] == "ArtPack" and x["source"] == "workshop"][0]["active"]

    # opening it again keeps the replaced pictures
    job = ok(c.post("/api/repair/workspaces", json={"mod_id": "ArtPack", "wait": True}))
    assert job["status"] == "succeeded"
    assert sum(i["replaced"] for i in ok(c.get("/api/repair/workspaces/ArtPack/images"))["images"]) == 2
    ok(c.post("/api/repair/workspaces/ArtPack/images/reset", json={"id": "res://ArtPack/images/relic.png"}))
    assert sum(i["replaced"] for i in ok(c.get("/api/repair/workspaces/ArtPack/images"))["images"]) == 1

    assert ok(c.get("/api/repair/workspaces/ArtPack"))["installed_now"]["state"] == "ours"

    # the author's own fix pasted over our copy; our marker file is left behind
    files = sample_files()
    files["res://ArtPack/scene.tscn"] = b"[gd_scene format=3] author v2\n"
    godot_pck(dst / "ArtPack.pck", files, 3)
    pasted = hashlib.sha256((dst / "ArtPack.pck").read_bytes()).hexdigest()
    loc = [x for x in ok(c.get("/api/repair/mods")) if x["id"] == "ArtPack" and x["source"] == "local"][0]
    assert loc.get("replaced") and not loc["repaired"] and loc["active"] and "別的版本" in loc["note"], loc
    w = ok(c.get("/api/repair/workspaces/ArtPack"))
    assert w["installed_now"]["state"] == "other" and w["installed_now"]["source"] == "local", w["installed_now"]
    r = c.post("/api/repair/workspaces/ArtPack/restore")
    assert r.status_code == 409 and "別的版本" in r.json()["detail"], r.text
    assert hashlib.sha256((dst / "ArtPack.pck").read_bytes()).hexdigest() == pasted, "restore must not delete the pasted copy"
    # open the version the game loads now: the pasted copy, pictures kept, not "installed"
    job = ok(c.post("/api/repair/workspaces", json={"mod_id": "ArtPack", "wait": True}))
    assert job["status"] == "succeeded", job
    w = ok(c.get("/api/repair/workspaces/ArtPack"))
    assert w["mod"]["source"] == "local" and w["installed_to"] == "" and w["installed_now"]["state"] == "original", (w["mod"], w["installed_now"])
    assert sum(i["replaced"] for i in ok(c.get("/api/repair/workspaces/ArtPack/images"))["images"]) == 1
    res = ok(c.post("/api/repair/workspaces/ArtPack/install-art"))
    bks = list((TMP / "data" / "repair" / "ArtPack" / "backups").glob("*/ArtPack.pck"))
    assert any(hashlib.sha256(b.read_bytes()).hexdigest() == pasted for b in bks), "the pasted copy is backed up first"
    pk = P.read_pack(dst / "ArtPack.pck").by_name()
    assert P.read_file(dst / "ArtPack.pck", pk["res://ArtPack/scene.tscn"]).endswith(b"author v2\n")
    loc = [x for x in ok(c.get("/api/repair/mods")) if x["id"] == "ArtPack" and x["source"] == "local"][0]
    assert loc["repaired"] and not loc.get("replaced")

    ok(c.post("/api/repair/workspaces/ArtPack/restore"))   # a local mod: the pasted version goes back
    assert hashlib.sha256((dst / "ArtPack.pck").read_bytes()).hexdigest() == pasted
    assert hashlib.sha256((mod / "ArtPack.pck").read_bytes()).hexdigest() == ws_sha
    print("ok test_art_flow")


def test_is_ours_old_marker():
    base = TMP / "oldmarker"
    folder, ws = base / "mods" / "Old", base / "ws"
    folder.mkdir(parents=True); (ws / "out").mkdir(parents=True)
    (folder / "Old.json").write_text(json.dumps({"id": "Old", "has_dll": True}))
    (folder / "Old.dll").write_bytes(b"fixed build")
    orig = hashlib.sha256(b"broken original").hexdigest()
    (folder / ".sts2edit-repair.txt").write_text(json.dumps({"source": "workshop", "original_sha256": orig}))
    (ws / "state.json").write_text(json.dumps({"dll_name": "Old.dll"}))
    assert workspace.is_ours(folder) is None                    # nothing to compare with
    (ws / "out" / "Old.dll").write_bytes(b"fixed build")
    assert workspace.is_ours(folder, ws) is True
    (folder / "Old.dll").write_bytes(b"author v2")
    assert workspace.is_ours(folder, ws) is False
    (folder / "Old.dll").write_bytes(b"broken original")
    assert workspace.is_ours(folder) is False                   # the unfixed original
    print("ok test_is_ours_old_marker")


def test_modify_mode():
    d = workspace.ws_dir(TMP / "data", "SteelMod")
    src = d / "src" / "SteelMod"
    src.mkdir(parents=True)
    (d / "original").mkdir()
    godot_pck(d / "original" / "SteelMod.pck", {
        "res://SteelMod/localization/zhs/cards.json": json.dumps({
            "STEELMOD-STEEL_HEART.title": "钢铁之心", "STEELMOD-STEEL_HEART.description": "造成 10 点伤害。",
            "STEELMOD-FEATHER.title": "羽毛"}, ensure_ascii=False).encode()}, 3)
    files = {
        "SteelHeart.cs": "namespace SteelMod { public class SteelHeart : CardModel {\n public SteelHeart() { BaseDamage = 10; }\n"
                         " protected override void OnUpgrade() { BaseDamage += 4; } } }\n",
        "Feather.cs": "namespace SteelMod { public class Feather : CardModel { public Feather() { BaseBlock = 5; } } }\n",
        "Entry.cs": "namespace SteelMod { public static class Entry { public static void Init() { } } }\n",
        "Powers/Rage.cs": "namespace SteelMod { public class RagePower : PowerModel { public int Amount = 3; } }\n",
    }
    for rel, t in files.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text(t)
    workspace.save_state(d, {"id": "SteelMod", "mod": {"id": "SteelMod", "name": "Steel Mod", "pck": "/x/SteelMod.pck"},
                             "code": True, "history": [], "last_build": {}, "references": []})
    st = workspace.load_state(d)
    hits = fix.loc_hits(d / "original" / "SteelMod.pck", "钢铁之心太强了，伤害改成 6")
    assert [h["key"] for h in hits] == ["STEELMOD-STEEL_HEART.title"], hits
    assert "STEELMOD-STEEL_HEART.description" in hits[0]["related"]
    from app.repair import analyze
    idx = analyze.SourceIndex(d / "src")
    assert fix.files_for_hits(idx, hits) == ["SteelMod/SteelHeart.cs"]
    assert fix.keyword_files(idx, "make RagePower weaker")[0] == "SteelMod/Powers/Rage.cs"
    assert any("SteelHeart : CardModel" in line for line in fix.outline(idx))

    calls = []

    async def fake_chat(messages, schema, schema_name="", **kw):
        calls.append((schema_name, messages))
        prompt = messages[1]["content"]
        if schema_name == "pick_files":
            assert "SteelMod/SteelHeart.cs" in prompt and "钢铁之心" in prompt
            return {"files": ["SteelMod/Entry.cs", "nope.cs"], "reason": "入口也看一下"}
        assert messages[0]["content"] == fix.CHANGE_SYSTEM
        assert "钢铁之心太强了" in prompt and "造成 10 点伤害" in prompt and "BaseDamage = 10" in prompt
        return {"summary": "把鋼鐵之心的傷害改成 6", "edits": [
            {"file": "SteelMod/SteelHeart.cs", "find": "BaseDamage = 10;", "replace": "BaseDamage = 6;", "reason": "調弱"}],
            "unresolved": ["卡片說明寫死了 10，遊戲裡的說明還會顯示 10（STEELMOD-STEEL_HEART.description）"]}

    fix.chat_json = fake_chat
    prop = asyncio.run(fix.propose_change(d, "钢铁之心太强了，伤害改成 6"))
    assert prop["mode"] == "modify" and prop["files"][:2] == ["SteelMod/SteelHeart.cs", "SteelMod/Entry.cs"], prop["files"]
    assert "nope.cs" not in prop["files"] and prop["matched"][0]["text"] == "钢铁之心"
    assert [x[0] for x in calls] == ["pick_files", "mod_fix"]
    assert len(prop["edits"]) == 1 and not prop["edits"][0]["error"] and "+ public SteelHeart() { BaseDamage = 6; }" in prop["edits"][0]["diff"]
    r = fix.apply_proposal(d, prop["id"], [0])
    assert r["applied"] == 1 and "BaseDamage = 6;" in (src / "SteelHeart.cs").read_text()
    # the file the user has open comes first; if the AI can't pick, keywords do
    from app.ai.client import AIError

    async def down(*a, **kw):
        raise AIError("連不到")
    fix.chat_json = down
    files2, note = asyncio.run(fix.pick_files(st, idx, "weaker", [], ["SteelMod/Feather.cs"]))
    assert files2 == ["SteelMod/Feather.cs"] and "失敗" in note, (files2, note)
    files3, _ = asyncio.run(fix.pick_files(st, idx, "RagePower Amount", [], []))
    assert files3 == ["SteelMod/Powers/Rage.cs"], files3
    print("ok test_modify_mode")


if __name__ == "__main__":
    test_pck_rewrite()
    test_ctex()
    test_list_images()
    test_art_flow()
    test_is_ours_old_marker()
    test_modify_mode()
    print("ALL OK")
