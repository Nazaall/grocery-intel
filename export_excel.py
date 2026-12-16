"""
Build an Excel dashboard from the latest day in the database.

    python export_excel.py                 # latest day -> exports/grocery-prices-<day>.xlsx
    python export_excel.py --day 2026-12-16

Sheets: Dashboard (KPIs, categories, price position, charts), Price Compare (same barcode on
Circle and Fiz), Deals (all discounted items), All Products, Notes.
All summary numbers are Excel formulas over the All Products / Price Compare sheets.
"""
import argparse
from pathlib import Path

import pandas as pd
from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo

import db

ROOT = Path(__file__).parent
FONT = "Arial"
NAVY = "1F3A5F"
GREY = "F2F4F7"
PLATFORMS = ["Talabat Mart", "Circle", "Fiz"]

# Platform category name -> shared group. First matching rule wins (order matters).
RULES = [
    (("nut", "dates"), "Snacks, Sweets & Nuts"),
    (("baby", "kids"), "Baby"),
    (("pet",), "Pets"),
    (("pharma",), "Pharmacy"),
    (("clean", "laundry", "home", "household", "disposable", "tissue"), "Cleaning & Household"),
    (("beauty", "care", "perfume", "deodorant", "shave", "hair", "oral", "feminine", "skin"), "Personal Care & Beauty"),
    (("fruit", "veg"), "Fruits & Vegetables"),
    (("meat", "poultry", "seafood", "chicken"), "Meat, Poultry & Seafood"),
    (("dairy", "cheese", "egg", "milk"), "Dairy, Eggs & Cheese"),
    (("bakery", "bread"), "Bakery"),
    (("deli", "ready to eat", "ready-to-eat", "ready to cook"), "Deli & Ready Meals"),
    (("ice cream", "frozen"), "Frozen & Ice Cream"),
    (("water", "beverage", "juice", "soft drink", "drink"), "Beverages & Water"),
    (("coffee", "tea"), "Coffee & Tea"),
    (("snack", "confection", "chocolate", "sweet", "candy", "candies"), "Snacks, Sweets & Nuts"),
    (("cook", "baking", "canned", "jarred", "rice", "pasta", "grain", "condiment", "sauce", "spice",
      "breakfast", "cereal", "spread"), "Pantry"),
    (("organic", "health", "protein", "diet"), "Health & Organic"),
]
GROUPS = ["Fruits & Vegetables", "Meat, Poultry & Seafood", "Dairy, Eggs & Cheese", "Bakery",
          "Deli & Ready Meals", "Frozen & Ice Cream", "Beverages & Water", "Coffee & Tea",
          "Snacks, Sweets & Nuts", "Pantry", "Health & Organic", "Baby", "Personal Care & Beauty",
          "Cleaning & Household", "Pets", "Pharmacy", "Other"]


def group_of(cat):
    c = (cat or "").lower()
    for keys, g in RULES:
        if any(k in c for k in keys):
            return g
    return "Other"


# ---------- styling helpers ----------
thin = Side(style="thin", color="D0D5DD")
BORDER = Border(top=thin, bottom=thin, left=thin, right=thin)


def font(**kw):
    return Font(name=FONT, **kw)


def header_row(ws, row, col, labels, fill=NAVY):
    for i, lab in enumerate(labels):
        c = ws.cell(row=row, column=col + i, value=lab)
        c.font = font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor=fill)
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = BORDER


def body(cell, fmt=None, bold=False, align=None):
    cell.font = font(bold=bold)
    cell.border = BORDER
    if fmt:
        cell.number_format = fmt
    if align:
        cell.alignment = Alignment(horizontal=align)


def widths(ws, spec):
    for col, w in spec.items():
        ws.column_dimensions[col].width = w


def add_table(ws, name, ref, style="TableStyleMedium2"):
    t = Table(displayName=name, ref=ref)
    t.tableStyleInfo = TableStyleInfo(name=style, showRowStripes=True)
    ws.add_table(t)


KD = '#,##0.000'
PCT = '0.0%;-0.0%;-'
INT = '#,##0;-#,##0;-'


def chart_style(ch, title, x_title=None, y_title=None):
    ch.title = title
    ch.title.overlay = False
    ch.roundedCorners = False
    ch.legend.overlay = False
    ch.legend.position = "b"
    ch.x_axis.delete = False
    ch.y_axis.delete = False
    if x_title:
        ch.x_axis.title = x_title
    if y_title:
        ch.y_axis.title = y_title


def build(day=None, out=None):
    df = db.read_prices()
    df = df[df.category.notna()]
    day = day or df.day.max()
    df = df[df.day == day].copy()
    df["group"] = [group_of(p if c == "Imports" else c) for c, p in zip(df.category, df.page_category)]
    df["platform"] = pd.Categorical(df.platform, PLATFORMS + sorted(set(df.platform) - set(PLATFORMS)))
    df = df.sort_values(["platform", "group", "category", "name"])
    platforms = [p for p in df.platform.cat.categories if (df.platform == p).any()]

    wb = Workbook()
    dash = wb.active
    dash.title = "Dashboard"

    # ---------------- All Products ----------------
    ap = wb.create_sheet("All Products")
    cols = ["Platform", "Category (shared)", "Platform category", "Subcategory", "Product", "Barcode",
            "Price (KD)", "Was (KD)", "Discount %", "In stock"]
    header_row(ap, 1, 1, cols)
    for r, row in enumerate(df.itertuples(index=False), start=2):
        ap.cell(r, 1, str(row.platform))
        ap.cell(r, 2, row.group)
        ap.cell(r, 3, row.category)
        ap.cell(r, 4, row.page_category)
        ap.cell(r, 5, row.name)
        ap.cell(r, 6, row.barcode)
        ap.cell(r, 7, float(row.price)).number_format = KD
        if pd.notna(row.original_price):
            ap.cell(r, 8, float(row.original_price)).number_format = KD
        ap.cell(r, 9, f'=IF(AND(ISNUMBER(H{r}),H{r}>G{r}),(H{r}-G{r})/H{r},0)').number_format = PCT
        ap.cell(r, 10, {1: "Yes", 0: "No"}.get(row.in_stock, ""))
    n_ap = len(df) + 1
    for r in range(2, n_ap + 1):
        for c in range(1, 11):
            ap.cell(r, c).font = font()
    add_table(ap, "Products", f"A1:J{n_ap}")
    ap.freeze_panes = "A2"
    widths(ap, {"A": 14, "B": 24, "C": 24, "D": 22, "E": 60, "F": 16, "G": 11, "H": 11, "I": 11, "J": 9})

    AP = lambda col: f"'All Products'!${col}$2:${col}${n_ap}"

    # ---------------- Price Compare (Circle vs Fiz by barcode) ----------------
    pc = wb.create_sheet("Price Compare")
    c_ = df[(df.platform == "Circle") & df.barcode.notna()].drop_duplicates("barcode").set_index("barcode")
    f_ = df[(df.platform == "Fiz") & df.barcode.notna()].drop_duplicates("barcode").set_index("barcode")
    both = c_.join(f_, how="inner", suffixes=("_c", "_f")).sort_values(["group_c", "name_c"])
    pc_cols = ["Barcode", "Product (Circle name)", "Category (shared)", "Circle (KD)", "Fiz (KD)",
               "Fiz − Circle (KD)", "Fiz vs Circle %", "Cheaper on", "Circle on offer", "Fiz on offer"]
    header_row(pc, 1, 1, pc_cols)
    for r, (bc, row) in enumerate(both.iterrows(), start=2):
        pc.cell(r, 1, bc)
        pc.cell(r, 2, row.name_c)
        pc.cell(r, 3, row.group_c)
        pc.cell(r, 4, float(row.price_c)).number_format = KD
        pc.cell(r, 5, float(row.price_f)).number_format = KD
        pc.cell(r, 6, f"=E{r}-D{r}").number_format = '+#,##0.000;-#,##0.000;-'
        pc.cell(r, 7, f"=IF(D{r}=0,0,F{r}/D{r})").number_format = '+0.0%;-0.0%;-'
        pc.cell(r, 8, f'=IF(ABS(F{r})<0.0005,"Same",IF(F{r}>0,"Circle","Fiz"))')
        pc.cell(r, 9, "Yes" if pd.notna(row.original_price_c) else "No")
        pc.cell(r, 10, "Yes" if pd.notna(row.original_price_f) else "No")
        for c in range(1, 11):
            pc.cell(r, c).font = font()
    n_pc = len(both) + 1
    if len(both):
        add_table(pc, "Compare", f"A1:J{n_pc}")
    pc.freeze_panes = "A2"
    widths(pc, {"A": 16, "B": 55, "C": 24, "D": 11, "E": 11, "F": 14, "G": 13, "H": 12, "I": 12, "J": 11})
    PC = lambda col: f"'Price Compare'!${col}$2:${col}${max(n_pc, 2)}"

    # ---------------- Deals ----------------
    dl = wb.create_sheet("Deals")
    deals = df[df.original_price.notna() & (df.original_price > df.price)].copy()
    deals["disc"] = (deals.original_price - deals.price) / deals.original_price
    deals = deals.sort_values("disc", ascending=False)
    header_row(dl, 1, 1, ["Platform", "Category (shared)", "Product", "Price (KD)", "Was (KD)", "Discount %", "Saving (KD)"])
    for r, row in enumerate(deals.itertuples(index=False), start=2):
        dl.cell(r, 1, str(row.platform))
        dl.cell(r, 2, row.group)
        dl.cell(r, 3, row.name)
        dl.cell(r, 4, float(row.price)).number_format = KD
        dl.cell(r, 5, float(row.original_price)).number_format = KD
        dl.cell(r, 6, f"=IF(E{r}=0,0,(E{r}-D{r})/E{r})").number_format = PCT
        dl.cell(r, 7, f"=E{r}-D{r}").number_format = KD
        for c in range(1, 8):
            dl.cell(r, c).font = font()
    n_dl = len(deals) + 1
    if len(deals):
        add_table(dl, "Deals", f"A1:G{n_dl}")
    dl.freeze_panes = "A2"
    widths(dl, {"A": 14, "B": 24, "C": 60, "D": 11, "E": 11, "F": 11, "G": 12})

    # ---------------- Dashboard ----------------
    ws = dash
    ws.sheet_view.showGridLines = False
    widths(ws, {"A": 2, "B": 30, "C": 13, "D": 13, "E": 13, "F": 13, "G": 13, "H": 13, "I": 13, "J": 2})
    ws["B1"] = "Kuwait grocery prices: competitor snapshot"
    ws["B1"].font = font(bold=True, size=16, color=NAVY)
    ws["B2"] = (f"Prices collected on {day}. Talabat Mart (website, Salmiya), Circle and Fiz (their apps). "
                "Ninja not yet included. See Notes for method and caveats.")
    ws["B2"].font = font(italic=True, color="555555")

    # KPI table
    r0 = 4
    ws.cell(r0, 2, "Overview by platform").font = font(bold=True, size=12, color=NAVY)
    header_row(ws, r0 + 1, 2, ["Platform", "Products", "On offer", "% on offer", "Avg discount (offers)",
                              "Median price (KD)"])
    for i, p in enumerate(platforms):
        r = r0 + 2 + i
        ws.cell(r, 2, p)
        ws.cell(r, 3, f'=COUNTIFS({AP("A")},B{r})')
        ws.cell(r, 4, f'=COUNTIFS({AP("A")},B{r},{AP("I")},">0")')
        ws.cell(r, 5, f"=IF(C{r}=0,0,D{r}/C{r})")
        ws.cell(r, 6, f'=IFERROR(AVERAGEIFS({AP("I")},{AP("A")},B{r},{AP("I")},">0"),0)')
        ws.cell(r, 7, float(df[df.platform == p].price.median()))
        for c, fmt in zip(range(2, 8), [None, INT, INT, PCT, PCT, KD]):
            body(ws.cell(r, c), fmt, bold=(c == 2))
    kpi_last = r0 + 1 + len(platforms)
    ws.cell(kpi_last + 1, 2, "Median price is calculated when the file is built (Excel has no MEDIANIFS).").font = \
        font(italic=True, size=8, color="888888")

    # Category table: products and % on offer per platform
    r1 = kpi_last + 3
    ws.cell(r1, 2, "Range and offers by category").font = font(bold=True, size=12, color=NAVY)
    hdr = ["Category"] + [f"{p}\nproducts" for p in platforms] + [f"{p}\n% on offer" for p in platforms]
    header_row(ws, r1 + 1, 2, hdr)
    ws.row_dimensions[r1 + 1].height = 30
    groups = [g for g in GROUPS if (df.group == g).any()]
    for i, g in enumerate(groups):
        r = r1 + 2 + i
        ws.cell(r, 2, g)
        body(ws.cell(r, 2), bold=True)
        for j, p in enumerate(platforms):
            cnt = ws.cell(r, 3 + j, f'=COUNTIFS({AP("A")},"{p}",{AP("B")},$B{r})')
            body(cnt, INT, align="center")
            col_cnt = get_column_letter(3 + j)
            pct = ws.cell(r, 3 + len(platforms) + j,
                          f'=IF({col_cnt}{r}=0,0,COUNTIFS({AP("A")},"{p}",{AP("B")},$B{r},{AP("I")},">0")/{col_cnt}{r})')
            body(pct, PCT, align="center")
    cat_first, cat_last = r1 + 2, r1 + 1 + len(groups)
    tr = cat_last + 1
    ws.cell(tr, 2, "Total")
    body(ws.cell(tr, 2), bold=True)
    for j in range(len(platforms)):
        col = get_column_letter(3 + j)
        body(ws.cell(tr, 3 + j, f"=SUM({col}{cat_first}:{col}{cat_last})"), INT, bold=True, align="center")
        ws.cell(tr, 3 + len(platforms) + j, f"=E{r0 + 2 + j}")  # same as the overview row
        body(ws.cell(tr, 3 + len(platforms) + j), PCT, bold=True, align="center")

    # Price position table (Circle vs Fiz, same barcode)
    r2 = tr + 3
    ws.cell(r2, 2, "Price position: Circle vs Fiz (same barcode)").font = font(bold=True, size=12, color=NAVY)
    header_row(ws, r2 + 1, 2, ["Category", "Matched items", "Circle cheaper", "Fiz cheaper", "Same price",
                              "Fiz vs Circle (avg %)"])
    pos_groups = [g for g in GROUPS if (both.group_c == g).any()] if len(both) else []
    for i, g in enumerate(pos_groups):
        r = r2 + 2 + i
        ws.cell(r, 2, g)
        body(ws.cell(r, 2), bold=True)
        ws.cell(r, 3, f'=COUNTIFS({PC("C")},$B{r})')
        ws.cell(r, 4, f'=COUNTIFS({PC("C")},$B{r},{PC("H")},"Circle")')
        ws.cell(r, 5, f'=COUNTIFS({PC("C")},$B{r},{PC("H")},"Fiz")')
        ws.cell(r, 6, f'=COUNTIFS({PC("C")},$B{r},{PC("H")},"Same")')
        ws.cell(r, 7, f'=IFERROR(AVERAGEIFS({PC("G")},{PC("C")},$B{r}),0)')
        for c, fmt in zip(range(3, 8), [INT, INT, INT, INT, '+0.0%;-0.0%;-']):
            body(ws.cell(r, c), fmt, align="center")
    pos_last = r2 + 1 + len(pos_groups)
    pr = pos_last + 1
    ws.cell(pr, 2, "All matched items")
    body(ws.cell(pr, 2), bold=True)
    for c in range(3, 7):
        col = get_column_letter(c)
        body(ws.cell(pr, c, f"=SUM({col}{r2 + 2}:{col}{pos_last})"), INT, bold=True, align="center")
    body(ws.cell(pr, 7, f'=IFERROR(AVERAGE({PC("G")}),0)'), '+0.0%;-0.0%;-', bold=True, align="center")
    ws.cell(pr + 1, 2, "Positive % = Fiz is dearer than Circle for the same product. "
                       "Matching is by barcode; Talabat Mart has no barcodes in its data yet.").font = \
        font(italic=True, size=8, color="888888")

    # Charts
    ch1 = BarChart()
    ch1.type = "bar"
    ch1.grouping = "clustered"
    chart_style(ch1, "Products by category")
    data = Reference(ws, min_col=3, max_col=2 + len(platforms), min_row=r1 + 1, max_row=cat_last)
    cats = Reference(ws, min_col=2, min_row=cat_first, max_row=cat_last)
    ch1.add_data(data, titles_from_data=True)
    ch1.set_categories(cats)
    ch1.x_axis.scaling.orientation = "maxMin"
    ch1.y_axis.crosses = "max"  # keep the value axis at the bottom when categories run top-down
    ch1.height, ch1.width = 12, 16
    ws.add_chart(ch1, "K4")

    ch2 = BarChart()
    ch2.type = "bar"
    ch2.grouping = "clustered"
    chart_style(ch2, "Share of range on offer, by category")
    data = Reference(ws, min_col=3 + len(platforms), max_col=2 + 2 * len(platforms), min_row=r1 + 1, max_row=cat_last)
    ch2.add_data(data, titles_from_data=True)
    ch2.set_categories(cats)
    ch2.x_axis.scaling.orientation = "maxMin"
    ch2.y_axis.crosses = "max"
    ch2.y_axis.numFmt = "0%"
    ch2.height, ch2.width = 12, 16
    ws.add_chart(ch2, "K28")

    # ---------------- Notes ----------------
    nt = wb.create_sheet("Notes")
    nt.sheet_view.showGridLines = False
    widths(nt, {"A": 2, "B": 110})
    notes = [
        ("About this file", True),
        (f"Snapshot of prices collected on {day}. Built by export_excel.py from the daily price database.", False),
        ("", False),
        ("Sources", True),
        ("Talabat Mart: talabat.com store page for Salmiya (Talabat Mart Salmiya, area id 9). "
         "Non-grocery departments (Apple, electronics, toys, apparel, stationery) and the 'Imports' collection are skipped.", False),
        ("Circle: the Circle Android app's product lists, for the location set in the app during capture.", False),
        ("Fiz: the Fiz Android app's product lists (delivery area of the app account).", False),
        ("Ninja: not included yet. Its app signs every request, so it needs a separate daily collection run.", False),
        ("", False),
        ("Definitions", True),
        ("Price: the price shown to a customer that day, in KD. 'Was' is the crossed-out price shown with an offer.", False),
        ("On offer / Discount %: items showing a crossed-out price. Coupons, basket promotions and "
         "delivery fees are not included.", False),
        ("Category (shared): each platform's own category mapped to one common list so platforms can be compared. "
         "The platform's own category is kept in All Products.", False),
        ("Price Compare: products sold on both Circle and Fiz, matched on barcode (exact same product and pack size).", False),
        ("", False),
        ("Caveats", True),
        ("Talabat Mart's count reflects how far the website collection had got when this file was built.", False),
        ("Delivery areas differ slightly between sources; prices are usually the same across Kuwait for these platforms, "
         "but this has not been verified.", False),
        ("Data is for internal research only.", False),
    ]
    for i, (txt, bold) in enumerate(notes, start=2):
        c = nt.cell(i, 2, txt)
        c.font = font(bold=bold, size=12 if bold else 10, color=NAVY if bold else "000000")
        c.alignment = Alignment(wrap_text=True, vertical="top")

    out = out or ROOT / "exports" / f"grocery-prices-{day}.xlsx"
    Path(out).parent.mkdir(exist_ok=True)
    wb.save(out)
    print(f"saved {out}: {len(df)} products, {len(both)} matched, {len(deals)} offers")
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--day")
    ap.add_argument("--out")
    a = ap.parse_args()
    build(a.day, a.out)
