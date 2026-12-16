"""
Ninja prices, collected through the Ninja app on the Android emulator.

Ninja signs every API request inside the app, so we don't call its API ourselves. Instead the
app runs normally on the emulator, behind mitmproxy, and we open each grocery category with the
app's own deep link (ananinja://categories?id=...). Each category screen loads its whole product
list in one response, which ninja_addon.py saves; this script then turns those into price rows.

    python ninja_scrape.py            # full run (about 5 minutes)
    python ninja_scrape.py --keep     # leave the emulator running afterwards

Runs as part of run_daily.py when the Ninja entry in apps.yaml is enabled.
"""
import argparse
import datetime as dt
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import db

ROOT = Path(__file__).parent
SDK = Path(os.environ.get("ANDROID_SDK_ROOT") or Path(os.environ.get("LOCALAPPDATA", "")) / "Android" / "Sdk")
ADB = str(SDK / "platform-tools" / "adb.exe")
EMULATOR = str(SDK / "emulator" / "emulator.exe")
MITMDUMP = str(ROOT / ".mitm-venv" / "Scripts" / "mitmdump.exe")
CA_PEM = Path.home() / ".mitmproxy" / "mitmproxy-ca-cert.pem"
OUT_DIR = ROOT / "capture" / "ninja"
CATS_FILE = ROOT / "capture" / "ninja_categories.json"
PORT = 8080
BARCODE_RE = re.compile(r"/(\d{8,14})(?:_\d+)?\.(?:jpe?g|png|webp)$", re.I)
DATED_PROMO = re.compile(r"-w\d{6}")  # e.g. kw-corner-...-w502026: rotating collections


def log(msg):
    print(f"  [Ninja] {msg}", flush=True)


# ---------- emulator ----------

class Device:
    def __init__(self, serial):
        self.serial = serial

    def adb(self, *args, timeout=60, check=True):
        r = subprocess.run([ADB, "-s", self.serial, *args], capture_output=True, text=True,
                           timeout=timeout, encoding="utf-8", errors="replace")
        if check and r.returncode != 0:
            raise RuntimeError(f"adb {' '.join(args)[:80]} failed: {(r.stderr or r.stdout).strip()[:200]}")
        return r.stdout.strip()

    def sh(self, cmd, **kw):
        return self.adb("shell", cmd, **kw)


def running_devices():
    out = subprocess.run([ADB, "devices"], capture_output=True, text=True).stdout
    return [l.split()[0] for l in out.splitlines()[1:] if l.strip().endswith("device")]


def find_device(avd):
    for s in running_devices():
        if s.startswith("emulator-"):
            name = subprocess.run([ADB, "-s", s, "emu", "avd", "name"], capture_output=True, text=True).stdout
            if name.splitlines() and name.splitlines()[0].strip() == avd:
                return Device(s)
    return None


def start_emulator(avd, headless):
    log(f"starting emulator {avd} ...")
    args = [EMULATOR, "-avd", avd, "-no-boot-anim", "-no-snapshot-save"]
    if headless:
        args.append("-no-window")
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
    for _ in range(90):
        time.sleep(5)
        d = find_device(avd)
        if d and d.sh("getprop sys.boot_completed", check=False) == "1":
            time.sleep(10)  # let the launcher and services settle
            return d
    raise RuntimeError(f"emulator {avd} did not boot within 7 minutes")


# ---------- certificate ----------

def ca_hash():
    try:
        out = subprocess.run(["openssl", "x509", "-inform", "PEM", "-subject_hash_old", "-noout", "-in", str(CA_PEM)],
                             capture_output=True, text=True, timeout=20).stdout.strip()
        if re.fullmatch(r"[0-9a-f]{8}", out):
            return out
    except (OSError, subprocess.TimeoutExpired):
        pass
    return "c8750f0d"  # this machine's mitmproxy CA


INJECT = r"""
set -e
C=/system/etc/security/cacerts
A=/apex/com.android.conscrypt/cacerts
rm -rf /data/local/tmp/ca-copy && mkdir -p /data/local/tmp/ca-copy
cp $A/* /data/local/tmp/ca-copy/
mount -t tmpfs tmpfs $C
cp /data/local/tmp/ca-copy/* $C/
cp /data/local/tmp/{H}.0 $C/
chown root:root $C/* && chmod 644 $C/* && chcon u:object_r:system_file:s0 $C/*
chcon u:object_r:system_file:s0 $C
mount --bind $C $A
for Z in $(pidof zygote zygote64); do nsenter --mount=/proc/$Z/ns/mnt -- mount --bind $C $A; done
echo injected
"""


def ensure_ca(d):
    """The emulator trusts mitmproxy's CA only until it reboots; put it back if needed."""
    h = ca_hash()
    if d.sh(f"ls /apex/com.android.conscrypt/cacerts/{h}.0", check=False).endswith(f"{h}.0"):
        return
    log("adding the mitmproxy certificate to the emulator (lost on reboot) ...")
    d.adb("root", check=False)
    time.sleep(3)
    d.adb("wait-for-device")
    d.adb("push", str(CA_PEM), f"/data/local/tmp/{h}.0")
    script = ROOT / "capture" / "inject_ca.sh"
    script.write_text(INJECT.replace("{H}", h).replace("\r", ""), newline="\n")
    d.adb("push", str(script), "/data/local/tmp/inject_ca.sh")
    out = d.sh("sh /data/local/tmp/inject_ca.sh", timeout=120)
    if "injected" not in out:
        raise RuntimeError(f"certificate setup failed: {out[-200:]}")


# ---------- proxy ----------

def port_busy(port):
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def start_proxy(out_file):
    if port_busy(PORT):
        raise RuntimeError(f"port {PORT} is already in use (another mitmproxy running?). Close it and re-run.")
    p = subprocess.Popen([MITMDUMP, "-q", "--listen-host", "127.0.0.1", "-p", str(PORT),
                          "--allow-hosts", r"ananinja\.com", "-s", str(ROOT / "ninja_addon.py"),
                          "--set", f"ninja_out={out_file}"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(30):
        if port_busy(PORT):
            return p
        time.sleep(1)
    p.kill()
    raise RuntimeError("mitmproxy did not start")


# ---------- capture file ----------

class Capture:
    def __init__(self, path):
        self.path, self.pos = path, 0
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    def new_records(self):
        with open(self.path, "rb") as f:  # bytes, so offsets are exact (Windows writes \r\n)
            f.seek(self.pos)
            data = f.read()
        cut = data.rfind(b"\n") + 1  # only consume complete lines
        self.pos += cut
        return [json.loads(l) for l in data[:cut].decode("utf-8").splitlines() if l.strip()]


def wait_for(cap, pred, timeout):
    end = time.time() + timeout
    while time.time() < end:
        for r in cap.new_records():
            if pred(r):
                return r
        time.sleep(1)
    return None


# ---------- categories ----------

def pick_roots(cats, app):
    skip = {s.lower() for s in app.get("skip_categories", [])}
    prefix = app.get("root_slug_prefix", "kw-")
    roots = [c for c in cats if c.get("parentId") in ("", None)
             and (c.get("slug") or "").startswith(prefix)
             and not DATED_PROMO.search(c.get("slug") or "")
             and not any(w in (c.get("slug") or "") for w in ("weekly-offers", "corner"))
             and c["name"].strip().lower() not in skip]
    return sorted(roots, key=lambda c: -(c.get("weight") or 0))  # the app's own order: fresh food first


def to_rows(products, root_name, names, day, store, store_id):
    rows = []
    for p in products:
        if str(p.get("storeId")) != str(store_id) or p.get("priceCents") is None:
            continue
        barcode = None
        for m in p.get("medias") or []:
            b = BARCODE_RE.search(m.get("url") or "")
            if b:
                barcode = b.group(1)
                break
        from app_scrape import _row
        r = _row(day, "Ninja", store, f"ananinja://products?id={p.get('productId')}",
                 pid=p.get("productId") or p.get("id"), name=(p.get("name") or "").strip(),
                 price=p["priceCents"] / 1000,
                 original=(p.get("originalPriceCents") or 0) / 1000 or None,
                 category=root_name, sub=names.get(str(p.get("primaryGroceryCategoryId")), root_name),
                 in_stock=p.get("isAvailable"), barcode=barcode)
        r["brand"] = p.get("brandCode")
        rows.append(r)
    return rows


# ---------- main ----------

def scrape_ninja(app, day, debug=False, delay=1.5, keep=None, headless=None):
    avd = app.get("avd", "Capture_API_34")
    pkg = app.get("package", "com.ananinja.lava")
    store, store_id = app.get("store", "ninja-kuwait"), str(app.get("store_id", "202759"))
    keep = app.get("keep_emulator", False) if keep is None else keep
    headless = app.get("headless", False) if headless is None else headless
    out_file = OUT_DIR / f"{day}.jsonl"

    d = find_device(avd)
    started = d is None
    if started:
        d = start_emulator(avd, headless)
    proxy = None
    try:
        ensure_ca(d)
        proxy = start_proxy(out_file)
        cap = Capture(out_file)
        cap.new_records()  # skip anything from an earlier run today
        d.sh(f"settings put global http_proxy 10.0.2.2:{PORT}")

        # Fresh start, so the app reloads its catalogue (and the category list) through the proxy.
        d.sh(f"am force-stop {pkg}")
        d.sh(f"monkey -p {pkg} -c android.intent.category.LAUNCHER 1", check=False)
        rec = wait_for(cap, lambda r: r["kind"] == "categories" and r.get("status") == "listed"
                       and isinstance(r["body"], list), 60)
        if rec:
            cats = rec["body"]
            CATS_FILE.write_text(json.dumps(cats, ensure_ascii=False), encoding="utf-8")
        elif CATS_FILE.exists():
            log("category list not seen this time; using the saved one")
            cats = json.loads(CATS_FILE.read_text(encoding="utf-8"))
        else:
            raise RuntimeError("no Ninja category list (is the app logged in and showing a store?)")
        names = {str(c["id"]): c["name"].strip() for c in cats}
        roots = pick_roots(cats, app)
        log(f"{len(roots)} categories to open")
        time.sleep(3)

        seen, rows, failed = set(), [], []
        for i, c in enumerate(roots, 1):
            cid, name = str(c["id"]), c["name"].strip()
            got = None
            # Cold-start the app with the link each time (-S force-stops it first): a running app
            # ignores most new category links, so this is quicker than trying a warm start first.
            for attempt, flags in enumerate(("-S", "-S")):
                t0 = time.time()
                d.sh(f"am start {flags} -a android.intent.action.VIEW "
                     f"-d 'ananinja://categories?id={cid}' {pkg}", check=False)
                got = wait_for(cap, lambda r: r["kind"] == "products" and r.get("categoryIds") == cid,
                               45)
                if got:
                    break
                log(f"{name}: no response after {time.time() - t0:.0f}s, retrying")
            if not got:
                failed.append(name)
                continue
            new = [r for r in to_rows(got["body"], name, names, day, store, store_id) if r["product_id"] not in seen]
            seen.update(r["product_id"] for r in new)
            rows += new
            log(f"[{i}/{len(roots)}] {name}: {len(got['body'])} listed, {len(new)} new ({time.time() - t0:.0f}s)")
            time.sleep(delay)
        if rows:
            db.save_prices(rows)
        if failed:
            log(f"{len(failed)} categories got no response: {', '.join(failed)}")
            if len(failed) > len(roots) / 3:
                raise RuntimeError(f"{len(failed)} of {len(roots)} Ninja categories failed")
        if not debug:  # the raw capture is only needed for debugging; keep the last 7 days
            for f in sorted(OUT_DIR.glob("*.jsonl"))[:-7]:
                f.unlink()
        return len(seen)
    finally:
        d.sh("settings put global http_proxy :0", check=False)  # give the emulator normal internet back
        d.sh(f"am force-stop {pkg}", check=False)
        if proxy:
            proxy.terminate()
        if started and not keep:
            d.adb("emu", "kill", check=False)


if __name__ == "__main__":
    import yaml
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--keep", action="store_true", help="leave the emulator running afterwards")
    ap.add_argument("--headless", action="store_true", help="start the emulator without a window")
    ap.add_argument("--debug", action="store_true")
    a = ap.parse_args()
    db._load_env()
    apps = yaml.safe_load((ROOT / "apps.yaml").read_text(encoding="utf-8"))["apps"]
    app = next(x for x in apps if x.get("platform") == "Ninja")
    day = dt.date.today().isoformat()
    n = scrape_ninja(app, day, a.debug, keep=a.keep or None, headless=a.headless or None)
    db.log_run(day, "Ninja", app.get("store", "ninja-kuwait"), n, "ok" if n else "empty")
    print(f"Ninja: {n} products")
