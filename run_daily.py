"""
The one command the scheduler runs every day:
    python run_daily.py
1. scrapes the Talabat stores (stores.yaml) and the apps (apps.yaml)
2. checks the results against yesterday
3. sends an alert (Telegram and/or email) if something looks broken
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


def main():
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # the log is not UTF-8 by default on Windows
    db._load_env()
    stores = yaml.safe_load((ROOT / "stores.yaml").read_text())["stores"]
    results = {}
    if stores:
        results.update(scrape.run(stores, resume=True))  # continues if re-run the same day
    apps = app_scrape.load_apps()
    if apps:
        results.update(app_scrape.run(apps))
    try:  # pair up the same products across platforms for the dashboard
        import matching
        matching.run()
    except Exception as e:
        results["matching"] = f"error: {e}"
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
