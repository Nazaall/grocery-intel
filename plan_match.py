"""
Our own product plan (Dayli_products.xlsx) compared with the apps.

    python plan_match.py --import "C:/Users/.../Dayli_products.xlsx"   # load / replace the plan
    python plan_match.py                                               # match the latest full day
    python plan_match.py --day 2026-12-16

Tables:
  plan_products  one row per planned product (name, category, hypermarket prices, barcode)
  plan_matches   per day, per plan product and platform: the app's price for it
                 (packaged goods: same barcode, or same name and pack size;
                  fresh produce priced per kg: the app's median price per kg for that fruit/vegetable)
"""
import argparse
import re

import pandas as pd
from sqlalchemy import text

import db
import matching
from categories import group_of

PLAN_COLS = {"Product": "product", "Category": "category", "Type": "type", "Stage": "stage",
             "Typical price (KD)": "typical_price", "Lowest price (KD)": "lowest_price", "Lowest at": "lowest_at",
             "Lulu (KD)": "lulu", "Sultan (KD)": "sultan", "City (KD)": "city", "Grand (KD)": "grand",
             "Barcode": "barcode"}


def import_plan(path):
    x = pd.read_excel(path, sheet_name="All products", dtype={"Barcode": str})
    x = x[list(PLAN_COLS)].rename(columns=PLAN_COLS)
    x.insert(0, "plan_id", range(1, len(x) + 1))
    x["unit"] = x["product"].str.extract(r"\(price per (kg|pack or bunch)\)", expand=False)
    x.to_sql("plan_products", db.engine(), if_exists="replace", index=False)
    print(f"plan: {len(x):,} products imported")


# ------------------------------------------------------------------ fresh produce (per kg)

def _singular(w):
    for suf, rep in (("ies", "y"), ("oes", "o"), ("es", "e"), ("s", "")):
        if w.endswith(suf) and len(w) > 4:
            return w[: -len(suf)] + rep
    return w


def produce_terms(product):
    """'White & yellow onions (price per kg)' -> [['white','onion'], ['yellow','onion']]"""
    core = re.sub(r"\(.*?\)", "", product).split(",")[0].lower().strip()
    parts = [p.strip() for p in core.split("&")]
    last = parts[-1].split()
    out = []
    for p in parts:
        w = p.split()
        if len(w) == 1 and len(last) > 1 and p is not parts[-1]:
            w = w + last[1:]  # 'sweet & rock melon' -> 'sweet melon'
        out.append([_singular(t) for t in w])
    return out


def _words(name):
    return {_singular(t) for t in re.findall(r"[a-z]+", (name or "").lower())}


def produce_prices(plan_row, fv):
    """Median price (per kg, or per item for 'pack or bunch') per platform for one produce line."""
    alts = produce_terms(plan_row["product"])
    hit = fv[[any(all(t in w for t in alt) for alt in alts) for w in fv.words]]
    if plan_row["unit"] == "kg":
        hit = hit[hit.grams.notna()].assign(unit_price=lambda d: d.price / d.grams * 1000)
    else:
        hit = hit.assign(unit_price=hit.price)
    rows = []
    for plat, g in hit.groupby("platform"):
        g = g.sort_values("unit_price")
        mid = g.iloc[len(g) // 2]
        rows.append(dict(plan_id=plan_row["plan_id"], platform=plat, product_id=mid.product_id, name=mid["name"],
                         price=round(float(g.unit_price.median()), 3), method="produce", score=len(g)))
    return rows


def _grams(name):
    g = [v for u, v in matching.sizes(name) if u == "g"]
    if g:
        return g[0]
    return 1000.0 if re.search(r"per\s*k(ilo|g)", (name or "").lower()) else None


# ------------------------------------------------------------------ matching

def latest_full_day(eng):
    d = pd.read_sql("SELECT day, COUNT(DISTINCT platform) n FROM prices GROUP BY day", eng)
    return d[d.n == d.n.max()].day.max()


def run(day=None):
    db._load_env()
    eng = db.engine()
    day = day or latest_full_day(eng)
    plan = pd.read_sql("SELECT * FROM plan_products", eng)
    prices = pd.read_sql(text("SELECT platform, product_id, name, size, price, barcode, category, page_category "
                              "FROM prices WHERE day=:d"), eng, params={"d": day})
    prices = prices.drop_duplicates(["platform", "product_id"])
    cat = prices.category.fillna(prices.page_category).fillna("")
    prices["group"] = [group_of(pc if c == "Imports" else c) for c, pc in zip(cat, prices.page_category.fillna(""))]

    rows = []
    # packaged goods: reuse the platform-to-platform matcher, with the plan as one side
    packed = plan[plan.unit.isna()]
    a = pd.DataFrame({"product_id": packed.plan_id, "name": packed["product"], "barcode": packed.barcode,
                      "price": packed.typical_price, "size": None})
    for plat, b in prices.groupby("platform"):
        m = matching.match_pair(a, b[["product_id", "name", "size", "price", "barcode"]])
        bp = b.set_index("product_id")
        for r in m.itertuples(index=False):
            rows.append(dict(plan_id=int(r.product_a), platform=plat, product_id=r.product_b,
                             name=bp.at[r.product_b, "name"], price=float(bp.at[r.product_b, "price"]),
                             method=r.method, score=int(r.score)))
    # fresh produce: per kg (or per bunch) from the apps' fruit & veg
    fv = prices[prices.group == "Fruits & Vegetables"].copy()
    fv["words"] = fv.name.map(_words)
    fv["grams"] = [_grams(matching.full_name(n, s)) for n, s in zip(fv.name, fv["size"])]
    for _, p in plan[plan.unit.notna()].iterrows():
        rows += produce_prices(p, fv)

    out = pd.DataFrame(rows, columns=["plan_id", "platform", "product_id", "name", "price", "method", "score"])
    out.insert(0, "day", day)
    with eng.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS plan_matches (day TEXT, plan_id INTEGER, platform TEXT, "
                       "product_id TEXT, name TEXT, price REAL, method TEXT, score INTEGER)"))
        c.execute(text("DELETE FROM plan_matches WHERE day=:d"), {"d": day})
    out.to_sql("plan_matches", eng, if_exists="append", index=False, chunksize=5000, method="multi")
    found = out.plan_id.nunique()
    print(f"plan matching {day}: {found:,} of {len(plan):,} planned products found on at least one app")
    print(out.groupby(["platform", "method"]).size().unstack(fill_value=0).to_string())
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--import", dest="xlsx")
    ap.add_argument("--day")
    a = ap.parse_args()
    if a.xlsx:
        db._load_env()
        import_plan(a.xlsx)
    run(a.day)
