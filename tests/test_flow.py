"""End-to-end check with the offline mock model:
create -> upload image -> AI create event -> edit -> export -> re-import ->
AI modify -> export source mod -> import as foreign source -> add event B."""
import io
import json
import os
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["STS2_DATA_DIR"] = tempfile.mkdtemp(prefix="sts2test_")
os.environ["STS2_AI_BASE_URL"] = "mock"

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

from app.main import app  # noqa: E402

c = TestClient(app)


def png() -> bytes:
    im = Image.new("RGB", (640, 480))
    for x in range(640):
        for y in range(0, 480, 4):
            im.putpixel((x, y), (x % 256, y % 256, 120))
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


def ok(r):
    assert r.status_code < 300, (r.status_code, r.text[:800])
    return r


r = ok(c.post("/api/projects", json={"manifest": {"id": "BoshEvents", "name": "Bosh Events", "author": "Bosh"}}))
key = r.json()["key"]
names = ok(c.post(f"/api/projects/{key}/assets", files=[("files", ("a.png", png(), "image/png"))])).json()["assets"]
g = ok(c.post(f"/api/projects/{key}/generate", json={"text": "一座會說話的神龕", "images": names})).json()
ev = g["event"]
print("created event", ev["id"], "cards", [x["id"] for x in g["cards"]], "relics", [x["id"] for x in g["relics"]])
assert ev["portrait"] and g["cards"][0]["art"] and g["relics"][0]["icon"]

# manual edit through the API: change a title, add an option
ev["title"]["zht"] = "改過的神龕"
ev["pages"][0]["options"].append({"id": "PRAY", "title": {"eng": "Pray", "zht": "祈禱"},
                                  "description": {"eng": "Heal 10 HP.", "zht": "回復 10 點生命。"},
                                  "effects": [{"type": "heal", "amount": 10}],
                                  "next": {"type": "finish", "page": "LEFT"}})
ok(c.put(f"/api/projects/{key}/events/{ev['id']}", json=ev))
code = ok(c.get(f"/api/projects/{key}/events/{ev['id']}/code")).text
assert "private async Task Pray()" in code and "SetEventFinished" in code, code
print(code[:1200])
print(ok(c.get(f"/api/projects/{key}/cards/{g['cards'][0]['id']}/code")).text)
print(ok(c.get(f"/api/projects/{key}/relics/{g['relics'][0]['id']}/code")).text)

# export, then re-import the exported zip (lossless round trip)
z = ok(c.post(f"/api/projects/{key}/export")).content
zf = zipfile.ZipFile(io.BytesIO(z))
files = zf.namelist()
print(len(files), "files exported, e.g.", [f for f in files if "localization" in f])
evj = json.loads(zf.read("BoshEvents/BoshEvents/localization/zht/events.json"))
assert any(v == "改過的神龕" for v in evj.values()), evj
imp = ok(c.post("/api/projects/import", files={"file": ("m.zip", z, "application/zip")})).json()
key2 = imp["key"]
print("re-import:", imp["report"], imp["import_kind"])
assert len(imp["project"]["events"]) == 1 and imp["project"]["events"][0]["managed"]

# AI-modify event A in the re-imported project, and add event B
m = ok(c.post(f"/api/projects/{key2}/generate", json={"text": "讓選項更危險", "event_id": ev["id"]})).json()
assert m["event"]["id"] == ev["id"]
b = ok(c.post(f"/api/projects/{key2}/generate", json={"text": "另一個事件：迷路的商人"})).json()
p2 = ok(c.get(f"/api/projects/{key2}")).json()["project"]
print("after modify+add:", [e["id"] for e in p2["events"]], [x["id"] for x in p2["cards"]])
assert len(p2["events"]) == 2

# foreign source import: strip the editor sidecar so it looks like a hand-written mod
tmp = Path(tempfile.mkdtemp())
zf.extractall(tmp)
shutil.rmtree(tmp / "BoshEvents" / "sts2edit")
src = tmp / "BoshEvents"
imp3 = ok(c.post("/api/projects/import", params={"path": str(src)})).json()
key3 = imp3["key"]
p3 = imp3["project"]
print("foreign import:", imp3["report"])
fe = p3["events"][0]
assert not fe["managed"] and fe["pages"] and fe["title"].get("zht") == "改過的神龕", fe
fe["title"]["zht"] = "外來事件改名"
ok(c.put(f"/api/projects/{key3}/events/{fe['id']}", json=fe))
ok(c.post(f"/api/projects/{key3}/generate", json={"text": "event B"}))
z3 = zipfile.ZipFile(io.BytesIO(ok(c.post(f"/api/projects/{key3}/export")).content))
names3 = z3.namelist()
assert f"BoshEvents/{fe['source_file']}" in names3  # original code kept
ev3 = json.loads(z3.read("BoshEvents/BoshEvents/localization/zht/events.json"))
assert "外來事件改名" in ev3.values()
print("issues:", ok(c.get(f"/api/projects/{key3}/validate")).json()[:6])
print("ALL OK")
