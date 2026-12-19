"""
Hypermarket catalogues vs the online apps.

    python hyper_match.py --import      # load the hypermarket files from Downloads (once, or when they change)
    python hyper_match.py               # match them against the latest full day of app prices

Sources (in Downloads):
  Lulu    lulu_listing_checkpoint.csv   full catalogue, 1 Sep 2026 (grocery + fresh food kept)
  Grand   products-2026-09-03.xlsx      catalogue with barcodes, 3 Sep 2026
  Cost    wholesale_vs_lulu.xlsx        SAF Kuwait / Al Aqeelah wholesale prices matched to Lulu items
          (High/Medium confidence, margin 0-60% only) -> estimated cost per Lulu pack
City and Sultan prices come from our product list (plan_products), not from a full catalogue.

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
import matching
from categories import group_of

DL = Path.home() / "Downloads"


def _lulu():
    x = pd.read_csv(DL / "lulu_listing_checkpoint.csv").drop_duplicates("product_url")
    x = x[x.category.isin(["Grocery", "Fresh Food"])]
    x["name"] = x.name.str.replace(r"\s*hover image\s*$", "", regex=True).str.strip()
    out = pd.DataFrame({"store": "Lulu", "name": x.name, "category": x.sub_subcategory.fillna(x.subcategory),
                        "price": x.price, "original_price": x.original_price, "barcode": None,
                        "url": x.product_url, "as_of": "2026-09-01"})
    # wholesale cost per Lulu pack
    w = pd.read_excel(DL / "wholesale_vs_lulu.xlsx", sheet_name="Wholesale vs Lulu Margin")
    m = w["Margin % (on Lulu price)"]
    w = w[w["Match Confidence"].isin(["High", "Medium"]) & m.between(0, 0.6)]
    w = w.assign(cost=w["Lulu Price (KWD, after discount)"] * (1 - w["Margin % (on Lulu price)"]))
    w = w.drop_duplicates("Lulu Product URL").set_index("Lulu Product URL")
    out["cost"] = out.url.map(w.cost).round(3)
    out["cost_source"] = out.url.map(w["Wholesale Source"] + ": " + w["Wholesale Item"])
    return out


def _grand():
    x = pd.read_excel(DL / "products-2026-09-03.xlsx")
    x = x[x.is_active != False]  # noqa: E712
    bc = x.image_url.str.extract(r"/products/(\d{8,14})_")[0]
    return pd.DataFrame({"store": "Grand", "name": x.name, "category": x.subcategory_name.fillna(x.category_name),
                         "price": x.price_fils / 1000, "original_price": x.compare_at_price_fils / 1000,
                         "barcode": bc, "url": None, "as_of": "2026-09-03", "cost": None, "cost_source": None})


def import_hyper():
    h = pd.concat([_lulu(), _grand()], ignore_index=True)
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
    apps = pd.read_sql(text("SELECT platform, product_id, name, size, price, barcode FROM prices WHERE day=:d"),
                       eng, params={"d": day}).drop_duplicates(["platform", "product_id"])
    rows = []
    for store, a in hyper.groupby("store"):
        a = a.rename(columns={"hyper_id": "product_id"}).assign(size=None)
        for plat, b in apps.groupby("platform"):
            m = matching.match_pair(a, b)
            bp = b.set_index("product_id")
            rows += [dict(hyper_id=int(r.product_a), platform=plat, product_id=r.product_b,
                          name=bp.at[r.product_b, "name"], price=float(bp.at[r.product_b, "price"]),
                          method=r.method, score=int(r.score)) for r in m.itertuples(index=False)]
    out = pd.DataFrame(rows, columns=["hyper_id", "platform", "product_id", "name", "price", "method", "score"])
    out.insert(0, "day", day)
    with eng.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS hyper_matches (day TEXT, hyper_id INTEGER, platform TEXT, "
                       "product_id TEXT, name TEXT, price REAL, method TEXT, score INTEGER)"))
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
