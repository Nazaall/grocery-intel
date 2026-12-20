"""
Hypermarket catalogues vs the online apps.

    python hyper_match.py --import      # load the newest hypermarket catalogues (after hyper_scrape.py)
    python hyper_match.py               # match them against the latest full day of app prices

Sources: the newest hyper_data/<store>_<date>.csv written by hyper_scrape.py (in-stock products only).
If a store has none yet, the earlier one-off files in Downloads are used:
  Lulu    lulu_kuwait_prices_2026-11-29.csv                 food cupboard, fresh food, household
  Sultan  sultan_center_own_site_prices_2026-12-01.csv      (size column appended to the name)
  City    city_hypermarket_own_site_prices_2026-12-01.csv   grocery + fresh food, in stock only, barcodes
  Grand   grand_hyper_own_site_prices_2026-12-02.csv        barcodes
  Cost    wholesale_vs_lulu.xlsx   SAF Kuwait / Al Aqeelah wholesale prices matched to Lulu items
          (High/Medium confidence, margin 0-60% only) -> estimated cost per Lulu pack, joined by Lulu product id

Tables:
  hyper_products  store, name, category, price, original_price, barcode, url, as_of, cost
  hyper_matches   per day: hypermarket item -> the same product on each app, with the app's price
"""
import argparse
import re
from pathlib import Path

import pandas as pd
from sqlalchemy import text

import db
import hyper_scrape
import matching
from categories import group_of

DL = Path.home() / "Downloads"


FILES = {"Lulu": "lulu_kuwait_prices_2026-11-29.csv",
         "Sultan": "sultan_center_own_site_prices_2026-12-01.csv",
         "City": "city_hypermarket_own_site_prices_2026-12-01.csv",
         "Grand": "grand_hyper_own_site_prices_2026-12-02.csv"}


def _read(store):
    return pd.read_csv(DL / FILES[store], encoding="utf-8-sig", dtype=str)


def _frame(store, x, name, category, url, barcode, as_of):
    return pd.DataFrame({"store": store, "name": name.str.strip(), "category": category,
                         "price": pd.to_numeric(x.price_kwd, errors="coerce"),
                         "original_price": pd.to_numeric(x.get("original_price_kwd"), errors="coerce"),
                         "barcode": barcode, "url": url, "as_of": as_of, "cost": None, "cost_source": None})


def _scraped(store):
    """The newest hyper_scrape.py file for a store (in stock only), or None."""
    f = hyper_scrape.newest(store.lower())
    if f is None:
        return None
    x = pd.read_csv(f, encoding="utf-8-sig", dtype={"barcode": str})
    x = x[x.in_stock.astype(str).str.lower() == "true"].drop_duplicates(["name", "price", "url"])
    print(f"  {store}: {f.name}, {len(x):,} in stock")
    return x.drop(columns="in_stock").assign(cost=None, cost_source=None)


def _lulu():
    out = _scraped("Lulu")
    if out is None:
        x = _read("Lulu").drop_duplicates("product_url")
        out = _frame("Lulu", x, x.product_name, x.category.str.split(" / ").str[-1], x.product_url, None,
                     x.scraped_at.str[:10])
    # wholesale cost per Lulu pack, joined by Lulu product id
    w = pd.read_excel(DL / "wholesale_vs_lulu.xlsx", sheet_name="Wholesale vs Lulu Margin")
    m = w["Margin % (on Lulu price)"]
    w = w[w["Match Confidence"].isin(["High", "Medium"]) & m.between(0, 0.6)]
    w = w.assign(cost=w["Lulu Price (KWD, after discount)"] * (1 - w["Margin % (on Lulu price)"]),
                 pid=w["Lulu Product URL"].str.extract(r"/p/([^/]+)/?")[0])
    w = w.dropna(subset=["pid"]).drop_duplicates("pid").set_index("pid")
    pid = out.url.str.extract(r"/p/([^/]+)/?")[0].str.lower().str.replace("_", "-")
    w.index = w.index.str.lower().str.replace("_", "-")
    w = w[~w.index.duplicated()]
    out["cost"] = pid.map(w.cost).round(3).values
    out["cost_source"] = pid.map(w["Wholesale Source"] + ": " + w["Wholesale Item"]).values
    return out


def _sultan():
    out = _scraped("Sultan")
    if out is not None:
        return out
    x = _read("Sultan").drop_duplicates("product_key")
    size = x["size"].fillna("")
    # append the size unless the name already ends with it
    has = [n.lower().endswith(z.lower()) for n, z in zip(x.product_name, size)]
    name = x.product_name.where((size == "") | pd.Series(has, index=x.index), x.product_name + " " + size)
    return _frame("Sultan", x, name, None, x.product_key, None, x.scraped_on)


def _city():
    out = _scraped("City")
    if out is not None:
        return out
    x = _read("City").drop_duplicates("product_url")
    x = x[(x.in_stock == "yes") & x.category_path.str.match(r"(Grocery|Fresh Food)")]
    x = x[~x.category_path.str.contains("Fragrances|Health & Beauty", regex=True)]
    return _frame("City", x, x.product_name, x.category_path.str.split(" > ").str[-1], x.product_url,
                  x.barcode, x.scraped_on)


def _grand():
    out = _scraped("Grand")
    if out is not None:
        return out
    x = _read("Grand").drop_duplicates(["product_name", "price_kwd"])
    cat = x.category.where(x.category != "(search)").str.split(" > ").str[-1]
    return _frame("Grand", x, x.product_name, cat, None, x.barcode, x.scraped_on)


def import_hyper():
    h = pd.concat([_lulu(), _sultan(), _city(), _grand()], ignore_index=True)
    h = h[h.price > 0]
    h.insert(0, "hyper_id", range(1, len(h) + 1))
    h["group"] = h.category.map(group_of)
    h.to_sql("hyper_products", db.engine(), if_exists="replace", index=False, chunksize=5000, method="multi")
    print(h.groupby("store").agg(products=("name", "size"), with_cost=("cost", "count")).to_string())


def run(day=None):
    db._load_env()
    eng = db.engine()
    if day is None:
        d = pd.read_sql("SELECT day, COUNT(DISTINCT platform) n FROM prices GROUP BY day", eng)
        day = d[d.n == d.n.max()].day.max()
    hyper = pd.read_sql("SELECT hyper_id, store, name, price, barcode FROM hyper_products", eng)
    apps = pd.read_sql(text("SELECT platform, product_id, name, size, price, barcode, category FROM prices WHERE day=:d"),
                       eng, params={"d": day}).drop_duplicates(["platform", "product_id"])
    rows = []
    for store, a in hyper.groupby("store"):
        a = a.rename(columns={"hyper_id": "product_id"}).assign(size=None)
        for plat, b in apps.groupby("platform"):
            m = matching.match_pair(a, b)
            bp = b.set_index("product_id")
            rows += [dict(hyper_id=int(r.product_a), platform=plat, product_id=r.product_b,
                          name=bp.at[r.product_b, "name"], price=float(bp.at[r.product_b, "price"]),
                          app_group=group_of(bp.at[r.product_b, "category"]),
                          method=r.method, score=int(r.score)) for r in m.itertuples(index=False)]
    out = pd.DataFrame(rows, columns=["hyper_id", "platform", "product_id", "name", "price", "app_group",
                                     "method", "score"])
    out.insert(0, "day", day)
    with eng.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS hyper_matches (day TEXT, hyper_id INTEGER, platform TEXT, "
                       "product_id TEXT, name TEXT, price REAL, app_group TEXT, method TEXT, score INTEGER)"))
        c.execute(text("ALTER TABLE hyper_matches ADD COLUMN IF NOT EXISTS app_group TEXT"))
        c.execute(text("DELETE FROM hyper_matches WHERE day=:d"), {"d": day})
    out.to_sql("hyper_matches", eng, if_exists="append", index=False, chunksize=5000, method="multi")
    st = hyper.set_index("hyper_id").store
    print(f"hypermarket matching {day}:")
    print(out.assign(store=out.hyper_id.map(st)).groupby(["store", "platform"]).size().unstack(fill_value=0)
          .to_string())
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--import", dest="do_import", action="store_true")
    ap.add_argument("--day")
    a = ap.parse_args()
    db._load_env()
    if a.do_import:
        import_hyper()
    run(a.day)
