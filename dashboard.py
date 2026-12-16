"""Kuwait grocery competitor intelligence.  Run:  streamlit run dashboard.py"""
import itertools
import re
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from rapidfuzz import fuzz, process
from sqlalchemy import text

import db
import matching
from categories import GROUPS, PLATFORM_COLORS, PLATFORM_ORDER, group_of

ROOT = Path(__file__).parent
BASELINE = ROOT / "baseline.csv"
TEXT, MUTED, GRID = "#191919", "#666666", "#e6e6e6"
TOL = 0.0005  # prices within half a fils count as the same

st.set_page_config(page_title="Kuwait grocery intel", layout="wide")


# ---------------------------------------------------------------- data

@st.cache_data(ttl=600, show_spinner="Loading prices from the database...")
def load():
    url = db.database_url()
    where = url.split("@")[-1].split("?")[0] if "@" in url else url.split("///")[-1]  # no password
    print(f"[dashboard] loading prices from {where}", file=sys.stderr, flush=True)
    t0 = time.time()
    # url and scraped_at are not shown; leaving them out makes the online load much smaller
    df = db.read_prices([c for c in db.COLS if c not in ("url", "scraped_at")])
    df["day"] = pd.to_datetime(df["day"])
    df["cat"] = df["category"].fillna(df["page_category"]).fillna("Other")
    # Talabat's "Imports" mixes everything: group those by their subcategory instead
    src = np.where(df["cat"].eq("Imports"), df["page_category"].fillna(""), df["cat"])
    df["group"] = pd.Series(src, index=df.index).map(group_of)
    df["on_sale"] = df["original_price"].notna() & (df["discount_pct"] > 0)
    print(f"[dashboard] {len(df):,} rows in {time.time() - t0:.1f}s", file=sys.stderr, flush=True)
    return df


@st.cache_data(ttl=600, show_spinner="Loading product matches...")
def load_matches(day):
    m = pd.read_sql(text("SELECT platform_a, platform_b, product_a, product_b, method FROM matches WHERE day=:d"),
                    db.engine(), params={"d": day})
    if m.empty:  # not built yet for this day (the daily run builds it): do it here, once
        prices = pd.read_sql(text("SELECT platform, product_id, name, size, price, barcode FROM prices "
                                  "WHERE day=:d"), db.engine(), params={"d": day})
        m = matching.build_matches(prices.drop_duplicates(["platform", "product_id"]))
    return m


@st.cache_data(ttl=600, show_spinner="Comparing prices across platforms...")
def compare(today, m):
    """Group matched products into one row per real-world product, with each platform's price."""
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
    plats = [p for p in PLATFORM_ORDER if p in set(t.platform)] + sorted(set(t.platform) - set(PLATFORM_ORDER))
    wide = t.pivot_table(index="cluster", columns="platform", values="price", aggfunc="min").reindex(columns=plats)
    meta = (t.assign(o=t.platform.map({p: i for i, p in enumerate(plats)})).sort_values("o")
             .groupby("cluster").agg(product=("name", "first"), group=("group", "first")))
    wide = meta.join(wide)
    wide["platforms"] = wide[plats].notna().sum(axis=1)
    shared = wide[wide.platforms >= 2].copy()
    lo, hi = shared[plats].min(axis=1), shared[plats].max(axis=1)
    shared["cheapest"] = [", ".join(p for p in plats if pd.notna(r[p]) and r[p] <= lo_ + TOL)
                          for (_, r), lo_ in zip(shared.iterrows(), lo)]
    shared["gap_%"] = ((hi - lo) / lo * 100).round(1)
    return wide, shared, plats


def wins(shared, plats):
    """Per product: 1 for the cheapest platform (split evenly on ties), NaN where not sold."""
    lo = shared[plats].min(axis=1)
    is_min = shared[plats].le(lo + TOL, axis=0) & shared[plats].notna()
    return is_min.div(is_min.sum(axis=1), axis=0).where(shared[plats].notna())


# ---------------------------------------------------------------- chart helpers

def style(fig, height, **kw):
    fig.update_layout(height=height, margin=dict(l=8, r=8, t=8, b=8), plot_bgcolor="white", paper_bgcolor="white",
                      font=dict(family="Arial, sans-serif", size=13, color=TEXT), bargap=0.35,
                      legend=dict(orientation="h", y=1.02, yanchor="bottom", x=0, title=None),
                      hoverlabel=dict(bgcolor="white", font_color=TEXT), **kw)
    fig.update_xaxes(showgrid=True, gridcolor=GRID, zeroline=False, tickfont=dict(color=MUTED))
    fig.update_yaxes(showgrid=False, tickfont=dict(color=TEXT))
    return fig


def platform_bars(values, fmt, hover, height=220, xrange=None):
    """One horizontal bar per platform, in the platform's colour, value printed at the end."""
    values = values.dropna()
    fig = go.Figure(go.Bar(
        x=values.values, y=values.index, orientation="h",
        marker=dict(color=[PLATFORM_COLORS.get(p, "#888") for p in values.index], line=dict(color="white", width=2)),
        text=[fmt(v) for v in values.values], textposition="outside", textfont=dict(color=TEXT),
        hovertemplate=hover + "<extra></extra>", cliponaxis=False))
    fig.update_yaxes(autorange="reversed")
    if xrange:
        fig.update_xaxes(range=xrange)
    return style(fig, height, showlegend=False)


def heat(table, fmt, colorscale, hover, height):
    z = table.values.astype(float)
    fig = go.Figure(go.Heatmap(
        z=z, x=table.columns, y=table.index, colorscale=colorscale, showscale=False, xgap=2, ygap=2,
        text=[[fmt(v) for v in row] for row in z], texttemplate="%{text}", hoverongaps=False,
        hovertemplate=hover + "<extra></extra>"))
    fig.update_yaxes(autorange="reversed")
    fig.update_xaxes(side="top", showgrid=False)
    return style(fig, height)


def dot(p):
    return f"<span style='color:{PLATFORM_COLORS.get(p, '#888')};font-size:1.1em'>●</span> {p}"


BLUES = [[0, "#f3f8fe"], [1, "#1c5fb0"]]          # sequential: one hue, light -> dark
AMBERS = [[0, "#fff8eb"], [1, "#b86e00"]]


# ---------------------------------------------------------------- page

df = load()
if df.empty:
    st.error("No prices yet. Run `python run_daily.py` first.")
    st.stop()
days = sorted(df["day"].unique())
latest = days[-1]
prev = days[-2] if len(days) > 1 else None
day_str = pd.Timestamp(latest).date().isoformat()

all_plats = [p for p in PLATFORM_ORDER if p in set(df.platform)] + sorted(set(df.platform) - set(PLATFORM_ORDER))
with st.sidebar:
    st.header("Filters")
    platforms = st.multiselect("Platforms", all_plats, all_plats)
    groups = st.multiselect("Categories", [g for g in GROUPS if g in set(df.group)], placeholder="All categories")
    st.caption("Talabat Mart: website (Salmiya). Circle, Fiz, Ninja: their apps. Collected daily at 07:00.")

df = df[df.platform.isin(platforms)]
if groups:
    df = df[df.group.isin(groups)]
today = df[df.day == latest]
if today.empty:
    st.warning("Nothing to show for these filters.")
    st.stop()

m = load_matches(day_str)
m = m[m.platform_a.isin(platforms) & m.platform_b.isin(platforms)]
wide, shared, plats = compare(today[["platform", "product_id", "name", "group", "price"]], m)

st.title("Kuwait grocery intel")
st.caption(f"Prices on {pd.Timestamp(latest):%d %b %Y} · {len(plats)} platforms · {len(today):,} listings · "
           f"{len(shared):,} products found on two or more platforms · {len(days)} day(s) of history")

tabs = st.tabs(["Market overview", "Price comparison", "Deals", "Catalogue", "Discount behaviour", "Margin vs baseline"])

# ================================================================ 1. overview
with tabs[0]:
    # ---- platform cards
    w = wins(shared, plats) if len(shared) else pd.DataFrame(columns=plats)
    cols = st.columns(len(plats))
    for c, p in zip(cols, plats):
        t = today[today.platform == p]
        sold_shared = w[p].notna().sum() if p in w else 0
        excl = (wide.loc[wide[p].notna(), "platforms"] == 1).mean() if p in wide else np.nan
        avg_disc = f"{t.loc[t.on_sale, 'discount_pct'].mean():.0f}%" if t.on_sale.any() else "–"
        stats = [("Products", f"{len(t):,}"), ("On offer", f"{t.on_sale.mean():.0%}"),
                 ("Median price", f"{t.price.median():.3f} KD"), ("Avg discount", avg_disc)]
        cells = "".join(f"<div><div style='color:{MUTED};font-size:0.8rem'>{k}</div>"
                        f"<div style='font-size:1.35rem;font-weight:600;color:{TEXT}'>{v}</div></div>" for k, v in stats)
        with c.container(border=True):
            st.markdown(f"<div style='font-weight:600;margin-bottom:6px'>{dot(p)}</div>"
                        f"<div style='display:grid;grid-template-columns:1fr 1fr;gap:8px 12px'>{cells}</div>",
                        unsafe_allow_html=True)
            st.caption(f"{excl:.0%} of its range not found on the other platforms · "
                       f"{sold_shared:,} products to compare")

    if len(shared) == 0:
        st.info("No products matched across platforms for this selection.")
    else:
        present = shared[plats].notna()
        lo = shared[plats].min(axis=1)
        cheapest_rate = (shared[plats].le(lo + TOL, axis=0) & present).sum() / present.sum()
        premium = ((shared[plats].div(lo, axis=0) - 1) * 100).mean()
        sizes_ = today.groupby("platform").size().reindex(plats)
        offer_rate = today.groupby("platform").on_sale.mean().reindex(plats)
        w_cat = w.join(shared["group"]).groupby("group")
        cat_share = w_cat[plats].sum()
        cat_share = cat_share[w_cat.size() >= 30]
        cat_share = cat_share.div(cat_share.sum(axis=1), axis=0)
        lead = [f"{g} ({cat_share.loc[g].idxmax()}, {cat_share.loc[g].max():.0%})" for g in GROUPS if g in cat_share.index]
        findings = [
            f"**Lowest prices most often:** {cheapest_rate.idxmax()}, cheapest on {cheapest_rate.max():.0%} of the "
            f"products it shares with others.",
            f"**Most expensive overall:** {premium.idxmax()}, on average {premium.max():.1f}% above the cheapest "
            f"platform (closest to cheapest: {premium.idxmin()}, +{premium.min():.1f}%).",
            f"**Widest range:** {sizes_.idxmax()} with {sizes_.max():,} products; "
            f"**most on offer:** {offer_rate.idxmax()} ({offer_rate.max():.0%} of products).",
        ]
        if lead:
            findings.append("**Category price leaders** (share of products where cheapest): " + "; ".join(lead))
        with st.container(border=True):
            st.markdown("#### Key findings\n" + "\n".join(f"- {f}" for f in findings))

        # ---- who is cheapest
        st.subheader("Who is cheapest?")
        st.caption(f"Based on {len(shared):,} products sold on two or more platforms, matched by barcode or by "
                   "name and pack size. Same-price ties are shared.")
        c1, c2 = st.columns(2)
        with c1:
            st.markdown("**How often each platform has the lowest price** (of the products it shares)")
            st.plotly_chart(platform_bars(cheapest_rate * 100, lambda v: f"{v:.0f}%",
                                          "%{y}: cheapest on %{x:.0f}% of shared products", xrange=[0, 100]),
                            width="stretch", config={"displayModeBar": False})
        with c2:
            st.markdown("**Average price above the cheapest platform** (0% = always cheapest)")
            st.plotly_chart(platform_bars(premium, lambda v: f"+{v:.1f}%",
                                          "%{y}: on average %{x:.1f}% above the lowest price",
                                          xrange=[0, max(5, premium.max() * 1.25)]),
                            width="stretch", config={"displayModeBar": False})

        # ---- cheapest by category
        st.subheader("Cheapest platform by category")
        st.caption("Share of each category's shared products where the platform has the lowest price. "
                   "Number of shared products in brackets.")
        wg = w.join(shared["group"]).groupby("group")
        share = wg[plats].sum()
        n = wg.size()
        share = share.div(share.sum(axis=1), axis=0) * 100
        order = [g for g in GROUPS if g in share.index and n[g] >= 10]
        share, n = share.loc[order], n.loc[order]
        labels = [f"{g} ({n[g]:,})" for g in order]
        fig = go.Figure()
        for p in plats:
            v = share[p].fillna(0)
            fig.add_bar(y=labels, x=v, name=p, orientation="h",
                        marker=dict(color=PLATFORM_COLORS.get(p, "#888"), line=dict(color="white", width=2)),
                        text=[f"{x:.0f}%" if x >= 8 else "" for x in v], textposition="inside",
                        insidetextanchor="middle", textfont=dict(color="white", size=12),
                        hovertemplate=f"{p}<br>%{{y}}: cheapest on %{{x:.0f}}%<extra></extra>")
        fig.update_layout(barmode="stack", legend_traceorder="normal")
        fig.update_yaxes(autorange="reversed")
        fig.update_xaxes(range=[0, 100], ticksuffix="%")
        st.plotly_chart(style(fig, 60 + 34 * len(order)), width="stretch", config={"displayModeBar": False})

        # ---- head to head
        st.subheader("Head to head")
        st.caption("Each pair of platforms on the products they both sell. Price difference = how much more "
                   "the second platform charges on average (negative = cheaper).")
        rows = []
        for a, b in itertools.combinations(plats, 2):
            both = shared[[a, b]].dropna()
            if len(both) < 5:
                continue
            d = both[b] - both[a]
            rows.append({"Platform A": a, "Platform B": b, "Products in common": len(both),
                         "A cheaper": (d > TOL).mean(), "Same price": (d.abs() <= TOL).mean(),
                         "B cheaper": (d < -TOL).mean(), "B vs A price": (d / both[a]).mean()})
        if rows:
            h = pd.DataFrame(rows)
            st.dataframe(h, hide_index=True, width="stretch", column_config={
                "Products in common": st.column_config.NumberColumn(format="%d"),
                "A cheaper": st.column_config.ProgressColumn(format="percent", min_value=0, max_value=1),
                "Same price": st.column_config.ProgressColumn(format="percent", min_value=0, max_value=1),
                "B cheaper": st.column_config.ProgressColumn(format="percent", min_value=0, max_value=1),
                "B vs A price": st.column_config.NumberColumn(format="percent")})

        # ---- price level by category
        st.subheader("Price level by category")
        st.caption("Average price above the cheapest platform, per category (lower = cheaper). "
                   "Only categories with at least 10 shared products.")
        prem = ((shared[plats].div(lo, axis=0) - 1) * 100).join(shared["group"]).groupby("group")[plats].mean()
        prem = prem.loc[[g for g in order if g in prem.index]]
        st.plotly_chart(heat(prem, lambda v: "" if np.isnan(v) else f"+{v:.1f}%", AMBERS,
                             "%{y} · %{x}: %{z:.1f}% above cheapest", 60 + 30 * len(prem)),
                        width="stretch", config={"displayModeBar": False})

    # ---- range and offers
    st.subheader("Range and offers by category")
    rng = today.pivot_table(index="group", columns="platform", values="product_id", aggfunc="count") \
        .reindex(columns=plats)
    offers = today.pivot_table(index="group", columns="platform", values="on_sale", aggfunc="mean") \
        .reindex(columns=plats) * 100
    gorder = [g for g in GROUPS if g in rng.index]
    rng, offers = rng.loc[gorder], offers.loc[gorder]
    c1, c2 = st.columns(2)
    with c1:
        st.markdown("**Number of products**")
        st.plotly_chart(heat(rng, lambda v: "" if np.isnan(v) else f"{v:,.0f}", BLUES,
                             "%{y} · %{x}: %{z:,.0f} products", 60 + 30 * len(gorder)),
                        width="stretch", config={"displayModeBar": False})
    with c2:
        st.markdown("**Share of products on offer**")
        st.plotly_chart(heat(offers, lambda v: "" if np.isnan(v) else f"{v:.0f}%", BLUES,
                             "%{y} · %{x}: %{z:.0f}% on offer", 60 + 30 * len(gorder)),
                        width="stretch", config={"displayModeBar": False})
    with st.expander("Table view"):
        st.dataframe(rng.join(offers.round(1).add_suffix(" % on offer")), width="stretch")

# ================================================================ 2. price comparison
with tabs[1]:
    if len(shared) == 0:
        st.info("No products matched across platforms for this selection.")
    else:
        c1, c2, c3 = st.columns([2, 1, 1])
        q = c1.text_input("Search", placeholder="e.g. almarai milk, pepsi, 1.5L")
        focus = c2.selectbox("Show where this platform is", ["any"] + plats)
        how = c3.selectbox("is", ["not the cheapest", "the cheapest"], disabled=focus == "any")
        t = shared
        if q:
            t = t[t["product"].str.contains(q, case=False, na=False)]
        if focus != "any":
            mine = t[focus].notna()
            cheap = t["cheapest"].str.contains(focus, regex=False)
            t = t[mine & (~cheap if how == "not the cheapest" else cheap)]
        show = t[["product", "group", *plats, "cheapest", "gap_%"]].sort_values("gap_%", ascending=False)
        st.caption(f"{len(show):,} products · price gap = most expensive vs cheapest platform")
        st.dataframe(show, hide_index=True, width="stretch", height=600, column_config={
            "product": "Product", "group": "Category", "cheapest": "Cheapest on",
            "gap_%": st.column_config.NumberColumn("Price gap", format="%.1f%%"),
            **{p: st.column_config.NumberColumn(p, format="%.3f") for p in plats}})
        st.download_button("Download as CSV", show.to_csv(index=False).encode(), f"price-comparison-{day_str}.csv",
                           "text/csv")

# ================================================================ 3. deals
with tabs[2]:
    sale = today[today.on_sale]
    c = st.columns(3)
    c[0].metric("Products on offer", f"{len(sale):,}")
    c[1].metric("Average discount", f"{sale.discount_pct.mean():.1f}%" if len(sale) else "–")
    if prev is not None:
        y = df[(df.day == prev) & df.on_sale][["platform", "product_id"]]
        new = sale.merge(y, how="left", indicator=True).query("_merge=='left_only'").drop(columns="_merge")
        c[2].metric("New offers since previous day", f"{len(new):,}")
    else:
        new = sale.iloc[0:0]
        c[2].metric("New offers since previous day", "needs 2 days")
    st.markdown("**Discount depth by platform** (number of products on offer)")
    bins = [0, 10, 20, 30, 40, 50, 101]
    lab = ["<10%", "10–19%", "20–29%", "30–39%", "40–49%", "50%+"]
    dd = sale.assign(b=pd.cut(sale.discount_pct, bins, labels=lab, right=False)) \
        .pivot_table(index="b", columns="platform", values="product_id", aggfunc="count", observed=False) \
        .reindex(columns=[p for p in plats if p in set(sale.platform)]).fillna(0)
    fig = go.Figure()
    for p in dd.columns:
        fig.add_bar(x=dd.index.astype(str), y=dd[p], name=p,
                    marker=dict(color=PLATFORM_COLORS.get(p, "#888"), line=dict(color="white", width=2)),
                    hovertemplate=f"{p}<br>%{{x}} off: %{{y:,}} products<extra></extra>")
    fig.update_layout(barmode="group")
    fig = style(fig, 300)
    fig.update_yaxes(showgrid=True, gridcolor=GRID)
    fig.update_xaxes(showgrid=False)
    st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})
    cols = ["platform", "group", "name", "price", "original_price", "discount_pct"]
    cfg = {"platform": "Platform", "group": "Category", "name": "Product",
           "price": st.column_config.NumberColumn("Price", format="%.3f"),
           "original_price": st.column_config.NumberColumn("Was", format="%.3f"),
           "discount_pct": st.column_config.NumberColumn("Discount", format="%.0f%%")}
    st.markdown("**New offers today**")
    st.dataframe(new.sort_values("discount_pct", ascending=False)[cols], hide_index=True, width="stretch",
                 column_config=cfg)
    st.markdown("**All offers today**")
    st.dataframe(sale.sort_values("discount_pct", ascending=False)[cols], hide_index=True, width="stretch",
                 height=500, column_config=cfg)

# ================================================================ 4. catalogue
with tabs[3]:
    cats = today.groupby("group").size()
    left, right = st.columns([1, 3])
    with left:
        opts = ["All categories"] + [g for g in GROUPS if g in cats.index]
        pick = st.radio("Category", opts, format_func=lambda g: f"{g}  ({len(today) if g == 'All categories' else cats[g]:,})")
    with right:
        q = st.text_input("Search products", placeholder="e.g. milk, almarai, 1.5L", key="cat_q")
        only_sale = st.checkbox("Only products on offer")
        t = today if pick == "All categories" else today[today.group == pick]
        if q:
            t = t[t.name.str.contains(q, case=False, na=False)]
        if only_sale:
            t = t[t.on_sale]
        show = t[["platform", "cat", "name", "brand", "size", "price", "original_price", "discount_pct"]]
        st.caption(f"{len(show):,} products")
        st.dataframe(show.sort_values(["cat", "name", "platform"]), hide_index=True, width="stretch", height=600,
                     column_config={"cat": "Platform category",
                                    "price": st.column_config.NumberColumn(format="%.3f"),
                                    "original_price": st.column_config.NumberColumn("was", format="%.3f"),
                                    "discount_pct": st.column_config.NumberColumn("discount", format="%.0f%%")})
        st.download_button("Download as CSV", t.to_csv(index=False).encode(), f"products-{day_str}.csv", "text/csv")

# ================================================================ 5. discount behaviour
with tabs[4]:
    if len(days) < 3:
        st.info(f"Needs a few days of history to spot fake and rotating discounts (have {len(days)}). "
                "This fills in automatically as the daily runs continue.")
    p = (df.groupby(["platform", "group", "product_id", "name"])
           .agg(days_seen=("day", "nunique"), days_on_sale=("on_sale", "sum"),
                max_depth=("discount_pct", "max"), min_price=("price", "min"), max_price=("price", "max"))
           .reset_index())
    p["sale_frequency"] = p.days_on_sale / p.days_seen
    min_days = st.slider("Only products seen on at least N days", 1, max(2, len(days)), min(7, max(1, len(days))))
    p = p[p.days_seen >= min_days]
    st.markdown("**Always on offer** (90%+ of days): the 'was' price is probably not real")
    st.dataframe(p[p.sale_frequency >= 0.9].sort_values("max_depth", ascending=False), width="stretch",
                 hide_index=True)
    st.markdown("**Rotating promotions** (on offer 10–60% of days)")
    st.dataframe(p[p.sale_frequency.between(0.1, 0.6)].sort_values("sale_frequency", ascending=False),
                 width="stretch", hide_index=True)
    ts = df.groupby(["day", "platform"]).on_sale.mean().mul(100).reset_index()
    if ts.day.nunique() > 1:
        st.markdown("**Share of products on offer, by day**")
        fig = go.Figure()
        for pf in [x for x in plats if x in set(ts.platform)]:
            s = ts[ts.platform == pf]
            fig.add_scatter(x=s.day, y=s.on_sale, name=pf, mode="lines+markers",
                            line=dict(color=PLATFORM_COLORS.get(pf, "#888"), width=2), marker=dict(size=8),
                            hovertemplate=f"{pf}<br>%{{x|%d %b}}: %{{y:.1f}}% on offer<extra></extra>")
        fig = style(fig, 320, hovermode="x unified")
        fig.update_yaxes(showgrid=True, gridcolor=GRID, ticksuffix="%")
        fig.update_xaxes(showgrid=False)
        st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})

# ================================================================ 6. margin vs baseline
with tabs[5]:
    st.markdown("Markup over **your baseline** (co-op shelf price or your supplier cost): the closest you can get to "
                "their gross margin. Edit `baseline.csv` to add items.")
    if not BASELINE.exists():
        st.info("Add baseline.csv (name,size,baseline_price,source).")
    else:
        b = pd.read_csv(BASELINE)
        b["k"] = (b["name"] + " " + b["size"].fillna("")).map(matching.norm_name)
        t = today.copy()
        t["k"] = t.name.map(matching.norm_name)
        if len(b):
            sc = process.cdist(t.k.tolist(), b.k.tolist(), scorer=fuzz.token_set_ratio, score_cutoff=85,
                               dtype=np.uint8, workers=-1)
            best = sc.argmax(axis=1)
            ok = sc[np.arange(len(t)), best] >= 85
            t["baseline"] = np.where(ok, b.baseline_price.to_numpy()[best], np.nan)
        else:
            t["baseline"] = np.nan
        t = t.dropna(subset=["baseline"])
        if t.empty:
            st.info("No products matched baseline.csv yet.")
        else:
            t["markup_%"] = ((t.price - t.baseline) / t.baseline * 100).round(1)
            st.markdown("**Below baseline: likely sold at a loss (loss leaders)**")
            st.dataframe(t[t["markup_%"] < 0][["platform", "group", "name", "price", "baseline", "markup_%",
                                               "discount_pct"]].sort_values("markup_%"), width="stretch",
                         hide_index=True)
            st.markdown("**All matched products**")
            st.dataframe(t[["platform", "group", "name", "price", "baseline", "markup_%"]]
                         .sort_values("markup_%", ascending=False), width="stretch", hide_index=True)
