# Kuwait grocery pricing tracker

Collects grocery prices every day from Talabat Mart, Fiz (via talabat.com) and the
Circle / Ninja apps, and shows them in a dashboard: all products by category,
daily discounts, how each platform discounts, cross-platform price gaps, and
markup over your own cost baseline. Groceries only, no restaurants.

## Files
| File | What it does |
|---|---|
| `stores.yaml` | Talabat grocery store pages to scrape (Talabat Mart, Fiz, ...) |
| `scrape.py` | Scrapes those pages with a real browser |
| `apps.yaml` | The captured API requests of the mobile apps (Circle, Ninja) |
| `app_scrape.py` | Replays those requests daily with plain HTTP, no emulator |
| `run_daily.py` | Runs both + checks health + sends alerts. **This is what the scheduler runs.** |
| `db.py` | Storage: local `prices.db`, or Supabase if `DATABASE_URL` is set |
| `dashboard.py` | Streamlit dashboard |
| `baseline.csv` | Your co-op / supplier prices, for the margin tab |
| `setup.sh` / `setup_windows.ps1` | One-time install + daily 07:00 schedule |
| `demo_data.py` | Fake sample data to try the dashboard |
| `HANDOFF.md` | Step-by-step plan + context to give Claude in a new chat |

## Quick start
    # Mac/Linux                          # Windows (PowerShell)
    ./setup.sh                           powershell -ExecutionPolicy Bypass -File setup_windows.ps1

    .venv/bin/python run_daily.py        .\.venv\Scripts\python run_daily.py
    .venv/bin/streamlit run dashboard.py .\.venv\Scripts\streamlit run dashboard.py

Try with fake data first: `python demo_data.py` then `DEMO=1 streamlit run dashboard.py`
(PowerShell: `$env:DEMO=1; streamlit run dashboard.py`).

## Online database + dashboard you can open from your phone
1. Create a free project at supabase.com → Project Settings → Database → copy the
   connection string (URI, "Session pooler"). Put it in `.env` as `DATABASE_URL=...`.
2. Push this folder to a **private** GitHub repo (the `.gitignore` keeps `.env` and data out).
3. share.streamlit.io → New app → pick the repo, main file `dashboard.py` →
   Advanced settings → Secrets: `DATABASE_URL = "postgresql://..."`.
The scraper (at home or on a server) writes to Supabase; the hosted dashboard reads from it.

## Alerts
Fill `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID` (or the SMTP fields) in `.env`.
You get a message when a store errors, returns 0 products, or drops by more than half vs the last run.

## Be polite
One run per day, with delays between pages (`--delay`). Use the data for your own research only.
