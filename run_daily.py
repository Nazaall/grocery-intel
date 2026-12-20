"""
The one command the scheduler runs every day:
    python run_daily.py
1. scrapes the Talabat stores (stores.yaml) and the apps (apps.yaml)
2. checks the results against yesterday
3. sends an alert (Telegram and/or email) if something looks broken

Safe to start many times a day: stores already collected today are skipped
(use --force to redo them), and a second copy exits while one is running.
"""
import datetime as dt
import os
import smtplib
from email.message import EmailMessage
from pathlib import Path

import requests
import yaml

import app_scrape
import db
import scrape

ROOT = Path(__file__).parent


def health(results):
    """Return a list of problems: errors, empty stores, or a big drop vs the previous run."""
    problems = []
    runs = db.read_runs()
    today = dt.date.today().isoformat()
    for store, res in results.items():
        if isinstance(res, str):
            problems.append(f"{store}: {res}")
            continue
        if res == 0:
            problems.append(f"{store}: 0 products collected")
            continue
        prev = runs[(runs.store == store) & (runs.day < today) & (runs.products > 0)].sort_values("day")
        if not prev.empty and res < 0.5 * prev.products.iloc[-1]:
            problems.append(f"{store}: {res} products, down from {prev.products.iloc[-1]} last run")
    return problems


def alert(text):
    print(text)
    tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if tok and chat:
        try:
            requests.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                          data={"chat_id": chat, "text": text}, timeout=20)
        except Exception as e:
            print("telegram failed:", e)
    host, to = os.environ.get("SMTP_HOST"), os.environ.get("ALERT_EMAIL_TO")
    if host and to:
        try:
            m = EmailMessage()
            m["Subject"], m["From"], m["To"] = "Grocery scraper alert", os.environ.get("SMTP_USER", to), to
            m.set_content(text)
            with smtplib.SMTP_SSL(host, int(os.environ.get("SMTP_PORT", 465))) as s:
                s.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
                s.send_message(m)
        except Exception as e:
            print("email failed:", e)


def done_today():
    """Stores that already finished OK today, so a second trigger the same day skips them."""
    runs = db.read_runs()
    ok = runs[(runs.day == dt.date.today().isoformat()) & (runs.status == "ok") & (runs.products > 0)]
    return set(ok.store)


def single_instance():
    """Hold a lock for the whole run; returns None if another run is already going."""
    import msvcrt
    f = open(ROOT / "run_daily.lock", "a+")
    try:
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        f.close()
        return None
    return f  # keep it open: the lock is released when the process ends


def collect(stores, apps):
    """Talabat (browser) and the apps (APIs + emulator) hit different sites, so collect them at the same
    time, each at its usual pace. Returns once both are done: matching needs every platform."""
    from concurrent.futures import ThreadPoolExecutor
    jobs = []
    if stores:
        jobs.append(("talabat", lambda: scrape.run(stores, resume=True)))  # continues if re-run the same day
    if apps:
        jobs.append(("apps", lambda: app_scrape.run(apps)))
    t0, results = dt.datetime.now(), {}
    with ThreadPoolExecutor(max_workers=len(jobs) or 1) as pool:
        futures = {name: pool.submit(fn) for name, fn in jobs}
        for name, f in futures.items():
            try:
                results.update(f.result())
            except Exception as e:  # a crash outside the per-store handling: mark that side's stores failed
                names = [s["name"] for s in stores] if name == "talabat" else \
                    [a.get("store", a["platform"].lower()) for a in apps]
                results.update({n: f"error: {e}" for n in names})
                print(f"  ! {name} collection crashed: {e}")
    print(f"collection took {(dt.datetime.now() - t0).total_seconds() / 60:.1f} min in total")
    return results


def main():
    import sys
    # the log is not UTF-8 by default on Windows; line buffering so scrape.log shows progress live
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    lock = single_instance()
    if lock is None:
        print(f"{dt.datetime.now():%Y-%m-%d %H:%M} another run is in progress, exiting")
        return
    db._load_env()
    force = "--force" in sys.argv
    done = set() if force else done_today()
    stores = [s for s in yaml.safe_load((ROOT / "stores.yaml").read_text())["stores"] or []
              if s["name"] not in done]
    apps = [a for a in app_scrape.load_apps() if a.get("store", a["platform"].lower()) not in done]
    if not stores and not apps:
        print(f"{dt.datetime.now():%Y-%m-%d %H:%M} everything already collected today")
        return
    print(f"===== {dt.datetime.now():%Y-%m-%d %H:%M} daily run: "
          f"{', '.join([s['name'] for s in stores] + [a.get('store', a['platform']) for a in apps])}")
    results = collect(stores, apps)
    try:  # pair up the same products across platforms for the dashboard
        import matching
        matching.run()
    except Exception as e:
        results["matching"] = f"error: {e}"
    try:  # our own product plan vs the apps
        import plan_match
        plan_match.run()
    except Exception as e:
        results["plan matching"] = f"error: {e}"
    try:  # hypermarket catalogues vs the apps; each store's website is re-collected once a week
        import hyper_match
        import hyper_scrape
        stale = [k for k in hyper_scrape.STORES
                 if (f := hyper_scrape.newest(k)) is None
                 or (dt.date.today() - dt.date.fromisoformat(f.stem.split("_")[-1])).days >= 7]
        if stale:
            got = hyper_scrape.run(stale)
            results.update({f"hypermarket {k}": v for k, v in got.items()})
            if any(isinstance(v, int) for v in got.values()):
                hyper_match.import_hyper()
        hyper_match.run()
    except Exception as e:
        results["hypermarket matching"] = f"error: {e}"
    problems = health(results)
    summary = ", ".join(f"{k}: {v}" for k, v in results.items())
    if problems:
        alert("⚠️ Grocery scraper problems today:\n- " + "\n- ".join(problems) + f"\n\nAll results: {summary}")
    else:
        print("all good:", summary)
        if os.environ.get("ALERT_ON_SUCCESS"):
            alert(f"✅ Grocery scrape OK: {summary}")


if __name__ == "__main__":
    main()
