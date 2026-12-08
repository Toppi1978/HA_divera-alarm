"""Bambu STL Druck: upload a model, slice it with OrcaSlicer, send it to the printer and start the print."""
import ftplib
import html
import json
import os
import re
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ORCA = Path(os.environ.get("ORCA_DIR", "/opt/orca"))
PROFILES = ORCA / "resources" / "profiles" / "BBL"
OPTIONS_FILE = Path(os.environ.get("OPTIONS_FILE", "/data/options.json"))
ALLOWED_EXT = (".stl", ".3mf", ".obj", ".step", ".stp")
MAX_UPLOAD = 200 * 1024 * 1024
START_CHECKS = 18  # x 5 s: the A1 needs a while to report "prepare"


# ---------- profiles ----------

def load_profiles(root):
    """Index every vendor profile by name, then resolve its 'inherits' chain into one flat dict."""
    raw = {}
    for kind in ("machine", "process", "filament"):
        for p in (root / kind).rglob("*.json"):
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if "name" in d:
                raw[d["name"]] = d

    def resolve(name, seen=()):
        if name in seen or name not in raw:
            raise KeyError(f"Profil nicht gefunden: {name}")
        d = raw[name]
        base = resolve(d["inherits"], seen + (name,)) if d.get("inherits") else {}
        flat = {**base, **d}
        flat.pop("inherits", None)
        return flat

    return raw, resolve


def choices(raw, resolve, kind, printer):
    """Printable process/filament presets that list the printer as compatible."""
    out = []
    for name, d in raw.items():
        if d.get("type") != kind or d.get("instantiation") != "true":
            continue
        try:
            if printer in resolve(name).get("compatible_printers", []):
                out.append(name)
        except KeyError:
            continue
    return sorted(out)


# ---------- printer upload (FTPS, implicit TLS on port 990) ----------

class BambuFTP(ftplib.FTP_TLS):
    """Bambu printers speak implicit FTPS and need the control TLS session reused on the data channel."""

    def connect(self, host="", port=990, timeout=30, source_address=None):
        self.host, self.port, self.timeout = host, port, timeout
        sock = socket.create_connection((host, port), timeout)
        self.af = sock.family
        self.sock = self.context.wrap_socket(sock, server_hostname=host)
        self.file = self.sock.makefile("r", encoding=self.encoding)
        self.welcome = self.getresp()
        return self.welcome

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            conn = self.context.wrap_socket(conn, server_hostname=self.host, session=self.sock.session)
        return conn, size

    def storbinary(self, cmd, fp, blocksize=65536, callback=None, rest=None):
        self.voidcmd("TYPE I")
        with self.transfercmd(cmd, rest) as conn:
            while buf := fp.read(blocksize):
                conn.sendall(buf)
            # no conn.unwrap(): the printer's FTP server hangs on the TLS shutdown
        return self.voidresp()


def upload(ip, access_code, local, remote_name):
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # the printer only has a self-signed certificate (LAN only)
    ftp = BambuFTP(context=ctx)
    ftp.connect(ip, 990)
    ftp.login("bblp", access_code)
    ftp.prot_p()
    with open(local, "rb") as f:
        ftp.storbinary(f"STOR {remote_name}", f)
    ftp.quit()


# ---------- Home Assistant API ----------

def ha(path, payload):
    req = urllib.request.Request(
        f"http://supervisor/core/api/{path}",
        data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {os.environ['SUPERVISOR_TOKEN']}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode()


def printer_device_id():
    # entity ids are translated, so pick the bambu_lab device that hangs off no other device (AMS units do)
    tpl = ("{{ integration_entities('bambu_lab') | map('device_id') | reject('none') | unique"
           " | select('is_device_attr', 'via_device_id', None) | first }}")
    dev = ha("template", {"template": tpl}).strip()
    if not dev or dev == "None":
        raise RuntimeError("Kein Bambu-Lab-Drucker in Home Assistant gefunden (Integration 'bambu_lab').")
    return dev


# ---------- slicing ----------

def slice_info(path):
    """Print time (s) and filament (g) from the sliced file, if the slicer wrote them."""
    with zipfile.ZipFile(path) as z:
        cfg = z.read("Metadata/slice_info.config").decode(errors="ignore")
    t = re.search(r'key="prediction" value="(\d+)"', cfg)
    w = re.search(r'key="weight" value="([\d.]+)"', cfg)
    return (int(t.group(1)) if t else None), (float(w.group(1)) if w else None)


BED_TYPE = "Textured PEI Plate"


def slice_model(model, workdir, resolve, printer, process, filament, infill, supports, copies=1):
    machine = resolve(printer)
    # The headless slicer insists on an extruder reset per layer with relative E; harmless for the printer.
    machine["before_layer_change_gcode"] = machine.get("before_layer_change_gcode", "") + "\nG92 E0\n"
    proc = resolve(process)
    proc["sparse_infill_density"] = f"{infill}%"
    proc["enable_support"] = "1" if supports else "0"
    files = {"machine.json": machine, "process.json": proc, "filament.json": resolve(filament)}
    for name, data in files.items():
        (workdir / name).write_text(json.dumps(data), encoding="utf-8")
    out = "druck.gcode.3mf"
    cmd = [
        "xvfb-run", "-a", str(ORCA / "AppRun"),
        "--arrange", "1",
        "--slice", "0",
        # without it the slicer assumes Cool Plate, where PETG profiles set bed 0 °C
        "--curr-bed-type", BED_TYPE,
        "--load-settings", f"{workdir / 'machine.json'};{workdir / 'process.json'}",
        "--load-filaments", str(workdir / "filament.json"),
        "--outputdir", str(workdir),
        "--export-3mf", out,
        *[str(model)] * copies,  # each path becomes its own object, which --arrange packs onto the plate
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    result = workdir / out
    if r.returncode != 0 or not result.exists():
        raise RuntimeError(f"Slicen fehlgeschlagen (Code {r.returncode}):\n{(r.stdout + r.stderr)[-3000:]}")
    with zipfile.ZipFile(result) as z:
        plates = z.read("Metadata/slice_info.config").decode(errors="ignore").count("<plate>")
        gcode = z.read("Metadata/plate_1.gcode").decode(errors="ignore")
    if plates > 1:
        raise RuntimeError(f"{copies} Stück passen nicht auf eine Platte ({plates} Platten nötig). Bitte weniger Stück wählen.")
    if not any(int(t) > 0 for t in re.findall(r"^M1[49]0 S(\d+)", gcode, re.M)):
        raise RuntimeError("Druckbett bliebe kalt (0 °C) – Druck abgebrochen. Plattentyp/Filament prüfen.")
    return result


# ---------- job (one at a time: there is one printer) ----------

job = {"running": False, "log": "Bereit."}
job_lock = threading.Lock()


def log(msg):
    job["log"] += f"\n{time.strftime('%H:%M:%S')}  {msg}"
    print(msg)


def run_job(data, filename, params, opts, resolve):
    try:
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            model = workdir / filename
            model.write_bytes(data)
            log(f"Slice {filename} ({params['process']}, {params['filament']}, {params['infill']} % Infill, Stützen {'an' if params['supports'] else 'aus'}, {params['copies']} Stück) …")
            result = slice_model(model, workdir, resolve, opts["printer_profile"], params["process"],
                                 params["filament"], params["infill"], params["supports"], params["copies"])
            secs, grams = slice_info(result)
            if secs:
                log(f"Fertig gesliced: ca. {secs // 3600} h {secs % 3600 // 60} min, {grams or '?'} g Filament.")
            remote = re.sub(r"[^A-Za-z0-9_-]", "_", Path(filename).stem)[:40] + ".gcode.3mf"
            log(f"Übertrage {remote} an den Drucker ({opts['printer_ip']}) …")
            upload(opts["printer_ip"], opts["access_code"], result, remote)
            if params["dry_run"]:  # test hook (?dry=1): everything except starting the print
                log("✅ Testlauf: Datei liegt auf dem Drucker, Druck wurde NICHT gestartet.")
                return
            log("Starte Druck …")
            ams = params["ams_slot"]
            device = printer_device_id()
            ha("services/bambu_lab/print_project_file", {
                "device_id": device,
                "filepath": remote,
                "plate": 1,
                "timelapse": False,
                "bed_leveling": True,
                "flow_cali": True,
                "vibration_cali": True,
                "layer_inspect": True,
                "use_ams": ams > 0,
                "ams_mapping": str(ams - 1) if ams > 0 else "0",
            })
            # The service call succeeds even when the printer firmware ignores it, so wait for the printer itself.
            started = ("{{ device_entities('%s') | select('match', 'sensor\\.') | map('states')"
                       " | select('in', ['prepare', 'running', 'slicing']) | list | count > 0 }}" % device)
            for _ in range(START_CHECKS):
                if ha("template", {"template": started}).strip() == "True":
                    log("✅ Druck gestartet.")
                    return
                time.sleep(5)
            log("⚠️ Der Drucker hat den Start nicht bestätigt. Die Datei liegt auf der SD-Karte und kann am Drucker "
                "gestartet werden. Häufige Ursache: neue Bambu-Firmware blockiert Steuerbefehle aus Home Assistant "
                "(am Drucker LAN-Modus + Entwicklermodus einschalten).")
    except Exception as e:  # report every failure to the user on the page
        log(f"❌ Fehler: {e}")
    finally:
        job["running"] = False


# ---------- web page (served through Home Assistant ingress) ----------

PAGE = """<!doctype html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>3D-Druck</title><style>
body{font-family:-apple-system,system-ui,sans-serif;margin:0;padding:16px;background:#111;color:#eee;max-width:560px}
label{display:block;margin:14px 0 4px;font-weight:600}
select,input[type=number],input[type=file]{width:100%;font-size:17px;padding:10px;box-sizing:border-box;border-radius:8px;border:1px solid #444;background:#222;color:#eee}
.check{display:flex;gap:10px;align-items:center;margin-top:14px;font-weight:600}
.check input{width:24px;height:24px}
button{margin-top:20px;width:100%;font-size:19px;padding:14px;border:0;border-radius:10px;background:#00ae42;color:#fff;font-weight:700}
button:disabled{background:#555}
pre{white-space:pre-wrap;background:#000;padding:12px;border-radius:8px;font-size:14px;min-height:60px}
</style></head><body>
<h2>STL an den Bambu Lab drucken</h2>
<form id="f">
<label for="file">Datei (STL, 3MF, OBJ, STEP)</label><input type="file" id="file" required>
<label for="process">Qualität</label><select id="process">{processes}</select>
<label for="filament">Filament</label><select id="filament">{filaments}</select>
<label for="infill">Füllung (%)</label><input type="number" id="infill" min="0" max="100" value="15">
<label for="ams">Filament-Quelle</label><select id="ams"><option value="0">Externe Spule</option>
<option value="1">AMS Slot 1</option><option value="2">AMS Slot 2</option><option value="3">AMS Slot 3</option><option value="4">AMS Slot 4</option></select>
<label for="copies">Anzahl (auf einer Platte)</label><input type="number" id="copies" min="1" max="50" value="1">
<div class="check"><input type="checkbox" id="supports"><label for="supports" style="margin:0">Stützstrukturen</label></div>
<div class="check"><input type="checkbox" id="clear" required><label for="clear" style="margin:0">Druckbett ist leer und sauber</label></div>
<button id="go">Slicen &amp; drucken</button>
</form>
<h3>Status</h3><pre id="log"></pre>
<script>
const $ = id => document.getElementById(id);
$('process').value = {default_process};
async function poll(){
  const s = await (await fetch('status')).json();
  $('log').textContent = s.log; $('go').disabled = s.running;
  if (s.running) setTimeout(poll, 2000);
}
$('f').onsubmit = async e => {
  e.preventDefault();
  const file = $('file').files[0];
  const q = new URLSearchParams({name: file.name, process: $('process').value, filament: $('filament').value,
    infill: $('infill').value, supports: $('supports').checked ? 1 : 0, ams: $('ams').value, copies: $('copies').value});
  $('go').disabled = true; $('log').textContent = 'Lade hoch …';
  const r = await fetch('start?' + q, {method: 'POST', body: file});
  if (!r.ok) { $('log').textContent = await r.text(); $('go').disabled = false; return; }
  poll();
};
poll();
</script></body></html>"""


def options_html(names, default=None):
    return "".join(f'<option{" selected" if n == default else ""}>{html.escape(n)}</option>' for n in names)


def make_handler(opts, raw, resolve):
    printer = opts["printer_profile"]
    processes = choices(raw, resolve, "process", printer)
    filaments = choices(raw, resolve, "filament", printer)
    default_process = next((p for p in processes if p.startswith("0.20mm Standard")), processes[0] if processes else "")
    default_filament = next((f for f in filaments if f.startswith("Bambu PLA Basic")), None)
    page = (PAGE.replace("{processes}", options_html(processes, default_process))
                .replace("{filaments}", options_html(filaments, default_filament))
                .replace("{default_process}", json.dumps(default_process))).encode()

    class Handler(BaseHTTPRequestHandler):
        def send(self, code, body, ctype="text/plain; charset=utf-8"):
            body = body if isinstance(body, bytes) else body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = urlparse(self.path).path
            if path.endswith("/status"):
                return self.send(200, json.dumps(job), "application/json")
            self.send(200, page, "text/html; charset=utf-8")

        def do_POST(self):
            if not urlparse(self.path).path.endswith("/start"):
                return self.send(404, "Nicht gefunden")
            q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
            name = Path(q.get("name", "")).name
            size = int(self.headers.get("Content-Length") or 0)
            try:
                params = {
                    "process": q["process"], "filament": q["filament"],
                    "infill": int(q.get("infill", 15)), "supports": q.get("supports") == "1",
                    "ams_slot": int(q.get("ams", 0)),
                    "dry_run": q.get("dry") == "1",
                    "copies": int(q.get("copies", 1)),
                }
            except (KeyError, ValueError):
                return self.send(400, "Ungültige Einstellungen.")
            if not name.lower().endswith(ALLOWED_EXT):
                return self.send(400, "Bitte eine STL-, 3MF-, OBJ- oder STEP-Datei wählen.")
            if params["process"] not in processes or params["filament"] not in filaments \
                    or not 0 <= params["infill"] <= 100 or not 0 <= params["ams_slot"] <= 4 \
                    or not 1 <= params["copies"] <= 50:
                return self.send(400, "Ungültige Einstellungen.")
            if not 0 < size <= MAX_UPLOAD:
                return self.send(400, "Datei ist leer oder größer als 200 MB.")
            if not opts["printer_ip"] or not opts["access_code"]:
                return self.send(400, "Bitte zuerst Drucker-IP und Zugangscode in den Add-on-Einstellungen eintragen.")
            data = self.rfile.read(size)
            with job_lock:
                if job["running"]:
                    return self.send(409, "Es läuft schon ein Auftrag.")
                job.update(running=True, log=f"{time.strftime('%H:%M:%S')}  Datei empfangen: {name}")
            threading.Thread(target=run_job, args=(data, name, params, opts, resolve), daemon=True).start()
            self.send(202, "ok")

        def log_message(self, *args):
            pass

    return Handler


def main():
    opts = json.loads(OPTIONS_FILE.read_text())
    raw, resolve = load_profiles(PROFILES)
    resolve(opts["printer_profile"])  # fail at start-up, not on the first print, if the printer profile is wrong
    print(f"{len(raw)} Profile geladen, Drucker: {opts['printer_profile']}")
    ThreadingHTTPServer(("0.0.0.0", 8099), make_handler(opts, raw, resolve)).serve_forever()


if __name__ == "__main__":
    main()
