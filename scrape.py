"""
Daily price collector for Kuwait grocery platforms listed on talabat.com
(Talabat Mart, Fiz, and any other grocery store page you add to stores.yaml).

Run it from your own computer in Kuwait:
    pip install -r requirements.txt
    playwright install chromium
    python scrape.py                 # all stores in stores.yaml
    python scrape.py --debug         # also saves raw JSON so the extractor can be tuned

It opens each store page in a normal browser, walks its category pages slowly,
and records every product it sees (name, price, original price, category...)
into the database (prices.db, or Supabase if DATABASE_URL is set), one row per product per day.
"""
import argparse
import datetime as dt
import json
import random
import re
import time
from pathlib import Path

import db
from urllib.parse import urljoin, urlparse

import yaml

ROOT = Path(__file__).parent
DEBUG_DIR = ROOT / "debug"

NAME_KEYS = ("name", "title", "productName", "itemName", "nameEn", "displayName")
PRICE_KEYS = ("price", "finalPrice", "sellingPrice", "discountedPrice", "salePrice",
              "currentPrice", "priceAfterDiscount", "unitPrice")
OLD_PRICE_KEYS = ("oldPrice", "originalPrice", "priceBeforeDiscount", "listPrice",
                  "strikethroughPrice", "previousPrice", "regularPrice", "basePrice", "mrp")
ID_KEYS = ("id", "sku", "productId", "itemId", "barcode", "ean")
BRAND_KEYS = ("brand", "brandName", "manufacturer")
CAT_KEYS = ("category", "categoryName", "subCategory", "subcategoryName", "section")
STOCK_KEYS = ("inStock", "isAvailable", "available", "isInStock", "stock", "outOfStock")


SIZE_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(kg|g|gm|gram|grams|ml|l|ltr|litre|liter|pcs|pc|pieces|x)\b", re.I)


def first(d, keys):
    for k in keys:
        if k in d and d[k] not in (None, "", []):
            return d[k]
    return None


def to_num(v):
    if isinstance(v, dict):  # e.g. {"amount": 1.25} or {"value": ...}
        v = first(v, ("amount", "value", "price", "raw"))
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        m = re.search(r"\d+(?:\.\d+)?", v.replace(",", ""))
        return float(m.group()) if m else None
    return None


def as_text(v):
    if isinstance(v, dict):
        v = first(v, ("name", "title", "en", "value"))
    return str(v).strip() if v not in (None, "") else None


def looks_like_product(d):
    if not isinstance(d, dict):
        return False
    name = first(d, NAME_KEYS)
    price = to_num(first(d, PRICE_KEYS))
    return isinstance(name, (str, dict)) and price is not None and 0 < price < 500


def walk(obj, found):
    """Recursively find product-shaped objects anywhere in a JSON blob."""
    if isinstance(obj, dict):
        if looks_like_product(obj):
            found.append(obj)
        for v in obj.values():
            walk(v, found)
    elif isinstance(obj, list):
        for v in obj:
            walk(v, found)


def normalise(raw, page_category):
    name = as_text(first(raw, NAME_KEYS))
    price = to_num(first(raw, PRICE_KEYS))
    old = to_num(first(raw, OLD_PRICE_KEYS))
    # Some APIs put the *original* price in "price" and the sale price elsewhere.
    sale = to_num(first(raw, ("discountedPrice", "salePrice", "priceAfterDiscount", "finalPrice")))
    if sale and price and sale < price:
        old, price = price, sale
    if old is not None and old <= price:
        old = None
    pid = first(raw, ID_KEYS)
    stock = first(raw, STOCK_KEYS)
    if "outOfStock" in raw:
        in_stock = 0 if raw["outOfStock"] else 1
    elif isinstance(stock, bool):
        in_stock = int(stock)
    elif isinstance(stock, (int, float)):
        in_stock = int(stock > 0)
    else:
        in_stock = None
    m = SIZE_RE.search(name or "")
    return {
        "product_id": str(pid) if pid is not None else (name or "").lower(),
        "name": name,
        "brand": as_text(first(raw, BRAND_KEYS)),
        "category": as_text(first(raw, CAT_KEYS)),
        "page_category": page_category,
        "price": price,
        "original_price": old,
        "discount_pct": round((old - price) / old * 100, 1) if old else 0.0,
        "in_stock": in_stock,
        "size": m.group(0) if m else None,
        "barcode": barcode_of(raw),
    }


def barcode_of(raw):
    """Talabat lists the GTIN among its unlabelled item attributes (a 14-digit, zero-padded number)."""
    for a in raw.get("attributes") or []:
        v = str(a.get("value") or "")
        if re.fullmatch(r"\d{8,14}", v) and v.lstrip("0"):
            return v.lstrip("0")
    return None


def extract_from_dom(page, page_category):
    """Fallback when no product JSON was captured: read product cards from the page."""
    cards = page.evaluate(r"""() => {
      const out = [];
      document.querySelectorAll('[data-testid*="product"], [class*="product"], [class*="Product"]').forEach(el => {
        const t = el.innerText || '';
        const prices = t.match(/(KD|KWD|د\.ك)?\s*\d+\.\d{2,3}/g);
        if (!prices || t.length > 400) return;
        const lines = t.split('\n').map(s => s.trim()).filter(Boolean);
        const name = lines.find(l => !/\d+\.\d{2,3}/.test(l) && l.length > 3);
        if (name) out.push({name, prices});
      });
      return out;
    }""")
    rows, seen = [], set()
    for c in cards:
        nums = [to_num(p) for p in c["prices"]]
        nums = [n for n in nums if n]
        if not nums or c["name"] in seen:
            continue
        seen.add(c["name"])
        price, old = min(nums), max(nums)
        rows.append(normalise({"name": c["name"], "price": price,
                               "oldPrice": old if old > price else None}, page_category))
    return rows


def category_links(page, store_url):
    base = urlparse(store_url).path.rstrip("/")
    hrefs = page.eval_on_selector_all("a[href]", "els => els.map(e => e.getAttribute('href'))")
    links = []
    for h in hrefs:
        full = urljoin(store_url, h)
        path = urlparse(full).path.rstrip("/")
        # category pages are one or two levels below the store page
        if path.startswith(base + "/") and path.count("/") - base.count("/") in (1, 2):
            if full not in links:
                links.append(full)
    return links


PROFILE_DIR = ROOT / "browser-profile"  # keeps Talabat area + Cloudflare cookies between runs
BROWSER_CHANNEL = "msedge"  # real Edge (installed with Windows); plain Playwright Chromium gets blocked


def is_challenge(page):
    try:
        t = page.title()
    except Exception:  # mid-navigation
        return True
    return "Just a moment" in t or "Attention Required" in t


def wait_for_challenge(page, seconds=45):
    """Cloudflare's 'Just a moment...' page usually clears by itself within ~10s in a real browser."""
    for _ in range(seconds):
        if not is_challenge(page):
            return True
        page.wait_for_timeout(1000)
    return not is_challenge(page)


def open_context(p, headed):
    return p.chromium.launch_persistent_context(
        str(PROFILE_DIR), channel=BROWSER_CHANNEL, headless=not headed,
        locale="en-US", viewport={"width": 1366, "height": 900},
        args=["--disable-blink-features=AutomationControlled"])


def setup_area():
    """One-time: opens Talabat in the scraper's own browser profile so you can pick your delivery area."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        ctx = open_context(p, headed=True)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://www.talabat.com/kuwait", wait_until="domcontentloaded", timeout=60000)
        print("In the browser window: choose your delivery area, open Groceries and check a store\n"
              "(e.g. Fiz) shows products. Then CLOSE the browser window to save.")
        page.wait_for_event("close", timeout=0)
        ctx.close()
    print("Saved. Now run: python scrape.py --debug --max-pages 5")


# Top-level Talabat categories that are not groceries. Override per store with skip_categories in stores.yaml.
DEFAULT_SKIP = ["apple", "electronics", "toys-collectibles", "apparel", "stationery"]
# Curated categories that repeat products listed elsewhere: walked last, and only products
# not already saved today under a regular category are added (so their real category is kept).
EXTRA_CATEGORIES = {"imports"}


def next_state(page):
    """Talabat grocery pages embed their data in __NEXT_DATA__ -> props.pageProps.initialState."""
    try:  # the page can navigate again while we read it (client-side redirect), so never let this raise
        nd = page.query_selector("script#__NEXT_DATA__")
        return json.loads(nd.inner_text())["props"]["pageProps"]["initialState"] if nd else None
    except Exception:
        return None


def done_today(day, store_name):
    """(category, subcategory) pairs already saved today, for --resume."""
    from sqlalchemy import text
    with db.engine().begin() as c:
        return {tuple(r) for r in c.execute(text(
            "SELECT DISTINCT category, page_category FROM prices WHERE day=:d AND store=:s"), dict(d=day, s=store_name))}


def saved_ids(day, store_name):
    from sqlalchemy import text
    with db.engine().begin() as c:
        return {r[0] for r in c.execute(text(
            "SELECT product_id FROM prices WHERE day=:d AND store=:s"), dict(d=day, s=store_name))}


def scrape_talabat_tree(page, store, categories, day, debug, max_pages, delay, resume=False):
    """Walk every grocery subcategory of a Talabat store, page by page (20 items per page)."""
    platform, store_name, url = store["platform"], store["name"], store["url"]
    parts = urlparse(url)
    base = f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}"
    query = parts.query
    skip = set(store.get("skip_categories", DEFAULT_SKIP))

    targets = []  # (top name, sub name, sub url)
    categories = sorted(categories, key=lambda t: t["slug"] in EXTRA_CATEGORIES)  # extras last
    extra_names = {t["name"] for t in categories if t["slug"] in EXTRA_CATEGORIES}
    for top in categories:
        if top["slug"] in skip:
            continue
        subs = top.get("subCategories") or [None]
        for sub in subs:
            path = f"{base}/{top['slug']}" + (f"/{sub['slug']}" if sub else "")
            targets.append((top["name"], sub["name"] if sub else top["name"], path))
    print(f"  {len(targets)} subcategories in {len({t[0] for t in targets})} categories "
          f"(skipping {', '.join(sorted(skip)) or 'none'})")

    if resume:
        done = done_today(day, store_name)
        before = len(targets)
        targets = [t for t in targets if (t[0], t[1]) not in done]
        print(f"  --resume: {before - len(targets)} subcategories already collected today, {len(targets)} to go")

    seen, loads, failed = set(), 0, []
    for n, (top, sub, path) in enumerate(targets, 1):
        page_no, page_count, got = 1, 1, 0
        # pageCount is not always right: past the last reported page, keep asking for the next one
        # until a page is short (< 20 items) or brings only products we have already seen.
        probing, extra, probes = False, 0, 0
        try:
            while True:
                if page_no > page_count:
                    probing = True
                    probes += 1
                if loads >= max_pages:
                    print(f"  stopped at --max-pages {max_pages}")
                    return len(seen)
                purl = f"{path}?{query}&page={page_no}" if query else f"{path}?page={page_no}"
                time.sleep(delay + random.uniform(0, delay))  # be polite
                state = None
                for attempt in range(2):
                    page.goto(purl, wait_until="domcontentloaded", timeout=60000)
                    loads += 1
                    if not wait_for_challenge(page):
                        raise RuntimeError("blocked by Cloudflare mid-run")
                    state = next_state(page)
                    if state and state.get("itemsData"):
                        break
                    page.wait_for_timeout(5000)
                items_data = (state or {}).get("itemsData") or {}
                items = items_data.get("items") or []
                if not probing:
                    page_count = max(page_count, items_data.get("pageCount") or 1)
                if debug:
                    DEBUG_DIR.mkdir(exist_ok=True)
                    (DEBUG_DIR / f"{store_name}_{n:03d}_{page_no}.json").write_text(json.dumps(state)[:5_000_000])
    
                now = dt.datetime.now().isoformat(timespec="seconds")
                known = saved_ids(day, store_name) if top in extra_names else set()
                if probing:
                    ids = {normalise(it, sub)["product_id"] for it in items}
                    if not ids or ids <= seen | known:   # nothing new: the real end of the list
                        break
                out = []
                for it in items:
                    r = normalise(it, sub)
                    if not r["name"] or r["price"] is None:
                        continue
                    r["category"] = top
                    if r["product_id"] in known or (probing and r["product_id"] in seen):
                        continue
                    out.append(dict(r, day=day, platform=platform, store=store_name, url=purl, scraped_at=now))
                    seen.add(r["product_id"])
                db.save_prices(out)
                got += len(out)
                if probing:
                    extra += len(out)
                page_no += 1
                if probing and len(items) < 20:   # a short page past pageCount is the real last one
                    break
        except RuntimeError as e:
            if "Cloudflare" in str(e):
                raise
            failed.append(sub); print(f"  ! [{platform}] {top} / {sub} skipped: {e}"); continue
        except Exception as e:  # one bad subcategory should not lose the rest of the store
            failed.append(sub); print(f"  ! [{platform}] {top} / {sub} skipped: {str(e)[:150]}"); continue
        more = f", +{extra} beyond pageCount from {probes} extra page request(s)"
        print(f"  [{platform}] [{n}/{len(targets)}] {top} / {sub}: {got} {'new ' if top in extra_names else ''}products "
              f"({page_count} pages{more})")
    if failed:
        print(f"  {len(failed)} subcategories failed: {', '.join(failed)} (re-run with --resume to retry)")
        if len(failed) > len(targets) / 3:
            raise RuntimeError(f"{len(failed)} of {len(targets)} subcategories failed")
    return len(saved_ids(day, store_name))  # whole day, including parts saved by an earlier run


BLOCKED_TYPES = {"image", "font", "media"}


def scrape_store(ctx, store, day, debug, max_pages, delay, resume=False):
    platform, store_name, url = store["platform"], store["name"], store["url"]
    captured = []

    def on_response(resp):
        try:
            if "json" in (resp.headers.get("content-type") or ""):
                captured.append(resp.json())
        except Exception:
            pass

    page = ctx.new_page()
    page.on("response", on_response)
    # Product data comes in the page's own JSON; pictures, fonts and video are not needed. Scripts (and so
    # Cloudflare's check), stylesheets and data requests still load normally.
    page.route("**/*", lambda route: route.abort() if route.request.resource_type in BLOCKED_TYPES
               else route.continue_())
    print(f"[{platform}/{store_name}] opening {url}")
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    if not wait_for_challenge(page):
        page.close()
        raise RuntimeError("blocked by Cloudflare (check did not clear in 45s)")
    page.wait_for_timeout(3000)
    store_path = urlparse(url).path.rstrip("/")
    if not urlparse(page.url).path.rstrip("/").startswith(store_path):
        page.close()
        raise RuntimeError(f"redirected to {page.url} instead of the store: delivery area probably "
                           "not set. Run: python scrape.py --setup")

    state = next_state(page)
    if state and state.get("categories"):
        try:
            return scrape_talabat_tree(page, store, state["categories"], day, debug, max_pages, delay, resume)
        finally:
            page.close()

    # Generic fallback for store pages without Talabat's category data.
    pages = [url] + category_links(page, url)[:max_pages]
    print(f"  {len(pages) - 1} category pages found")
    total = 0
    for i, purl in enumerate(pages):
        if i:
            time.sleep(delay + random.uniform(0, delay))  # be polite
            captured.clear()
            page.goto(purl, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3000)
        for _ in range(8):  # scroll to trigger lazy loading
            page.mouse.wheel(0, 4000)
            page.wait_for_timeout(600)
        cat = urlparse(purl).path.rstrip("/").split("/")[-1].replace("-", " ") if i else "home"

        blobs = list(captured)
        nd = page.query_selector("script#__NEXT_DATA__")
        if nd:
            try:
                blobs.append(json.loads(nd.inner_text()))
            except Exception:
                pass
        if debug:
            DEBUG_DIR.mkdir(exist_ok=True)
            (DEBUG_DIR / f"{store_name}_{i:03d}.json").write_text(json.dumps(blobs)[:5_000_000])

        found = []
        for b in blobs:
            walk(b, found)
        rows = [normalise(r, cat) for r in found] or extract_from_dom(page, cat)

        now = dt.datetime.now().isoformat(timespec="seconds")
        out = []
        for r in rows:
            if not r["name"] or r["price"] is None:
                continue
            out.append(dict(r, day=day, platform=platform, store=store_name, url=purl, scraped_at=now))
        db.save_prices(out)
        total += len(rows)
        print(f"  [{i}/{len(pages) - 1}] {cat}: {len(rows)} products")
    page.close()
    return total


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stores", default=str(ROOT / "stores.yaml"))
    ap.add_argument("--debug", action="store_true", help="save raw JSON per page to ./debug")
    ap.add_argument("--setup", action="store_true",
                    help="one-time: open the browser to choose your Talabat delivery area")
    ap.add_argument("--headless", action="store_true",
                    help="hide the browser window (Cloudflare is more likely to block this)")
    ap.add_argument("--headed", action="store_true", help=argparse.SUPPRESS)  # old flag; headed is now default
    ap.add_argument("--max-pages", type=int, default=5000, help="cap on page loads per store (for testing)")
    ap.add_argument("--delay", type=float, default=2.5, help="seconds between page loads")
    ap.add_argument("--resume", action="store_true",
                    help="skip subcategories already collected today (after a crash)")
    a = ap.parse_args()

    if a.setup:
        return setup_area()
    stores = yaml.safe_load(Path(a.stores).read_text())["stores"]
    return run(stores, debug=a.debug, headed=not a.headless, max_pages=a.max_pages, delay=a.delay,
               resume=a.resume)


def run(stores, debug=False, headed=True, max_pages=5000, delay=2.5, resume=False):
    """Scrape every store; returns {store_name: product_count or error string}."""
    from playwright.sync_api import sync_playwright
    day = dt.date.today().isoformat()
    results = {}
    with sync_playwright() as p:
        ctx = open_context(p, headed)
        for s in stores:
            t0 = time.time()
            try:
                n = scrape_store(ctx, s, day, debug, max_pages, delay, resume)
                db.log_run(day, s["platform"], s["name"], n, "ok" if n else "empty")
                results[s["name"]] = n
                print(f"  => {n} rows")
            except Exception as e:
                db.log_run(day, s["platform"], s["name"], 0, "error", str(e))
                results[s["name"]] = f"error: {e}"
                print(f"  ! {s['name']} failed: {e}")
            print(f"[{s['platform']}/{s['name']}] took {(time.time() - t0) / 60:.1f} min")
        ctx.close()
    print("done")
    return results


if __name__ == "__main__":
    main()
