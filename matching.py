"""
Find the same product on different platforms, once a day, and store the pairs in the `matches` table
so the dashboard doesn't have to.

1. Same barcode (exact).
2. Otherwise the closest name (RapidFuzz token_sort_ratio >= 90), and the pack size must agree:
   when both names state a size, the sizes must be equal; when either doesn't, the score must be >= 95.
Each product is matched at most once per other platform (best score wins).

    python matching.py                # latest day
    python matching.py --day 2026-12-16
"""
import argparse
import itertools
import re

import numpy as np
import pandas as pd
from rapidfuzz import fuzz, process
from sqlalchemy import text

import db

NAME_CUTOFF = 90
NO_SIZE_CUTOFF = 95
MAX_PRICE_RATIO = 2.5  # a bigger price gap almost always means a different pack (single vs case)

_UNITS = {"kg": ("g", 1000), "g": ("g", 1), "gm": ("g", 1), "gms": ("g", 1), "gr": ("g", 1), "gram": ("g", 1),
          "grams": ("g", 1), "l": ("ml", 1000), "ltr": ("ml", 1000), "litre": ("ml", 1000), "liter": ("ml", 1000),
          "lt": ("ml", 1000), "cl": ("ml", 10), "ml": ("ml", 1), "pcs": ("pack", 1), "pc": ("pack", 1),
          "pieces": ("pack", 1), "piece": ("pack", 1), "s": ("pack", 1), "rolls": ("pack", 1), "roll": ("pack", 1)}
SIZE_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(" + "|".join(sorted(_UNITS, key=len, reverse=True)) + r")\b")
PACK_RE = re.compile(r"\b(\d+)\s*[x×]\s*(?=\d)|\b[x×]\s*(\d+)\b")


def norm_name(s):
    s = (s or "").lower().replace("×", "x")
    return re.sub(r"[^a-z0-9.x ]", " ", s).strip()


def sizes(name):
    """Normalised size tokens in a product name, e.g. 'Milk 2 x 1L' -> {('ml', 1000), ('pack', 2)}."""
    s = (name or "").lower()
    out = set()
    for num, unit in SIZE_RE.findall(s):
        base, mult = _UNITS[unit]
        out.add((base, round(float(num.replace(",", ".")) * mult, 1)))
    for a, b in PACK_RE.findall(s):
        n = int(a or b)
        if n > 1:
            out.add(("pack", n))
    return frozenset(out)


def norm_barcode(b):
    b = re.sub(r"\D", "", str(b or ""))
    if len(b) < 8:
        return None
    return b.lstrip("0") or None


def full_name(name, size):
    """Name plus the separate size field when the name doesn't already state it (Fiz keeps size apart)."""
    name = name or ""
    if size and not sizes(name):
        return f"{name} {size}"
    return name


def match_pair(a, b):
    """a, b: one platform's products for one day. Returns DataFrame(product_a, product_b, method, score)."""
    rows = []
    a = a.assign(name=[full_name(n, s) for n, s in zip(a.name, a["size"])]) if "size" in a else a
    b = b.assign(name=[full_name(n, s) for n, s in zip(b.name, b["size"])]) if "size" in b else b
    a = a.assign(bc=a.barcode.map(norm_barcode))
    b = b.assign(bc=b.barcode.map(norm_barcode))
    # 1) barcode
    ab = a.dropna(subset=["bc"]).drop_duplicates("bc")
    bb = b.dropna(subset=["bc"]).drop_duplicates("bc")
    j = ab.merge(bb, on="bc", suffixes=("_a", "_b"))
    # some platforms sell a case under the single item's barcode: the stated sizes must agree too
    same = [not (x and y and x != y) for x, y in zip(j.name_a.map(sizes), j.name_b.map(sizes))]
    j = j.loc[pd.Series(same, index=j.index, dtype=bool)]
    rows += [(pa, pb, "barcode", 100) for pa, pb in zip(j.product_id_a, j.product_id_b)]
    used_a, used_b = set(j.product_id_a), set(j.product_id_b)
    # 2) names, for products without a barcode match
    ra, rb = a[~a.product_id.isin(used_a)], b[~b.product_id.isin(used_b)]
    if len(ra) and len(rb):
        ka, kb = ra.name.map(norm_name).tolist(), rb.name.map(norm_name).tolist()
        sa, sb = ra.name.map(sizes).tolist(), rb.name.map(sizes).tolist()
        ida, idb = ra.product_id.tolist(), rb.product_id.tolist()
        cand = []
        for s0 in range(0, len(ka), 2000):
            sc = process.cdist(ka[s0:s0 + 2000], kb, scorer=fuzz.token_sort_ratio,
                               score_cutoff=NAME_CUTOFF, dtype=np.uint8, workers=-1)
            best = sc.argmax(axis=1)
            for i, (bi, score) in enumerate(zip(best, sc[np.arange(len(best)), best])):
                if score < NAME_CUTOFF:
                    continue
                x, y = sa[s0 + i], sb[bi]
                if (x and y and x != y) or ((not x or not y) and score < NO_SIZE_CUTOFF):
                    continue
                cand.append((ida[s0 + i], idb[bi], "name", int(score)))
        c = pd.DataFrame(cand, columns=["product_a", "product_b", "method", "score"])
        c = c.sort_values("score", ascending=False).drop_duplicates("product_b")  # one-to-one
        rows += list(c.itertuples(index=False, name=None))
    out = pd.DataFrame(rows, columns=["product_a", "product_b", "method", "score"])
    pa = a.drop_duplicates("product_id").set_index("product_id").price
    pb = b.drop_duplicates("product_id").set_index("product_id").price
    ratio = out.product_a.map(pa) / out.product_b.map(pb)
    return out[ratio.between(1 / MAX_PRICE_RATIO, MAX_PRICE_RATIO)].reset_index(drop=True)


def build_matches(prices):
    """prices: one day's rows (all platforms). Returns the matches table for that day."""
    out = []
    plats = sorted(prices.platform.unique())
    for pa, pb in itertools.combinations(plats, 2):
        m = match_pair(prices[prices.platform == pa], prices[prices.platform == pb])
        m.insert(0, "platform_b", pb)
        m.insert(0, "platform_a", pa)
        out.append(m)
    cols = ["platform_a", "platform_b", "product_a", "product_b", "method", "score"]
    return pd.concat(out, ignore_index=True)[cols] if out else pd.DataFrame(columns=cols)


def run(day=None):
    db._load_env()
    eng = db.engine()
    with eng.begin() as c:
        day = day or c.execute(text("SELECT MAX(day) FROM prices")).scalar()
    prices = pd.read_sql(text("SELECT platform, product_id, name, size, price, barcode FROM prices WHERE day=:d"),
                         eng, params={"d": day})
    prices = prices.drop_duplicates(["platform", "product_id"])
    m = build_matches(prices)
    m.insert(0, "day", day)
    with eng.begin() as c:
        c.execute(text("DELETE FROM matches WHERE day=:d"), {"d": day})
    m.to_sql("matches", eng, if_exists="append", index=False, chunksize=5000, method="multi")
    summary = m.groupby(["platform_a", "platform_b", "method"]).size().unstack(fill_value=0)
    print(f"matches for {day}: {len(m):,}\n{summary}")
    return len(m)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--day")
    run(ap.parse_args().day)
