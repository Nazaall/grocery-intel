"""
Collect the current catalogues of the four hypermarkets from their own websites.

    python hyper_scrape.py                 # all four
    python hyper_scrape.py lulu city       # some of them

Each store is saved to hyper_data/<store>_<date>.csv with the same columns:
    store, name, category, price, original_price, barcode, in_stock, url, as_of
hyper_match.py --import then loads the newest file per store.

How each site is read (all public listing data the sites' own pages load; no login):
  Lulu    Akinon listing JSON (?format=json), Kuwait catalogue via the site's locale/currency cookies
  City    Akinon listing JSON (?format=json)
  Sultan  the site's /mobile/api/products listing (session + its XSRF cookie, as the web page does)
  Grand   the category page's own "getProducts" call (Next.js server action; its id is read from the
          site's JavaScript each run, because it changes whenever the site is redeployed)
"""
import json
import random
import re
import sys
import time
from datetime import date
from pathlib import Path
from urllib.parse import unquote

import pandas as pd
import requests

OUT = Path(__file__).parent / "hyper_data"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0 Safari/537.36")
COLS = ["store", "name", "category", "price", "original_price", "barcode", "in_stock", "url", "as_of"]


def _session():
    s = requests.Session()
    s.headers["User-Agent"] = UA
    return s


def _req(s, method, url, tries=5, **kw):
    """Request with retries on dropped connections, timeouts, 429 and 5xx."""
    for attempt in range(tries):
        try:
            r = s.request(method, url, timeout=60, **kw)
            if r.status_code not in (429, 500, 502, 503, 504) or attempt == tries - 1:
                r.raise_for_status()
                return r
            why = f"HTTP {r.status_code}"
        except (requests.ConnectionError, requests.Timeout) as e:
            if attempt == tries - 1:
                raise
            why = type(e).__name__
        wait = 10 * 2 ** attempt
        print(f"    ! {why}, retrying in {wait}s", flush=True)
        time.sleep(wait)


def _pause():
    time.sleep(random.uniform(0.4, 1.0))


def _num(x):
    try:
        v = float(x)
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ Akinon (Lulu, City)
AKINON_CAP = 10_000   # an Akinon listing returns at most 100 pages of 100: larger ones must be split


def _akinon(s, store, listings, keep, category, barcode, url_base):
    """Page through each (url, params) listing as JSON, 100 per page, de-duplicating products."""
    rows, seen = [], set()
    for i, (url, params) in enumerate(listings, 1):
        page, pages, got = 1, 1, 0
        while page <= pages:
            d = _req(s, "GET", url, params={**params, "format": "json", "page_size": 100, "page": page}).json()
            pages = min(d["pagination"]["num_pages"], 100)
            if page == 1 and d["pagination"]["total_count"] > AKINON_CAP:
                print(f"    ! {url} {params}: {d['pagination']['total_count']:,} products, only the first "
                      f"{AKINON_CAP:,} can be listed", flush=True)
            for p in d["products"]:
                a = p.get("attributes") or {}
                if p["pk"] in seen or not keep(a):
                    continue
                seen.add(p["pk"])
                price, retail = _num(p.get("price")), _num(p.get("retail_price"))
                rows.append(dict(store=store, name=(p.get("name") or "").strip(), category=category(a),
                                 price=price, original_price=retail if retail and price and retail > price else None,
                                 barcode=barcode(a), in_stock=bool(p.get("in_stock")),
                                 url=url_base + (p.get("absolute_url") or "")))
                got += 1
            page += 1
            _pause()
        if i % 20 == 0 or i == len(listings):
            print(f"  [{store}] listing {i}/{len(listings)}: {len(rows):,} products so far", flush=True)
    return rows


def lulu():
    """Lulu: every grocery / fresh-food leaf category from the site's category sitemap."""
    s = _session()
    for k, v in (("pz-locale", "en-kw"), ("pz-currency", "kwd")):   # Kuwait catalogue and KD prices
        s.cookies.set(k, v, domain="gcc.luluhypermarket.com")
    base = "https://gcc.luluhypermarket.com/en-kw"
    sm = _req(s, "GET", f"{base}/sitemap/categories-1").text
    urls = [u for u in re.findall(r"<loc>([^<]+)</loc>", sm)
            if re.search(r"/en-kw/(grocery|fresh-food)-", u) and "beauty" not in u]
    slugs = [u.rstrip("/").rsplit("/", 1)[-1] for u in urls]
    leaves = [u for u, sl in zip(urls, slugs) if not any(o.startswith(sl + "-") for o in slugs)]
    print(f"  [Lulu] {len(leaves)} leaf categories", flush=True)

    def keep(a):
        return "beauty" not in (a.get("level_2") or "").lower()

    return _akinon(s, "Lulu", [(u, {}) for u in leaves], keep,
                   category=lambda a: a.get("level_3") or a.get("level_2"),
                   barcode=lambda a: a.get("lulu_ean") or (a.get("ean") or "").split(",")[-1] or None,
                   url_base=base)


def city():
    """City: the whole listing by top-level category, split by sub-category where one is too large."""
    s = _session()
    base = "https://www.cityhyper.com"
    skip_l2 = {"Health & Beauty", "Fragrances & Cosmetics"}

    def facet(params, key):
        d = _req(s, "GET", f"{base}/list/", params={**params, "format": "json", "page_size": 1}).json()
        f = [f for f in d["facets"] if f["key"] == key]
        return [(c["value"], c["quantity"]) for c in f[0]["data"]["choices"]] if f else []

    listings = []
    for l1, n in facet({}, "L1"):
        if l1 not in ("Grocery", "Fresh Food", "Fresh"):
            continue
        if n <= AKINON_CAP:
            listings.append((f"{base}/list/", {"attributes_L1": l1}))
        else:
            listings += [(f"{base}/list/", {"attributes_L1": l1, "attributes_L2": l2})
                         for l2, _ in facet({"attributes_L1": l1}, "L2") if l2 not in skip_l2]
    print(f"  [City] {len(listings)} listings", flush=True)
    return _akinon(s, "City", listings, keep=lambda a: a.get("L2") not in skip_l2,
                   category=lambda a: a.get("L3") or a.get("L2"),
                   barcode=lambda a: a.get("barcode") or None, url_base=base)


# ------------------------------------------------------------------ Sultan
SULTAN_SKIP = {"home-living", "promotions-offers", "beauty-wellness"}


def sultan():
    s = _session()
    base = "https://www.sultan-center.com"
    _req(s, "GET", base + "/")
    menu = _req(s, "POST", base + "/mobile/api/menu").json()["menu"]["categories"]
    rows, seen = [], set()
    for top in menu:
        if top.get("category_slug") in SULTAN_SKIP:
            continue
        for cat in top.get("children") or [top]:
            page, total, got = 1, 1, 0
            while (page - 1) * 100 < total:
                body = {"store": 1, "currency": "KD", "sortType": "position", "sortorder": "asc", "categoryid": "",
                        "categorySlug": cat["category_path"], "customer_id": "", "substore_id": "45",
                        "area": "Salmiya", "tower_code": "", "delivery_type": "home_delivery", "pagesize": 100,
                        "version": "", "store_type": "ecom", "currentpage": page, "is_web": 1,
                        "deviceId": "grocintel", "latitude": "", "longitude": "", "isDesktop": "Desktop"}
                hdr = {"x-xsrf-token": unquote(s.cookies.get("XSRF-TOKEN", "")),
                       "accept": "application/json, text/plain, */*", "referer": f"{base}/{cat['category_path']}"}
                d = _req(s, "POST", base + "/mobile/api/products", json=body, headers=hdr).json()
                prods = d.get("products") or {}
                if not isinstance(prods, dict):
                    break
                total = int(prods.get("total") or 0)
                items = prods.get("product_list") or []
                if not items:
                    break
                for p in items:
                    if p["id"] in seen:
                        continue
                    seen.add(p["id"])
                    price, special = _num(p.get("price")), _num(p.get("spclprice"))
                    size = (p.get("product_measurement") or "").strip()
                    name = (p.get("name") or "").strip()
                    if size and not name.lower().endswith(size.lower()):
                        name = f"{name} {size}"
                    on_offer = special is not None and price is not None and special < price
                    rows.append(dict(store="Sultan", name=name, category=cat.get("name"),
                                     price=special if on_offer else price,
                                     original_price=price if on_offer else None, barcode=None,
                                     in_stock=str(p.get("is_in_stock")) == "1",
                                     url=f"{base}/product/{p.get('slug')}"))
                    got += 1
                page += 1
                _pause()
            print(f"  [Sultan] {top['name']} / {cat.get('name')}: {got} products (total so far {len(rows):,})",
                  flush=True)
    return rows


# ------------------------------------------------------------------ Grand
GRAND_SKIP = {"home-appliances-kuwait", "houseware-kuwait", "stationary-kuwait", "all-promotions-kuwait",
              "cups-tubs-kuwait", "disposables-kuwait"}


def _grand_action_id(s, html, base):
    """The server action is created as createServerReference("<id>", ..., "getProducts") in a page chunk."""
    for c in sorted(set(re.findall(r'/_next/static/chunks/[^"\\]+\.js', html)), key=lambda c: "page-" not in c):
        js = _req(s, "GET", base + c).text
        m = re.search(r'createServerReference\)\("([0-9a-f]{30,})",[^)]{0,120}?"getProducts"\)', js)
        if m:
            return m.group(1)
    raise RuntimeError("Grand: could not find the getProducts action id in the site's JavaScript")


def _grand_ids(text):
    """slug -> category id from a page's embedded data (the site writes the pair in either order)."""
    t = text.replace('\\"', '"')
    ids = dict(re.findall(r'"slug":"([a-z0-9-]+)"[^{}]{0,400}?"categoryId":"([0-9a-f]{24})"', t))
    ids.update((s, c) for c, s in re.findall(r'"categoryId":"([0-9a-f]{24})","slug":"([a-z0-9-]+)"', t))
    return ids


def grand():
    s = _session()
    base = "https://kw.grandhyper.com"
    home = _req(s, "GET", base + "/kw/en").text
    slugs = [x for x in dict.fromkeys(re.findall(r'href="/kw/en/categories/([a-z0-9-]+)"', home))
             if x not in GRAND_SKIP]
    first = _req(s, "GET", f"{base}/kw/en/categories/{slugs[0]}").text
    action = _grand_action_id(s, first, base)
    ids = _grand_ids(first)
    print(f"  [Grand] action {action[:10]}..., {len(slugs)} categories ({sum(x in ids for x in slugs)} with ids)",
          flush=True)
    rows, seen = [], set()
    for slug in slugs:
        cid = ids.get(slug)
        if not cid:   # not in the first page's menu tree: read it from the category's own page
            ids.update(_grand_ids(_req(s, "GET", f"{base}/kw/en/categories/{slug}").text))
            cid = ids.get(slug)
        if not cid:
            print(f"  [Grand] {slug}: no category id found, skipped", flush=True)
            continue
        page, pages, got = 1, 1, 0
        name = slug.removesuffix("-kuwait").replace("-", " ").title()
        while page <= pages:
            r = _req(s, "POST", f"{base}/kw/en/categories/{slug}",
                     data=json.dumps([cid, "recommended", "$undefined", page]),
                     headers={"next-action": action, "accept": "text/x-component",
                              "content-type": "text/plain;charset=UTF-8"})
            data = None
            for line in r.text.splitlines():
                if '"products"' in line and '"totalPages"' in line:
                    data = json.loads(line.split(":", 1)[1]).get("data") or {}
                    break
            if not data:
                break
            pages = int(data.get("totalPages") or 1)
            for p in data.get("products") or []:
                if p["id"] in seen:
                    continue
                seen.add(p["id"])
                pr = (p.get("prices") or [{}])[0]
                price = _num(pr.get("price"))
                special = min([_num(x.get("price")) for x in p.get("specialPrices") or [] if _num(x.get("price"))]
                              or [None], key=lambda v: v or 1e9)
                on_offer = special is not None and price is not None and special < price
                bc = p.get("model") if re.fullmatch(r"\d{8,14}", str(p.get("model") or "")) else None
                rows.append(dict(store="Grand", name=(p.get("name") or "").strip(), category=name,
                                 price=special if on_offer else price, original_price=price if on_offer else None,
                                 barcode=bc, in_stock=bool(pr.get("status")) and (pr.get("stock") or 0) > 0,
                                 url=f"{base}/kw/en/product/{(p.get('meta') or {}).get('slug', '')}"))
                got += 1
            page += 1
            _pause()
        print(f"  [Grand] {name}: {got} products (total so far {len(rows):,})", flush=True)
    return rows


STORES = {"lulu": lulu, "city": city, "sultan": sultan, "grand": grand}


def run(stores=None):
    OUT.mkdir(exist_ok=True)
    today = date.today().isoformat()
    results = {}
    for key in stores or STORES:
        t = time.time()
        print(f"[{key}] collecting ...", flush=True)
        try:
            df = pd.DataFrame(STORES[key](), columns=COLS[:-1])
            df = df[df.price.notna() & (df.name != "")]
            df["as_of"] = today
            path = OUT / f"{key}_{today}.csv"
            df.to_csv(path, index=False, encoding="utf-8-sig")
            results[key] = len(df)
            print(f"[{key}] {len(df):,} products -> {path.name} ({(time.time() - t) / 60:.1f} min)", flush=True)
        except Exception as e:  # one store failing must not stop the others
            results[key] = f"error: {e}"
            print(f"[{key}] FAILED: {e}", flush=True)
    return results


def newest(key):
    """Newest saved file for a store, or None."""
    files = sorted(OUT.glob(f"{key}_*.csv"))
    return files[-1] if files else None


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    print(run([a.lower() for a in sys.argv[1:]] or None))
