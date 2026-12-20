"""
Scraper for the mobile-app platforms (Circle, Ninja, ...).

How it works: once, you capture the app's own "product list" request with
HTTP Toolkit on the Android emulator, and describe it in apps.yaml (URL, headers,
how pages/categories are requested). Every day this script repeats those requests
with plain HTTP (no emulator needed) and saves products to the same database.

    python app_scrape.py              # all apps in apps.yaml
    python app_scrape.py --debug      # save raw JSON responses to ./debug
"""
import argparse
import copy
import datetime as dt
import json
import os
import random
import re
import time
from pathlib import Path

import requests
import yaml

import db
from scrape import normalise, walk

ROOT = Path(__file__).parent
DEBUG_DIR = ROOT / "debug"


def expand(v):
    """Replace ${NAME} with environment variables from .env (tokens stay out of apps.yaml)."""
    if isinstance(v, str):
        return re.sub(r"\$\{(\w+)\}", lambda m: os.environ.get(m.group(1), ""), v)
    if isinstance(v, dict):
        return {k: expand(x) for k, x in v.items()}
    if isinstance(v, list):
        return [expand(x) for x in v]
    return v


def fetch(req):
    r = requests.request(req.get("method", "GET"), req["url"], headers=req.get("headers"),
                         params=req.get("params"), json=req.get("json"), timeout=30)
    r.raise_for_status()
    return r.json()


def _get(url, headers, params=None, tries=5):
    """GET with retries: a dropped connection, a timeout or a 5xx/429 is retried with growing waits
    (10, 20, 40, 80 s) instead of failing the whole store."""
    for attempt in range(tries):
        try:
            r = requests.get(url, headers=headers, params=params, timeout=40)
            if r.status_code not in (429, 500, 502, 503, 504) or attempt == tries - 1:
                break
            why = f"HTTP {r.status_code}"
        except (requests.ConnectionError, requests.Timeout) as e:
            if attempt == tries - 1:
                raise
            why = type(e).__name__
        wait = 10 * 2 ** attempt
        print(f"  ! {why} from {url.split('?')[0]}, retrying in {wait}s ({attempt + 1}/{tries - 1})", flush=True)
        time.sleep(wait)
    if r.status_code in (401, 403):
        raise RuntimeError(f"{r.status_code} from {url.split('?')[0]}: the app token in .env has probably "
                           "expired. Re-capture it (see README, 'Refreshing app tokens').")
    r.raise_for_status()
    return r.json()


def _row(day, platform, store, url, *, pid, name, price, original, category, sub, in_stock, barcode, size=None):
    if original is not None and (original <= 0 or original <= price):
        original = None
    m = None if size else re.search(r"(\d+(?:[.,]\d+)?)\s*(kg|g|gm|ml|l|ltr|pcs|pc|x)\b", name or "", re.I)
    return {
        "day": day, "platform": platform, "store": store, "product_id": str(pid), "name": name,
        "brand": None, "category": category, "page_category": sub, "price": price,
        "original_price": original,
        "discount_pct": round((original - price) / original * 100, 1) if original else 0.0,
        "in_stock": None if in_stock is None else int(bool(in_stock)), "size": size or (m.group(0) if m else None),
        "url": url, "scraped_at": dt.datetime.now().isoformat(timespec="seconds"),
        "barcode": str(barcode) if barcode else None,
    }


def _dump(debug, name, data):
    if debug:
        DEBUG_DIR.mkdir(exist_ok=True)
        (DEBUG_DIR / f"{name}.json").write_text(json.dumps(data)[:5_000_000])


def scrape_circle(app, day, debug, delay):
    """Circle: GET {api}/categories/{root}/one-level-children, then each category's items, 100 per page."""
    platform, store = app["platform"], app["store"]
    api, headers = app["api"].rstrip("/"), expand(app["headers"])
    skip = {s.lower() for s in app.get("skip_categories", [])}
    cats = _get(f"{api}/categories/{app['root_category']}/one-level-children", headers)
    seen = set()
    for cat in cats:
        if cat["name"].strip().lower() in skip:
            continue
        page, pages, got = 0, 1, 0
        while page < pages:
            time.sleep(delay + random.uniform(0, delay))
            url = f"{api}/categories/{cat['id']}/items"
            data = _get(url, headers, {"pagination_type": "page", "page": page, "size": 100, "is-parent": "true"})
            _dump(debug, f"{store}_{cat['id']}_{page}", data)
            pages = data.get("totalPages") or 1
            rows = []
            for it in data.get("content") or []:
                sku = it.get("defaultSku") or {}
                pid = sku.get("id") or it.get("id")
                if pid in seen or sku.get("price") is None:
                    continue
                seen.add(pid)
                regular, sale = sku.get("price"), sku.get("salePrice")
                price = sale if sale is not None and sale < regular else regular
                rows.append(_row(day, platform, store, url, pid=pid, name=it.get("name"), price=price,
                                 original=regular if price < regular else None, category=cat["name"].strip(),
                                 sub=None, in_stock=it.get("stockAvailable"), barcode=sku.get("skuReference")))
            db.save_prices(rows)
            got += len(rows)
            page += 1
        print(f"  [{platform}] {cat['name'].strip()}: {got} new products ({pages} pages)")
    return len(seen)


def scrape_fiz(app, day, debug, delay):
    """Fiz: GET {api}/categories.list, then categories.getById per category (whole tree in one response)."""
    platform, store = app["platform"], app["store"]
    api, headers = app["api"].rstrip("/"), expand(app["headers"])
    skip = {s.lower() for s in app.get("skip_categories", [])}
    cats = _get(f"{api}/categories.list", headers)["categories"]
    seen = set()

    def products(node, top, sub, url, out):
        for p in node.get("products") or []:
            pid = p.get("variantId") or p.get("id")
            price = ((p.get("price") or {}).get("retail") or {}).get("amount")
            if pid in seen or price is None:
                continue
            seen.add(pid)
            orig = ((p.get("price") or {}).get("original") or {}).get("amount")
            opt = p.get("option") or {}
            out.append(_row(day, platform, store, url, pid=pid, name=p.get("title"), price=price, original=orig,
                            category=top, sub=sub, in_stock=p.get("isAvailable"), barcode=p.get("barcode"),
                            size=opt.get("value") if (opt.get("name") or "").lower() == "size" else None))
        for child in node.get("categories") or []:
            products(child, top, child.get("title"), url, out)

    for cat in cats:
        if cat["title"].strip().lower() in skip:
            continue
        time.sleep(delay + random.uniform(0, delay))
        url = f"{api}/categories.getById"
        data = _get(url, headers, {"categoryId": cat["categoryId"]})
        _dump(debug, f"{store}_{cat['id']}", data)
        rows = []
        products(data.get("category") or {}, cat["title"].strip(), None, url, rows)
        db.save_prices(rows)
        print(f"  [{platform}] {cat['title'].strip()}: {len(rows)} new products")
    return len(seen)


def scrape_ninja(app, day, debug, delay):
    import ninja_scrape  # drives the emulator; see that file
    return ninja_scrape.scrape_ninja(app, day, debug, delay)


ADAPTERS = {"circle": scrape_circle, "fiz": scrape_fiz, "ninja": scrape_ninja}


def scrape_app(app, day, debug, delay):
    if app.get("kind") in ADAPTERS:
        return ADAPTERS[app["kind"]](app, day, debug, delay)
    platform, store = app["platform"], app.get("store", app["platform"].lower())
    base = expand(app["request"])
    pag = app.get("pagination")  # {in: params|json, field: page, start: 1, step: 1, max_pages: 50}
    categories = app.get("categories") or [{"name": None}]
    total = 0
    for cat in categories:
        req = copy.deepcopy(base)
        for where in ("params", "json"):
            if cat.get(where):
                req.setdefault(where, {}).update(expand(cat[where]))
        pages = range(pag.get("max_pages", 50)) if pag else range(1)
        seen = set()
        for i in pages:
            if pag:
                req.setdefault(pag.get("in", "params"), {})[pag["field"]] = pag.get("start", 1) + i * pag.get("step", 1)
            data = fetch(req)
            if debug:
                DEBUG_DIR.mkdir(exist_ok=True)
                (DEBUG_DIR / f"{store}_{cat.get('name') or 'all'}_{i:03d}.json").write_text(json.dumps(data)[:5_000_000])
            found = []
            walk(data, found)
            rows = [normalise(r, cat.get("name") or "") for r in found]
            rows = [r for r in rows if r["name"] and r["price"] is not None and r["product_id"] not in seen]
            if not rows:
                break  # no new products → last page
            seen.update(r["product_id"] for r in rows)
            now = dt.datetime.now().isoformat(timespec="seconds")
            db.save_prices([dict(r, day=day, platform=platform, store=store, url=req["url"], scraped_at=now)
                            for r in rows])
            total += len(rows)
            time.sleep(delay + random.uniform(0, delay))
        print(f"  [{platform}] {cat.get('name') or 'all'}: {len(seen)} products")
    return total


def run(apps, debug=False, delay=1.5):
    db._load_env()
    day = dt.date.today().isoformat()
    results = {}
    for app in apps:
        name = app.get("store", app["platform"].lower())
        t0 = time.time()
        try:
            n = scrape_app(app, day, debug, delay)
            db.log_run(day, app["platform"], name, n, "ok" if n else "empty")
            results[name] = n
        except Exception as e:
            db.log_run(day, app["platform"], name, 0, "error", str(e))
            results[name] = f"error: {e}"
            print(f"  ! {name} failed: {e}")
        print(f"[{app['platform']}/{name}] took {(time.time() - t0) / 60:.1f} min", flush=True)
    return results


def load_apps(path=ROOT / "apps.yaml"):
    if not Path(path).exists():
        return []
    return [a for a in (yaml.safe_load(Path(path).read_text()) or {}).get("apps") or [] if a.get("enabled", True)]


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--debug", action="store_true")
    ap.add_argument("--delay", type=float, default=1.5)
    a = ap.parse_args()
    print(run(load_apps(), debug=a.debug, delay=a.delay))
