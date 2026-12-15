"""Grocery pricing dashboard.  Run:  streamlit run dashboard.py"""
import re
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st
from rapidfuzz import fuzz, process

import db

ROOT = Path(__file__).parent
BASELINE = ROOT / "baseline.csv"

st.set_page_config(page_title="Kuwait grocery pricing", layout="wide")


@st.cache_data(ttl=300)
def load():
    df = db.read_prices()
    df["day"] = pd.to_datetime(df["day"])
    df["cat"] = df["category"].fillna(df["page_category"]).fillna("other").str.title()
    df["on_sale"] = df["original_price"].notna() & (df["discount_pct"] > 0)
    return df


def norm_name(s):
    s = (s or "").lower()
    s = re.sub(r"(\d+(?:\.\d+)?)\s*(litre|liter|ltr|l)\b", r"\1l", s)
    s = re.sub(r"(\d+(?:\.\d+)?)\s*(grams|gram|gm|g)\b", r"\1g", s)
    return re.sub(r"[^a-z0-9. ]", " ", s).strip()


df = load()
if df.empty:
    st.error("No prices yet. Run `python run_daily.py` first (or `python demo_data.py` then `DEMO=1 streamlit run dashboard.py`).")
    st.stop()
days = sorted(df["day"].unique())
latest = days[-1]
prev = days[-2] if len(days) > 1 else None
today = df[df["day"] == latest]

st.title("Kuwait grocery pricing")
st.caption(f"{df['platform'].nunique()} platforms · {len(days)} days of data · latest {pd.Timestamp(latest).date()}")

platforms = st.sidebar.multiselect("Platforms", sorted(df["platform"].unique()), sorted(df["platform"].unique()))
df, today = df[df["platform"].isin(platforms)], today[today["platform"].isin(platforms)]

c = st.columns(4)
c[0].metric("Products today", f"{len(today):,}")
c[1].metric("On discount today", f"{today['on_sale'].sum():,}", f"{today['on_sale'].mean():.0%} of items")
c[2].metric("Avg discount depth", f"{today.loc[today.on_sale, 'discount_pct'].mean():.1f}%" if today.on_sale.any() else "–")
if prev is not None:
    y = df[(df["day"] == prev) & df["on_sale"]][["platform", "product_id"]]
    new = today[today.on_sale].merge(y, how="left", indicator=True).query("_merge=='left_only'")
    c[3].metric("New discounts since yesterday", len(new))
else:
    new = today.iloc[0:0]
    c[3].metric("New discounts since yesterday", "needs 2 days")

tabs = st.tabs(["Today's deals", "All products", "Categories", "Discount behaviour", "Compare platforms", "Margin vs baseline"])

# 1 ── deals
with tabs[0]:
    st.subheader("New discounts today")
    st.dataframe(new.sort_values("discount_pct", ascending=False)[
        ["platform", "cat", "name", "price", "original_price", "discount_pct"]], use_container_width=True, hide_index=True)
    st.subheader("All discounts today")
    st.dataframe(today[today.on_sale].sort_values("discount_pct", ascending=False)[
        ["platform", "cat", "name", "price", "original_price", "discount_pct"]], use_container_width=True, hide_index=True)

# 1b ── full catalogue, category by category
with tabs[1]:
    cats = today.groupby("cat").agg(items=("product_id", "count"), on_sale=("on_sale", "sum")).sort_index()
    left, right = st.columns([1, 3])
    with left:
        st.markdown("**Categories**")
        opts = ["All categories"] + cats.index.tolist()
        labels = {c: f"{c}  ({cats.loc[c, 'items']})" for c in cats.index}
        labels["All categories"] = f"All categories  ({len(today)})"
        pick = st.radio("Category", opts, format_func=labels.get, label_visibility="collapsed")
    with right:
        q = st.text_input("Search products", placeholder="e.g. milk, almarai, 1.5L")
        only_sale = st.checkbox("Only discounted items")
        view = st.radio("Layout", ["List (one row per platform)", "Side by side (price per platform)"], horizontal=True)
        t = today if pick == "All categories" else today[today.cat == pick]
        if q:
            t = t[t.name.str.contains(q, case=False, na=False)]
        if only_sale:
            t = t[t.on_sale]
        if view.startswith("List"):
            show = t[["cat", "platform", "name", "brand", "size", "price", "original_price", "discount_pct", "in_stock"]]
            st.caption(f"{len(show)} products")
            st.dataframe(show.sort_values(["cat", "name", "platform"]), use_container_width=True, hide_index=True,
                         height=min(900, 40 + 35 * len(show)))
        else:
            piv = t.assign(k=t.name.map(norm_name)).pivot_table(
                index=["cat", "name"], columns="platform", values="price", aggfunc="min").reset_index()
            st.caption(f"{len(piv)} products · exact-name match only — use 'Compare platforms' for fuzzy matching")
            st.dataframe(piv, use_container_width=True, hide_index=True, height=min(900, 40 + 35 * len(piv)))
        st.download_button("Download as CSV", t.to_csv(index=False).encode(), f"products_{pick}.csv", "text/csv")

# 2 ── categories
with tabs[2]:
    g = (df.groupby(["platform", "cat"])
           .agg(items=("product_id", "nunique"), share_on_sale=("on_sale", "mean"),
                avg_depth=("discount_pct", lambda s: s[s > 0].mean()), avg_price=("price", "mean"))
           .reset_index())
    st.markdown("**Where each platform discounts** — share of item-days on sale, by category")
    fig = px.density_heatmap(g, x="platform", y="cat", z="share_on_sale", histfunc="avg",
                             color_continuous_scale="Blues", text_auto=".0%", height=max(400, 28 * g.cat.nunique()))
    st.plotly_chart(fig, use_container_width=True)
    st.dataframe(g.sort_values(["platform", "share_on_sale"], ascending=[True, False]),
                 use_container_width=True, hide_index=True)

# 3 ── discount behaviour per product
with tabs[3]:
    p = (df.groupby(["platform", "cat", "product_id", "name"])
           .agg(days_seen=("day", "nunique"), days_on_sale=("on_sale", "sum"),
                max_depth=("discount_pct", "max"), min_price=("price", "min"), max_price=("price", "max"))
           .reset_index())
    p["sale_frequency"] = p.days_on_sale / p.days_seen
    min_days = st.slider("Only products seen on at least N days", 1, max(1, len(days)), min(7, len(days)))
    p = p[p.days_seen >= min_days]
    st.markdown("**Always on sale** (≥90% of days) — the 'original price' is probably not real; the sale price *is* the price")
    st.dataframe(p[p.sale_frequency >= 0.9].sort_values("max_depth", ascending=False), use_container_width=True, hide_index=True)
    st.markdown("**Rotating promos** (on sale 10–60% of days) — real, temporary campaigns")
    st.dataframe(p[p.sale_frequency.between(0.1, 0.6)].sort_values("sale_frequency", ascending=False),
                 use_container_width=True, hide_index=True)
    st.markdown("**Discount activity over time**")
    ts = df.groupby(["day", "platform"]).on_sale.mean().reset_index()
    st.plotly_chart(px.line(ts, x="day", y="on_sale", color="platform", labels={"on_sale": "share of items on sale"}),
                    use_container_width=True)

# 4 ── cross-platform price comparison
with tabs[4]:
    if today.platform.nunique() < 2:
        st.info("Needs at least two platforms in today's data.")
    else:
        thr = st.slider("Name-match strictness", 70, 100, 88)
        base_pf = st.selectbox("Match products against", sorted(today.platform.unique()))
        left = today[today.platform == base_pf].copy()
        left["k"] = left.name.map(norm_name)
        out = left[["cat", "name", "k", "price"]].rename(columns={"price": base_pf})
        for pf in sorted(set(today.platform) - {base_pf}):
            right = today[today.platform == pf]
            keys = right.name.map(norm_name).tolist()
            prices = right.price.tolist()
            def m(k):
                r = process.extractOne(k, keys, scorer=fuzz.token_sort_ratio, score_cutoff=thr)
                return prices[r[2]] if r else None
            out[pf] = out.k.map(m)
        pcols = [c for c in out.columns if c not in ("cat", "name", "k")]
        out = out.dropna(subset=pcols, thresh=2)
        out["cheapest"] = out[pcols].idxmin(axis=1)
        out["spread_%"] = ((out[pcols].max(axis=1) - out[pcols].min(axis=1)) / out[pcols].min(axis=1) * 100).round(1)
        st.caption(f"{len(out)} matched products. Check matches by eye — fuzzy names can pair wrong sizes.")
        st.markdown("**Who is cheapest, by category**")
        st.dataframe(pd.crosstab(out.cat, out.cheapest), use_container_width=True)
        st.markdown("**Price spread by category** — low spread = competitive (thin margin); high spread = pricing room")
        st.dataframe(out.groupby("cat")["spread_%"].median().sort_values().rename("median spread %"), use_container_width=True)
        st.dataframe(out.drop(columns="k").sort_values("spread_%", ascending=False), use_container_width=True, hide_index=True)

# 5 ── margin proxy vs your cost baseline
with tabs[5]:
    st.markdown("Markup over **your baseline** (co-op shelf price or your supplier cost) — the closest you can get to "
                "their gross margin. Edit `baseline.csv` to add items.")
    if not BASELINE.exists():
        st.info("Add baseline.csv (name,size,baseline_price,source).")
    else:
        b = pd.read_csv(BASELINE)
        b["k"] = (b["name"] + " " + b["size"].fillna("")).map(norm_name)
        t = today.copy()
        t["k"] = t.name.map(norm_name)
        bkeys = b.k.tolist()
        def bm(k):
            r = process.extractOne(k, bkeys, scorer=fuzz.token_set_ratio, score_cutoff=85)
            return b.baseline_price.iloc[r[2]] if r else None
        t["baseline"] = t.k.map(bm)
        t = t.dropna(subset=["baseline"])
        if t.empty:
            st.info("No products matched baseline.csv yet.")
        else:
            t["markup_%"] = ((t.price - t.baseline) / t.baseline * 100).round(1)
            st.markdown("**Average markup by category**")
            st.plotly_chart(px.bar(t.groupby(["cat", "platform"])["markup_%"].mean().reset_index(),
                                   x="cat", y="markup_%", color="platform", barmode="group"), use_container_width=True)
            st.markdown("**Below baseline — likely sold at a loss (loss leaders)**")
            st.dataframe(t[t["markup_%"] < 0][["platform", "cat", "name", "price", "baseline", "markup_%", "discount_pct"]]
                         .sort_values("markup_%"), use_container_width=True, hide_index=True)
            st.dataframe(t[["platform", "cat", "name", "price", "baseline", "markup_%"]].sort_values("markup_%", ascending=False),
                         use_container_width=True, hide_index=True)
