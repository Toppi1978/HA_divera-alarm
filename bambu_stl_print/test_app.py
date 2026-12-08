"""Self-check without OrcaSlicer, printer or Home Assistant: python3 test_app.py"""
import json
import os
import tempfile
import threading
import time
import types
import urllib.error
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path

tmp = Path(tempfile.mkdtemp())
os.environ["ORCA_DIR"] = str(tmp / "orca")
import app  # noqa: E402

bbl = tmp / "orca/resources/profiles/BBL"
P = "Bambu Lab A1 0.4 nozzle"
profiles = {
    "machine/base.json": {"name": "fdm_machine_common", "type": "machine", "nozzle": "0.4"},
    "machine/a1.json": {"name": P, "inherits": "fdm_machine_common", "type": "machine", "instantiation": "true"},
    "process/base.json": {"name": "fdm_process_common", "type": "process", "compatible_printers": [P], "sparse_infill_density": "15%"},
    "process/std.json": {"name": "0.20mm Standard @BBL A1", "inherits": "fdm_process_common", "type": "process", "instantiation": "true"},
    "process/x1.json": {"name": "0.20mm Standard @BBL X1C", "type": "process", "instantiation": "true", "compatible_printers": ["X1C"]},
    "filament/pla.json": {"name": "Bambu PLA Basic @BBL A1", "type": "filament", "instantiation": "true", "compatible_printers": [P]},
}
for rel, d in profiles.items():
    (bbl / rel).parent.mkdir(parents=True, exist_ok=True)
    (bbl / rel).write_text(json.dumps(d))

raw, resolve = app.load_profiles(bbl)
assert resolve(P) == {"name": P, "type": "machine", "nozzle": "0.4", "instantiation": "true"}
assert app.choices(raw, resolve, "process", P) == ["0.20mm Standard @BBL A1"]
assert app.choices(raw, resolve, "filament", P) == ["Bambu PLA Basic @BBL A1"]

# fake slicer: checks the overrides it was given and writes a sliced file
fake = tmp / "orca/AppRun"
fake.write_text("""#!/usr/bin/env python3
import json, sys, zipfile, pathlib
a = sys.argv
out = pathlib.Path(a[a.index('--outputdir') + 1]) / a[a.index('--export-3mf') + 1]
proc = json.load(open(a[a.index('--load-settings') + 1].split(';')[1]))
assert proc['sparse_infill_density'] == '30%' and proc['enable_support'] == '1', proc
assert a[a.index('--curr-bed-type') + 1] == 'Textured PEI Plate'
assert 'G92 E0' in json.load(open(a[a.index('--load-settings') + 1].split(';')[0]))['before_layer_change_gcode']
with zipfile.ZipFile(out, 'w') as z:
    models = [x for x in a if x.endswith('.stl')]
    plates = '<plate>' * (1 if len(models) <= 20 else 2)
    z.writestr('Metadata/plate_1.gcode', 'M140 S0\\nM190 S' + __import__('os').environ.get('BED', '65') + '\\n')
    z.writestr('Metadata/slice_info.config', plates + '<metadata key="prediction" value="3720"/><metadata key="weight" value="12.5"/>')
""")
fake.chmod(0o755)
xvfb = tmp / "bin/xvfb-run"
xvfb.parent.mkdir()
xvfb.write_text('#!/bin/sh\nshift\nexec "$@"\n')
xvfb.chmod(0o755)
os.environ["PATH"] = f"{xvfb.parent}:{os.environ['PATH']}"

calls = []
app.upload = lambda ip, code, local, remote: calls.append(("upload", ip, remote, zipfile.is_zipfile(local)))
app.ha = lambda path, payload: calls.append(("ha", path, payload)) or ("True" if "device_entities" in str(payload) else "dev123")

opts = {"printer_ip": "192.0.2.5", "access_code": "x", "printer_profile": P}
srv = ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(opts, raw, resolve))
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_port}/"


def req(path, body=None):
    try:
        with urllib.request.urlopen(urllib.request.Request(base + path, data=body, method="POST" if body is not None else "GET")) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


status, page = req("")
assert status == 200 and "0.20mm Standard @BBL A1" in page and "X1C" not in page
assert req("start?name=a.exe&process=0.20mm Standard @BBL A1&filament=Bambu PLA Basic @BBL A1".replace(" ", "%20"), b"x")[0] == 400
assert req("start?name=a.stl&process=evil&filament=Bambu%20PLA%20Basic%20%40BBL%20A1", b"x")[0] == 400

q = "start?name=Halter%20v2.stl&process=0.20mm%20Standard%20%40BBL%20A1&filament=Bambu%20PLA%20Basic%20%40BBL%20A1&infill=30&supports=1&ams=2&copies=20"
assert req(q, b"solid x")[0] == 202
for _ in range(50):
    if not json.loads(req("status")[1])["running"]:
        break
    time.sleep(0.1)
log = json.loads(req("status")[1])["log"]
assert "✅ Druck gestartet." in log, log
assert "1 h 2 min, 12.5 g" in log and "20 Stück" in log, log
assert calls[0] == ("upload", "192.0.2.5", "Halter_v2.gcode.3mf", True), calls
svc = calls[-2]
assert svc[1] == "services/bambu_lab/print_project_file" and svc[2]["device_id"] == "dev123", svc
assert svc[2]["filepath"] == "Halter_v2.gcode.3mf" and svc[2]["use_ams"] is True and svc[2]["ams_mapping"] == "1", svc
n = len(calls)
assert req(q + "&dry=1", b"solid x")[0] == 202
for _ in range(50):
    if not json.loads(req("status")[1])["running"]:
        break
    time.sleep(0.1)
assert "Testlauf" in json.loads(req("status")[1])["log"]
assert [c[0] for c in calls[n:]] == ["upload"], calls[n:]
# too many copies for one plate: refuse instead of printing only part of them
assert req(q.replace("copies=20", "copies=21") + "&dry=1", b"solid x")[0] == 202
for _ in range(50):
    if not json.loads(req("status")[1])["running"]:
        break
    time.sleep(0.1)
assert "passen nicht auf eine Platte" in json.loads(req("status")[1])["log"]
assert req(q.replace("copies=20", "copies=51"), b"solid x")[0] == 400
# cold bed in the sliced file: refuse
os.environ["BED"] = "0"
assert req(q + "&dry=1", b"solid x")[0] == 202
for _ in range(50):
    if not json.loads(req("status")[1])["running"]:
        break
    time.sleep(0.1)
assert "Druckbett bliebe kalt" in json.loads(req("status")[1])["log"]
del os.environ["BED"]

# printer ignores the start: no false success
app.START_CHECKS = 2
app.time = types.SimpleNamespace(sleep=lambda s: None, strftime=time.strftime)  # not the shared time module
app.ha = lambda path, payload: "False" if "device_entities" in str(payload) else "dev123"
assert req(q, b"solid x")[0] == 202
for _ in range(50):
    if not json.loads(req("status")[1])["running"]:
        break
    time.sleep(0.1)
log = json.loads(req("status")[1])["log"]
assert "nicht bestätigt" in log and "✅ Druck gestartet" not in log, log
srv.shutdown()
print("OK")
