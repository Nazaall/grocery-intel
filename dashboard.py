"""Kuwait grocery prices: daily competitor brief.  Run:  streamlit run dashboard.py"""
import sys
import time
from html import escape
from pathlib import Path

import numpy as np
import pandas as pd
import streamlit as st
from sqlalchemy import text

import db
import matching
from categories import GROUPS, PLATFORM_COLORS, PLATFORM_ORDER, group_of

ROOT = Path(__file__).parent
# Colours come from Streamlit's theme (inherit), so light and dark mode both work.
TEXT, MUTED, LINE = "inherit", "inherit", "rgba(128, 128, 128, 0.28)"
TOL = 0.0005  # prices within half a fils count as the same

st.set_page_config(page_title="Kuwait grocery prices", layout="wide")
st.markdown(f"""<style>
.block-container {{max-width: 1180px; padding-top: 2rem}}
table.brief {{width:100%; border-collapse:collapse; font-size:0.95rem; margin-bottom:0.5rem}}
table.brief th {{text-align:left; color:inherit; opacity:0.65; font-weight:500; font-size:0.8rem; padding:6px 10px;
                 border-bottom:1px solid {LINE}}}
table.brief td {{padding:7px 10px; border-bottom:1px solid {LINE}; color:{TEXT}; vertical-align:top}}
table.brief td.num {{text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap}}
.card {{border:1px solid {LINE}; border-radius:10px; padding:14px 16px; height:100%}}
.card .big {{font-size:1.7rem; font-weight:650; color:{TEXT}; line-height:1.2}}
.card .lbl {{opacity:0.65; font-size:0.8rem}}
.muted {{opacity:0.65}}
.card .small {{color:{TEXT}; font-size:0.9rem; margin-top:8px}}
</style>""", unsafe_allow_html=True)


def _password_ok():
    """If an APP_PASSWORD secret is set, ask for it once per browser session."""
    try:
        want = st.secrets.get("APP_PASSWORD")
    except Exception:  # no secrets file (local run)
        want = None
    if not want or st.session_state.get("authed"):
        return True
    st.title("Kuwait grocery prices")
    pw = st.text_input("Password", type="password")
    if pw and pw == want:
        st.session_state.authed = True
        st.rerun()
    elif pw:
        st.error("Wrong password")
    return False


if not _password_ok():
    st.stop()


# ---------------------------------------------------------------- data

@st.cache_data(ttl=600, show_spinner="Loading prices...")
def load():
    url = db.database_url()
    where = url.split("@")[-1].split("?")[0] if "@" in url else url.split("///")[-1]  # no password
    print(f"[dashboard] loading prices from {where}", file=sys.stderr, flush=True)
    t0 = time.time()
    df = db.read_prices([c for c in db.COLS if c not in ("url", "scraped_at")])
    df["day"] = pd.to_datetime(df["day"])
    df["cat"] = df["category"].fillna(df["page_category"]).fillna("Other")
    src = np.where(df["cat"].eq("Imports"), df["page_category"].fillna(""), df["cat"])  # Talabat "Imports" mixes all
    df["group"] = pd.Series(src, index=df.index).map(group_of)
    df["on_sale"] = df["original_price"].notna() & (df["discount_pct"] > 0)
    print(f"[dashboard] {len(df):,} rows in {time.time() - t0:.1f}s", file=sys.stderr, flush=True)
    return df


@st.cache_data(ttl=600, show_spinner="Loading product matches...")
def load_matches(day):
    m = pd.read_sql(text("SELECT platform_a, platform_b, product_a, product_b FROM matches WHERE day=:d"),
                    db.engine(), params={"d": day})
    if m.empty:  # the daily run normally builds these
        prices = pd.read_sql(text("SELECT platform, product_id, name, size, price, barcode FROM prices "
                                  "WHERE day=:d"), db.engine(), params={"d": day})
        m = matching.build_matches(prices.drop_duplicates(["platform", "product_id"]))
    return m


@st.cache_data(ttl=600, show_spinner="Comparing prices...")
def compare(today, m):
    """One row per real-world product (matched across platforms), with each platform's price."""
    parent = {}

    def find(x):
        while parent.get(x, x) != x:
            parent[x] = parent.get(parent[x], parent[x])
            x = parent[x]
        return x

    for a, pa, b, pb in zip(m.platform_a, m.product_a, m.platform_b, m.product_b):
        ra, rb = find((a, pa)), find((b, pb))
        if ra != rb:
            parent[rb] = ra
    t = today.assign(cluster=[" | ".join(find(k)) for k in zip(today.platform, today.product_id)])
    plats = [p for p in PLATFORM_ORDER if p in set(t.platform)]
    wide = t.pivot_table(index="cluster", columns="platform", values="price", aggfunc="min").reindex(columns=plats)
    meta = (t.assign(o=t.platform.map({p: i for i, p in enumerate(plats)})).sort_values("o")
             .groupby("cluster").agg(product=("name", "first"), group=("group", "first")))
    wide = meta.join(wide)
    wide["n"] = wide[plats].notna().sum(axis=1)
    return wide, plats



@st.cache_data(ttl=600, show_spinner="Loading our product list...")
def load_plan():
    """Our planned range (plan_products) and the apps' prices for it (plan_matches, latest day)."""
    eng = db.engine()
    try:
        plan = pd.read_sql("SELECT * FROM plan_products", eng)
        m = pd.read_sql("SELECT * FROM plan_matches WHERE day = (SELECT MAX(day) FROM plan_matches)", eng)
    except Exception:
        return None, None
    return plan, m


@st.cache_data(ttl=600, show_spinner="Loading hypermarket prices...")
def load_hyper():
    eng = db.engine()
    try:
        h = pd.read_sql("SELECT * FROM hyper_products", eng)
        m = pd.read_sql("SELECT * FROM hyper_matches WHERE day = (SELECT MAX(day) FROM hyper_matches)", eng)
    except Exception:
        return None, None
    return h, m

def dot(p):
    return (f"<span style='color:{PLATFORM_COLORS.get(p, '#888')}'>●</span>&nbsp;"
            f"<span>{escape(p)}</span>")


def html_table(header, rows, num_cols=()):
    th = "".join(f"<th style='text-align:{'right' if i in num_cols else 'left'}'>{h}</th>"
                 for i, h in enumerate(header))
    trs = "".join("<tr>" + "".join(f"<td class='{'num' if i in num_cols else ''}'>{c}</td>"
                                   for i, c in enumerate(r)) + "</tr>" for r in rows)
    st.markdown(f"<table class='brief'><tr>{th}</tr>{trs}</table>", unsafe_allow_html=True)


# ---------------------------------------------------------------- page setup

df = load()
if df.empty:
    st.error("No prices yet. Run `python run_daily.py` first.")
    st.stop()
_plats_per_day = df.groupby("day").platform.nunique()
latest = _plats_per_day[_plats_per_day == _plats_per_day.max()].index.max()  # skip a day still being collected
day_str = latest.date().isoformat()
today = df[df.day == latest]
everything, plats = compare(today[["platform", "product_id", "name", "group", "price"]], load_matches(day_str))
shared = everything[everything.n >= 2].copy()  # sold on 2+ platforms
if shared.empty:
    st.warning("No products matched across platforms yet.")
    st.stop()

present = shared[plats].notna()
lo, hi = shared[plats].min(axis=1), shared[plats].max(axis=1)
is_min = shared[plats].le(lo + TOL, axis=0) & present
above = (shared[plats].div(lo, axis=0) - 1) * 100       # % above the lowest price, per product
premium = above.mean()
cheapest_rate = is_min.sum() / present.sum()
rank = premium.sort_values().index.tolist()            # cheapest platform first

st.title("Kuwait grocery prices")
st.caption(f"Daily brief for {latest:%A %d %B %Y} · Talabat Mart (website), Circle, Fiz and Ninja (apps) · "
           f"{len(shared):,} products sold on two or more platforms compared")
_age = (pd.Timestamp.now(tz="Asia/Kuwait").normalize().tz_localize(None) - latest.normalize()).days
if _age >= 2:
    st.warning(f"These prices are {_age} days old: the daily collection hasn't run since "
               f"{latest:%d %B}. It runs on the laptop, which needs to be on.")

brief, ourlist, hyper_tab, products, deals, catalog = st.tabs(
    ["Daily brief", "Our product list", "Hypermarket vs online", "Compare products", "Offers", "All products"])

# ================================================================ daily brief
with brief:
    # ---- 1. price position
    st.subheader("1. Who is cheapest?")
    st.markdown(f"On the products they have in common, **{rank[0]}** is the cheapest overall and **{rank[-1]}** "
                f"the most expensive: on average **{premium[rank[-1]]:.1f}%** above the lowest price, against "
                f"**{premium[rank[0]]:.1f}%** for {rank[0]}.")
    cols = st.columns(len(rank))
    for i, (c, p) in enumerate(zip(cols, rank)):
        t = today[today.platform == p]
        c.markdown(f"""<div class='card'>
            <div class='lbl'>#{i + 1} cheapest</div>
            <div style='font-weight:600;margin:2px 0 8px'>{dot(p)}</div>
            <div class='big'>+{premium[p]:.1f}%</div>
            <div class='lbl'>above the lowest price, on average</div>
            <div class='small'>Lowest price on <b>{cheapest_rate[p]:.0%}</b> of the products it shares</div>
            <div class='small'>{len(t):,} products · {t.on_sale.mean():.0%} on offer</div>
            </div>""", unsafe_allow_html=True)

    # ---- 2. by category
    st.subheader("2. Who is cheapest in each category?")
    st.caption("How much each platform charges above the lowest price, on average, per category. Cheapest first. "
               "Categories with fewer than 20 products in common are left out.")
    by_g = above.join(shared["group"]).groupby("group")
    n_g, pg = by_g.size(), by_g[plats].mean()
    rows = []
    for g in GROUPS:
        if g not in pg.index or n_g[g] < 20:
            continue
        s = pg.loc[g].dropna().sort_values()
        rows.append([escape(g), f"{n_g[g]:,}", dot(s.index[0]),
                     " &nbsp;&nbsp; ".join(f"{dot(p)} <span class='muted'>+{v:.0f}%</span>"
                                           for p, v in s.iloc[1:].items())])
    html_table(["Category", "Products compared", "Cheapest", "The others: how much dearer on average"], rows,
               num_cols=(1,))

    # ---- 3. changes
    st.subheader("3. What changed since the last run?")
    change_rows, first_day = [], []
    for p in plats:
        cur = today[today.platform == p]
        hist = df[(df.platform == p) & (df.day < latest)].groupby("day").size()
        full = hist[hist >= 0.5 * len(cur)]  # ignore partial or test runs
        if full.empty:
            first_day.append(p)
            continue
        prev = df[(df.platform == p) & (df.day == full.index.max())]
        j = cur.merge(prev, on="product_id", suffixes=("", "_prev"))
        change_rows.append([dot(p), f"{(j.price < j.price_prev - TOL).sum():,}",
                            f"{(j.price > j.price_prev + TOL).sum():,}",
                            f"{(j.on_sale & ~j.on_sale_prev).sum():,}", f"{(~j.on_sale & j.on_sale_prev).sum():,}",
                            f"{len(set(cur.product_id) - set(prev.product_id)):,}"])
    if change_rows:
        html_table(["Platform", "Price cuts", "Price rises", "New offers", "Offers ended", "New products"],
                   change_rows, num_cols=(1, 2, 3, 4, 5))
    if first_day:
        st.info(f"Today is the first full day of data for {', '.join(first_day)}. Price cuts, rises and new "
                "offers will show here from the next daily run.")

    # ---- 4. biggest gaps
    st.subheader("4. Biggest price gaps on the same product")
    st.caption("Same product (same barcode, or same name and pack size) at very different prices: likely loss "
               "leaders on one side, or overpriced lines on the other.")
    gap = shared.assign(gap=(hi - lo) / lo * 100, cheap=is_min.idxmax(axis=1),
                        dear=shared[plats].idxmax(axis=1)).sort_values("gap", ascending=False)
    rows = [[escape(r["product"]), escape(r.group), f"{dot(r.cheap)} &nbsp;{r[r.cheap]:.3f}",
             f"{dot(r.dear)} &nbsp;{r[r.dear]:.3f}", f"+{r.gap:.0f}%"] for _, r in gap.head(10).iterrows()]
    html_table(["Product", "Category", "Cheapest (KD)", "Most expensive (KD)", "Gap"], rows, num_cols=(4,))
    st.caption("More in the Compare products tab.")

    with st.expander("How this is worked out"):
        st.markdown(
            "- Prices are collected every morning at 07:00 from Talabat Mart's website (Salmiya) and the "
            "Circle, Fiz and Ninja apps.\n"
            "- Products are matched across platforms by barcode, or otherwise by name **and** pack size. Pairs "
            "whose prices differ more than 2.5× are treated as different packs and left out.\n"
            "- *Above the lowest price*: for each product, how much more a platform charges than the cheapest "
            "platform selling it, averaged over the products it sells.\n"
            "- *On offer*: the platform shows a crossed-out original price.")

# ================================================================ our product list
with ourlist:
    plan, pm = load_plan()
    if plan is None or plan.empty:
        st.info("No product list loaded yet. Run `python plan_match.py --import Dayli_products.xlsx`.")
    else:
        pplats = [p for p in PLATFORM_ORDER if p in set(pm.platform)]
        wide = pm.pivot_table(index="plan_id", columns="platform", values="price", aggfunc="min").reindex(columns=pplats)
        t = plan.set_index("plan_id").join(wide)
        t["n_apps"] = t[pplats].notna().sum(axis=1)
        vs = t[pplats].div(t.typical_price, axis=0).sub(1).mul(100)   # % vs our hypermarket typical price
        app_lo = t[pplats].min(axis=1)
        t["cheapest_app"] = [", ".join(p for p in pplats if pd.notna(r[p]) and r[p] <= lo + TOL) if pd.notna(lo) else ""
                             for (_, r), lo in zip(t.iterrows(), app_lo)]
        t["best_vs_typ"] = (app_lo / t.typical_price - 1) * 100
        found = int((t.n_apps > 0).sum())
        pm_day = pd.to_datetime(pm.day.max())

        st.subheader("How the apps price the products on our list")
        st.markdown(f"**{found:,} of our {len(t):,} products** are sold on at least one app "
                    f"({(t.n_apps == len(pplats)).sum():,} on all {len(pplats)}). "
                    f"Below, each app's price is compared with the **typical hypermarket price** in our list "
                    f"(Lulu, Sultan, City, Grand).")
        cols = st.columns(len(pplats))
        med = vs.median()
        for c, p in zip(cols, sorted(pplats, key=lambda x: med[x])):
            n = int(t[p].notna().sum())
            below = (t[p] < t.lowest_price - TOL)[t[p].notna()].mean()
            sign = "+" if med[p] >= 0 else ""
            c.markdown(f"""<div class='card'>
                <div style='font-weight:600;margin:2px 0 8px'>{dot(p)}</div>
                <div class='big'>{sign}{med[p]:.0f}%</div>
                <div class='lbl'>vs hypermarket typical price (median)</div>
                <div class='small'>Sells <b>{n:,}</b> of our products ({n / len(t):.0%})</div>
                <div class='small'>Cheaper than the cheapest hypermarket on <b>{below:.0%}</b> of them</div>
                </div>""", unsafe_allow_html=True)

        st.subheader("By category")
        st.caption("Median difference from the hypermarket typical price, for our products each app sells. "
                   "Lower is cheaper.")
        rows = []
        for cat, g in t.groupby("category"):
            v = vs.loc[g.index]
            cells = []
            for p in pplats:
                k = v[p].notna().sum()
                cells.append(f"{v[p].median():+.0f}% <span class='muted'>({k})</span>" if k else "–")
            best = v.median().idxmin() if v.notna().any().any() else None
            rows.append([escape(cat), f"{len(g):,}", f"{(g.n_apps > 0).sum():,}",
                         dot(best) if best else "–", *cells])
        html_table(["Category", "Our products", "On any app", "Cheapest app", *[dot(p) for p in pplats]], rows,
                   num_cols=tuple(range(1, 3)) + tuple(range(4, 4 + len(pplats))))

        st.subheader("Product by product")
        c1, c2, c3, c4 = st.columns([1.8, 1.2, 1, 1.6])
        q = c1.text_input("Search our list", key="pl_q", placeholder="e.g. almarai laban, pampers")
        cg = c2.selectbox("Category", ["All categories"] + sorted(t.category.dropna().unique()), key="pl_c")
        stg = c3.selectbox("Stage", ["All", *sorted(t.stage.dropna().unique())], key="pl_s")
        show = c4.selectbox("Show", ["All our products", "Sold on at least one app", "Not on any app",
                                     "An app is cheaper than every hypermarket",
                                     *[f"Sold on {p}" for p in pplats]], key="pl_show")
        v = t
        for w in q.split():
            v = v[v["product"].str.contains(w, case=False, na=False, regex=False)]
        if cg != "All categories":
            v = v[v.category == cg]
        if stg != "All":
            v = v[v.stage == stg]
        if show == "Sold on at least one app":
            v = v[v.n_apps > 0]
        elif show == "Not on any app":
            v = v[v.n_apps == 0]
        elif show.startswith("An app is cheaper"):
            v = v[v[pplats].min(axis=1) < v.lowest_price - TOL]
        elif show.startswith("Sold on "):
            v = v[v[show.removeprefix("Sold on ")].notna()]
        st.caption(f"{len(v):,} products · app prices from {pm_day:%d %B %Y} · prices in KD · blank = that app "
                   "doesn't sell it · fruit & veg are per kg (or per bunch) and approximate: the app's median "
                   "price for that item")
        out = v.reset_index()[["product", "category", "stage", "typical_price", "lowest_price", "lowest_at",
                               *pplats, "cheapest_app", "best_vs_typ"]]
        st.dataframe(out, hide_index=True, width="stretch", height=560, column_config={
            "product": st.column_config.TextColumn("Product", width="large"), "category": "Category",
            "stage": "Stage",
            "typical_price": st.column_config.NumberColumn("Hypermarket typical", format="%.3f"),
            "lowest_price": st.column_config.NumberColumn("Hypermarket lowest", format="%.3f"),
            "lowest_at": "Lowest at",
            **{p: st.column_config.NumberColumn(p, format="%.3f") for p in pplats},
            "cheapest_app": "Cheapest app",
            "best_vs_typ": st.column_config.NumberColumn("Cheapest app vs typical", format="%+.0f%%")})
        st.download_button("Download this list (CSV)", out.to_csv(index=False).encode("utf-8-sig"),
                           f"our-products-vs-apps-{pm_day:%Y-%m-%d}.csv", "text/csv")

        with st.expander("Check what a product was matched to"):
            pick = st.selectbox("Product", v["product"].tolist()[:2000], key="pl_pick", index=None,
                                placeholder="Choose a product from the list above")
            if pick:
                pid = v.index[v["product"] == pick][0]
                d = pm[pm.plan_id == pid].copy()
                d["how"] = d.method.map({"barcode": "Same barcode", "name": "Same name and size",
                                         "produce": "Median of matching fruit & veg items"})
                st.dataframe(d[["platform", "name", "price", "how"]], hide_index=True, width="stretch",
                             column_config={"platform": "App", "name": "App's product",
                                            "price": st.column_config.NumberColumn("Price", format="%.3f"),
                                            "how": "Matched by"})

# ================================================================ hypermarket vs online
with hyper_tab:
    hp, hm = load_hyper()
    plan, pm = load_plan()
    if hp is None or hp.empty:
        st.info("No hypermarket data loaded yet. Run `python hyper_match.py --import`.")
    else:
        hplats = [p for p in PLATFORM_ORDER if p in set(hm.platform)]
        HYPERS = ["lulu", "sultan", "city", "grand"]

        # ---- 1. premium matrix from our product list (recent prices, all four hypermarkets)
        st.subheader("1. How much more do the apps charge than the hypermarkets?")
        if plan is not None and not plan.empty:
            pk = plan[plan.unit.isna()].set_index("plan_id")
            wide = pm[pm.method != "produce"].pivot_table(index="plan_id", columns="platform", values="price",
                                                           aggfunc="min").reindex(columns=hplats)
            j = pk.join(wide, how="inner")
            rows, overall = [], {}
            for p in hplats:
                cells = []
                for hy in HYPERS:
                    ok = j[p].notna() & j[hy].notna()
                    d = (j.loc[ok, p] / j.loc[ok, hy] - 1) * 100
                    cells.append(f"{d.median():+.1f}% <span class='muted'>({ok.sum()})</span>" if ok.sum() else "–")
                ok = j[p].notna() & j.lowest_price.notna()
                cheaper = (j.loc[ok, p] < j.loc[ok, "lowest_price"] - TOL).mean()
                overall[p] = ((j.loc[ok, p] / j.loc[ok, "typical_price"] - 1) * 100).median()
                rows.append([dot(p), *cells, f"{cheaper:.0%}"])
            hi_p = max(overall, key=overall.get)
            lo_p = min(overall, key=overall.get)
            st.markdown(f"On the same products, the apps are usually a little dearer than the hypermarkets: "
                        f"**{lo_p}** is closest to hypermarket prices ({overall[lo_p]:+.1f}% vs the typical "
                        f"hypermarket price), **{hi_p}** the furthest ({overall[hi_p]:+.1f}%).")
            html_table(["App", "vs Lulu", "vs Sultan", "vs City", "vs Grand",
                        "Cheaper than every hypermarket"], rows, num_cols=(1, 2, 3, 4, 5))
            st.caption("Median difference in price for the same product (same barcode, or same name and size). "
                       "Number of products compared in brackets. Hypermarket prices from our product list; "
                       "packaged goods only.")

        # ---- 2. margins
        st.subheader("2. Margin: hypermarket vs online")
        mm = hm.merge(hp[["hyper_id", "store", "price", "cost", "group"]].rename(columns={"price": "hprice"}),
                      on="hyper_id")
        mc = mm[mm.cost.notna() & (mm.store == "Lulu")].copy()
        if mc.empty:
            st.info("No wholesale costs matched yet.")
        else:
            mc["m_hyper"] = (1 - mc.cost / mc.hprice) * 100
            mc["m_app"] = (1 - mc.cost / mc.price) * 100
            st.markdown("Using **wholesale prices** (SAF Kuwait / Al Aqeelah) as the cost, this is the gross margin "
                        "Lulu makes on a product and what each app makes on the **same** product:")
            cols = st.columns(len(hplats))
            for c, p in zip(cols, hplats):
                g = mc[mc.platform == p]
                if g.empty:
                    continue
                mh, ma = g.m_hyper.median(), g.m_app.median()
                c.markdown(f"""<div class='card'>
                    <div style='font-weight:600;margin:2px 0 8px'>{dot(p)}</div>
                    <div class='big'>{ma:.0f}% <span style='font-size:1rem;font-weight:500' class='muted'>vs {mh:.0f}%</span></div>
                    <div class='lbl'>app margin vs Lulu margin (median)</div>
                    <div class='small'><b>{ma - mh:+.0f} points</b> more margin online</div>
                    <div class='small'>{len(g):,} products with a known cost</div>
                    </div>""", unsafe_allow_html=True)
            st.caption("Estimate. Costs are wholesale list prices from Sept 2026 (a large hypermarket probably buys "
                       "cheaper, so its real margin is higher); Lulu prices are from 1 Sept 2026, app prices are "
                       "current. Only products where the wholesale item clearly matched Lulu's are used.")

        # ---- 3. by category, full catalogues
        st.subheader("3. Where the apps charge the most over hypermarkets")
        mm["diff"] = (mm.price / mm.hprice - 1) * 100
        rows = []
        for grp, g in mm.groupby("group"):
            if len(g) < 30:
                continue
            cells = []
            for p in hplats:
                d = g[g.platform == p]["diff"]
                cells.append(f"{d.median():+.0f}% <span class='muted'>({len(d)})</span>" if len(d) >= 5 else "–")
            rows.append((g["diff"].median(), [escape(grp), f"{g.hyper_id.nunique():,}", *cells,
                                               f"{g['diff'].median():+.0f}%"]))
        rows = [r for _, r in sorted(rows, key=lambda x: -x[0])]
        html_table(["Category", "Hypermarket products matched", *[dot(p) for p in hplats], "All apps"],
                   rows, num_cols=tuple(range(1, 3 + len(hplats))))
        st.caption("Median price difference, app vs hypermarket, on the same product, using the full Lulu and Grand "
                   "catalogues (prices from 1-3 Sept 2026, so part of the gap may be price changes since). "
                   "Highest premium first: these are the categories where a cheaper online store stands out most.")

        # ---- 4. range overlap
        st.subheader("4. How much of the hypermarket range is online?")
        rows = []
        for store, g in hp.groupby("store"):
            sm = mm[mm.store == store]
            cells = [f"{sm[sm.platform == p].hyper_id.nunique() / len(g):.0%}" for p in hplats]
            rows.append([store, f"{len(g):,}", *cells, f"{sm.hyper_id.nunique() / len(g):.0%}"])
        html_table(["Hypermarket", "Grocery products", *[dot(p) for p in hplats], "On any app"], rows,
                   num_cols=tuple(range(1, 3 + len(hplats))))
        st.caption("Share of each hypermarket's grocery catalogue we could find on each app. Apps carry a much "
                   "smaller range, so most hypermarket products are not sold online at all. Matching by name "
                   "misses some products, so treat these shares as a lower bound.")

        # ---- 5. product table
        st.subheader("5. Product by product")
        w = mm.pivot_table(index="hyper_id", columns="platform", values="price", aggfunc="min").reindex(columns=hplats)
        t = hp.set_index("hyper_id").join(w, how="inner")
        lo_app = t[hplats].min(axis=1)
        t["cheapest_app"] = [", ".join(p for p in hplats if pd.notna(r[p]) and r[p] <= lo + TOL)
                             for (_, r), lo in zip(t.iterrows(), lo_app)]
        t["premium"] = (lo_app / t.price - 1) * 100
        t["m_hyper"] = (1 - t.cost / t.price) * 100
        t["m_app"] = (1 - t.cost / lo_app) * 100
        c1, c2, c3, c4 = st.columns([1.8, 0.8, 1.2, 1.6])
        q = c1.text_input("Search", key="hv_q", placeholder="e.g. nido, tide, almarai")
        stv = c2.selectbox("Hypermarket", ["Both", *sorted(t.store.unique())], key="hv_s")
        gv = c3.selectbox("Category", ["All categories", *[g for g in GROUPS if g in set(t.group)]], key="hv_g")
        sv = c4.selectbox("Show", ["All", "Apps cheaper than the hypermarket", "Apps 20%+ dearer",
                                   "Wholesale cost known"], key="hv_show")
        v = t
        for wd in q.split():
            v = v[v["name"].str.contains(wd, case=False, na=False, regex=False)]
        if stv != "Both":
            v = v[v.store == stv]
        if gv != "All categories":
            v = v[v.group == gv]
        if sv.startswith("Apps cheaper"):
            v = v[v.premium < 0]
        elif sv.startswith("Apps 20%"):
            v = v[v.premium >= 20]
        elif sv.startswith("Wholesale"):
            v = v[v.cost.notna()]
        st.caption(f"{len(v):,} hypermarket products also sold on an app · hypermarket prices from "
                   f"{', '.join(sorted(hp.as_of.unique()))} · app prices from {pd.to_datetime(hm.day.max()):%d %B %Y} "
                   "· KD")
        out = v.reset_index()[["name", "store", "group", "price", "cost", *hplats, "cheapest_app", "premium",
                               "m_hyper", "m_app"]]
        st.dataframe(out, hide_index=True, width="stretch", height=520, column_config={
            "name": st.column_config.TextColumn("Hypermarket product", width="large"), "store": "Hypermarket",
            "group": "Category", "price": st.column_config.NumberColumn("Hypermarket price", format="%.3f"),
            "cost": st.column_config.NumberColumn("Wholesale cost", format="%.3f"),
            **{p: st.column_config.NumberColumn(p, format="%.3f") for p in hplats},
            "cheapest_app": "Cheapest app",
            "premium": st.column_config.NumberColumn("Cheapest app vs hypermarket", format="%+.0f%%"),
            "m_hyper": st.column_config.NumberColumn("Hypermarket margin", format="%.0f%%"),
            "m_app": st.column_config.NumberColumn("Cheapest app margin", format="%.0f%%")})
        st.download_button("Download this list (CSV)", out.to_csv(index=False).encode("utf-8-sig"),
                           "hypermarket-vs-online.csv", "text/csv")

# ================================================================ compare products
with products:
    c1, c2, c3 = st.columns([2, 1.2, 1.2])
    q = c1.text_input("Search a product", placeholder="e.g. almarai milk 1L, pepsi, tide")
    grp = c2.selectbox("Category", ["All categories"] + [g for g in GROUPS if g in set(shared.group)])
    focus = c3.selectbox("Show", ["All products"] + [f"Where {p} is not cheapest" for p in plats])
    t = shared.copy()
    t["cheapest"] = [", ".join(p for p, m in zip(plats, row) if m) for row in is_min.itertuples(index=False)]
    t["gap"] = ((hi - lo) / lo * 100).round(1)
    for word in q.split():
        t = t[t["product"].str.contains(word, case=False, na=False, regex=False)]
    if grp != "All categories":
        t = t[t.group == grp]
    if focus != "All products":
        p = focus.removeprefix("Where ").removesuffix(" is not cheapest")
        t = t[t[p].notna() & ~t.cheapest.str.contains(p, regex=False)]
    st.caption(f"{len(t):,} products · prices in KD · gap = most expensive vs cheapest")
    st.dataframe(t[["product", "group", *plats, "cheapest", "gap"]].sort_values("product"), hide_index=True,
                 width="stretch", height=560, column_config={
                     "product": st.column_config.TextColumn("Product", width="large"), "group": "Category",
                     "cheapest": "Cheapest on", "gap": st.column_config.NumberColumn("Gap", format="%.0f%%"),
                     **{p: st.column_config.NumberColumn(p, format="%.3f") for p in plats}})
    st.download_button("Download this list (CSV)", t.to_csv(index=False).encode(), f"compare-{day_str}.csv",
                       "text/csv")

# ================================================================ offers
with deals:
    sale = today[today.on_sale]
    st.subheader("How hard each platform discounts")
    rows = []
    for p in plats:
        s, t = sale[sale.platform == p], today[today.platform == p]
        rows.append([dot(p), f"{len(s):,}", f"{len(s) / len(t):.0%}",
                     f"{s.discount_pct.mean():.0f}%" if len(s) else "–", f"{(s.discount_pct >= 30).sum():,}",
                     escape(", ".join(s.group.value_counts().head(3).index))])
    html_table(["Platform", "Products on offer", "Share of range", "Average discount", "30% off or more",
                "Most offers in"], rows, num_cols=(1, 2, 3, 4))

    st.subheader("Find offers")
    c1, c2, c3 = st.columns([1.2, 1.2, 1])
    pf = c1.multiselect("Platform", plats, placeholder="All platforms")
    gp = c2.selectbox("Category", ["All categories"] + [g for g in GROUPS if g in set(sale.group)], key="og")
    mind = c3.slider("Minimum discount", 0, 70, 20, step=5, format="%d%%")
    s = sale[sale.discount_pct >= mind]
    if pf:
        s = s[s.platform.isin(pf)]
    if gp != "All categories":
        s = s[s.group == gp]
    st.caption(f"{len(s):,} offers")
    st.dataframe(s.sort_values("discount_pct", ascending=False)[
                     ["platform", "group", "name", "price", "original_price", "discount_pct"]],
                 hide_index=True, width="stretch", height=520, column_config={
                     "platform": "Platform", "group": "Category",
                     "name": st.column_config.TextColumn("Product", width="large"),
                     "price": st.column_config.NumberColumn("Price (KD)", format="%.3f"),
                     "original_price": st.column_config.NumberColumn("Was (KD)", format="%.3f"),
                     "discount_pct": st.column_config.NumberColumn("Discount", format="%.0f%%")})
    st.caption("After a few weeks of daily data, this page will also flag products that are always 'on offer' "
               "(likely fake discounts) and rotating promotions.")

# ================================================================ all products
with catalog:
    all_plats = [p for p in PLATFORM_ORDER if p in set(df.platform)]
    sel = st.multiselect("Platforms", all_plats, default=all_plats[:1], key="cat_pl",
                         help="Pick one platform for its full list, or several to compare prices side by side.")
    if not sel:
        st.info("Pick at least one platform.")
    elif len(sel) == 1:  # ---- one platform: its full list
        pl = sel[0]
        own = df[df.platform == pl]
        _n = own.groupby("day").product_id.nunique()
        pday = _n[_n >= 0.5 * _n.max()].index.max()  # this platform's latest full collection (not one mid-run)
        cat = own[own.day == pday].drop_duplicates("product_id")
        c2, c3, c4 = st.columns([1.2, 1.8, 0.8])
        gc = c2.selectbox("Category", ["All categories"] + [g for g in GROUPS if g in set(cat.group)], key="cat_g")
        qq = c3.text_input("Search", placeholder="name or brand", key="cat_q")
        only_sale = c4.toggle("On offer only", key="cat_s")
        if gc != "All categories":
            cat = cat[cat.group == gc]
        for word in qq.split():
            cat = cat[(cat["name"].str.contains(word, case=False, na=False, regex=False))
                      | cat["brand"].fillna("").str.contains(word, case=False, regex=False)]
        if only_sale:
            cat = cat[cat.on_sale]
        cat = cat.sort_values(["group", "cat", "name"])
        st.caption(f"{len(cat):,} products · {pl} · collected {pday:%d %B %Y} · prices in KD")
        cols = ["group", "cat", "name", "brand", "size", "price", "original_price", "discount_pct", "barcode"]
        st.dataframe(cat[cols], hide_index=True, width="stretch", height=600, column_config={
            "group": "Category", "cat": f"{pl} category",
            "name": st.column_config.TextColumn("Product", width="large"), "brand": "Brand", "size": "Size",
            "price": st.column_config.NumberColumn("Price", format="%.3f"),
            "original_price": st.column_config.NumberColumn("Was", format="%.3f"),
            "discount_pct": st.column_config.NumberColumn("Discount", format="%.0f%%"),
            "barcode": "Barcode"})
        st.download_button(f"Download {pl} list (CSV)", cat[cols].to_csv(index=False).encode("utf-8-sig"),
                           f"{pl.lower().replace(' ', '-')}-{pday:%Y-%m-%d}.csv", "text/csv")
    else:  # ---- several platforms: one row per product, a price column per platform
        sp = [p for p in plats if p in sel]
        w = everything[everything[sp].notna().any(axis=1)].copy()
        w["avail"] = w[sp].notna().sum(axis=1)
        c2, c3, c4 = st.columns([1.2, 1.8, 1.4])
        gc = c2.selectbox("Category", ["All categories"] + [g for g in GROUPS if g in set(w.group)], key="cmp_g")
        qq = c3.text_input("Search", placeholder="e.g. nido, pepsi 330ml", key="cmp_q")
        show = c4.selectbox("Show", [f"Sold on all {len(sp)}", "Sold on 2 or more", "Everything"]
                            + [f"Only on {p}" for p in sp], key="cmp_show")
        if gc != "All categories":
            w = w[w.group == gc]
        for word in qq.split():
            w = w[w["product"].str.contains(word, case=False, na=False, regex=False)]
        if show.startswith("Sold on all"):
            w = w[w.avail == len(sp)]
        elif show == "Sold on 2 or more":
            w = w[w.avail >= 2]
        elif show.startswith("Only on "):
            p1 = show.removeprefix("Only on ")
            w = w[w[p1].notna() & (w.avail == 1)]
        lo_s = w[sp].min(axis=1)
        w["cheapest"] = [", ".join(p for p in sp if pd.notna(r[p]) and r[p] <= l + TOL) if r.avail >= 2 else "–"
                         for (_, r), l in zip(w.iterrows(), lo_s)]
        w["saving"] = ((w[sp].max(axis=1) - lo_s) / lo_s * 100).where(w.avail >= 2).round(0)
        w["avail_txt"] = w.avail.astype(str) + f" of {len(sp)}"
        w = w.sort_values(["group", "product"])
        st.caption(f"{len(w):,} products · {', '.join(sp)} · {latest:%d %B %Y} · prices in KD · "
                   "a blank price means that platform doesn't sell it")
        out = w[["product", "group", *sp, "cheapest", "saving", "avail_txt"]]
        st.dataframe(out, hide_index=True, width="stretch", height=600, column_config={
            "product": st.column_config.TextColumn("Product", width="large"), "group": "Category",
            **{p: st.column_config.NumberColumn(p, format="%.3f") for p in sp},
            "cheapest": "Cheapest on",
            "saving": st.column_config.NumberColumn("Dearest vs cheapest", format="+%.0f%%"),
            "avail_txt": "Sold on"})
        st.download_button("Download this comparison (CSV)", out.to_csv(index=False).encode("utf-8-sig"),
                           f"compare-{'-'.join(p.split()[0].lower() for p in sp)}-{latest:%Y-%m-%d}.csv",
                           "text/csv")
