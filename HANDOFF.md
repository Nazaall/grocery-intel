# Handoff: paste this into a new Claude chat

> I'm building a grocery delivery app in Kuwait and want to track competitor
> pricing daily: **Talabat Mart, Fiz, Circle, Ninja** (groceries only, no restaurants).
> The attached `grocery-intel` project already has a Talabat scraper, an app-API
> scraper template, a Streamlit dashboard, a daily runner with alerts, and setup
> scripts. Read `README.md` and this file first. Current status and next steps are below.

## Status (as of 15 Dec 2026, updated 23:15)
- **Home PC**: Windows, project at `C:\Users\nachu\Downloads\grocery-intel\grocery-intel`. Android Studio installed; `setup_windows.ps1` not run yet (no `.venv`).
- **Talabat Mart + Fiz** are on talabat.com (Fiz example store:
  `https://www.talabat.com/kuwait/grocery/793402/fiz-qortuba`). `scrape.py` is written but
  **never tested on the real site**: Talabat (Cloudflare) blocked the cloud server it was built on.
  It must run from a Kuwait home connection. The product extractor is generic (it looks for
  product-shaped JSON in `__NEXT_DATA__` and network responses, then falls back to reading the page),
  so it may need tuning from the `debug/` output.
- **Circle and Ninja** are app-only. Plan: capture their product-list API with HTTP Toolkit
  on an Android emulator, then describe it in `apps.yaml`; `app_scrape.py` replays it daily.
  Ninja's Kuwait presence wasn't confirmed (app listings mention KSA/Qatar/Bahrain).
  If an app uses certificate pinning, don't try to defeat it — fall back to emulator screenshots + reading prices.
- **Dashboard** (`dashboard.py`) works on demo data: Today's deals, All products (by category,
  search, side-by-side), Categories heatmap, Discount behaviour, Compare platforms (fuzzy match),
  Margin vs baseline (`baseline.csv`).
- **Automation**: `run_daily.py` + `setup.sh`/`setup_windows.ps1` (07:00 daily) + Telegram/email alerts.
  Storage is local SQLite or Supabase (`DATABASE_URL`) so the dashboard can be hosted on Streamlit Cloud.

## Tonight's steps (on my personal home computer, not the work laptop)
1. **Claude desktop app** → sign in → Settings → Claude Code → Remote Control: on.
   Share the folder where this project is unzipped, so Claude can run commands there.
2. **Install**: Python 3.11+, Android Studio, HTTP Toolkit.
   Run `setup.sh` (Mac) or `setup_windows.ps1` (Windows).
3. **Talabat first**: add the Talabat Mart store URL for my area to `stores.yaml`, then
   `python scrape.py --headed --debug`. If any page shows 0 products, tune the extractor from `debug/`.
4. **Emulators (two of them)**: HTTP Toolkit can only read app HTTPS traffic with a *system*
   certificate, which needs a rootable emulator. *Google Play* images can't be rooted; *Google APIs* images can.
   - **Phone A (Play Store image, API 34, Pixel 7)**: sign in, install Circle and Ninja from Play Store
     (if Ninja isn't listed for Kuwait, note that). Then copy the apps out with adb
     (`%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe`):
     `adb shell pm list packages` → `adb shell pm path <pkg>` → `adb pull` every APK path listed (split APKs).
   - **Phone B (Google APIs image, API 34, Pixel 7, NOT Play)**: close Phone A, start Phone B,
     `adb install-multiple <all pulled apks of one app>`. Set the same Kuwait delivery area (Qortuba) in each app.
5. **Capture (on Phone B)**: HTTP Toolkit → Android device via ADB; confirm it injected a *system* certificate.
   Open each app and browse a few categories, scrolling until a second page loads.
   Find the request that returns the product list (JSON with names + prices). Copy URL, headers,
   params/body, and how categories and pages are requested → fill `apps.yaml` (tokens go in `.env`).
   Test with `python app_scrape.py --debug`. If an app's product calls never appear or it shows network
   errors, that's certificate pinning: don't try to bypass it, use the screenshot fallback for that app.
6. **Daily**: `python run_daily.py` once by hand, then let the 07:00 schedule run it.
7. **Later**: Supabase + Streamlit Cloud for a phone-accessible dashboard (see README);
   fill `baseline.csv` with co-op / supplier prices for the margin analysis;
   decide where it runs long-term (always-on home device, or test an AWS Bahrain server).

## Analysis goals (what the dashboard should answer)
- All products by category, per platform, every day.
- Which items/categories are discounted, how often, how deep, how long; new discounts each day.
- Fake discounts (always "on sale"), rotating promos, brand-funded promos (same brand discounted on several platforms at once).
- Markup over co-op/supplier baseline by category → which categories carry margin, which are loss leaders.
- Price spread across platforms by category (low spread = competitive staples; high = margin room).
- Next idea: also record delivery fee / minimum order / service fee per platform.
