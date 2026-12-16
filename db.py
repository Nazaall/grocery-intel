"""Storage layer: local SQLite file by default, or an online Postgres database
(e.g. Supabase) when DATABASE_URL is set in .env / environment / Streamlit secrets."""
import os
from pathlib import Path

import pandas as pd
from sqlalchemy import create_engine, text

ROOT = Path(__file__).parent


def _load_env():
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"'))


def database_url():
    _load_env()
    if os.environ.get("DEMO"):
        return f"sqlite:///{ROOT / 'prices_demo.db'}"
    url = os.environ.get("DATABASE_URL")
    if not url:
        try:
            import streamlit as st
            url = st.secrets.get("DATABASE_URL")
        except Exception:
            url = None
    url = url or f"sqlite:///{ROOT / 'prices.db'}"
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


_engine = None


def engine():
    global _engine
    if _engine is None:
        url = database_url()
        args = {"connect_timeout": 15} if url.startswith("postgresql") else {}
        _engine = create_engine(url, pool_pre_ping=True, connect_args=args)
        with _engine.begin() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(text(stmt))
        # migrate databases created before the barcode column existed
        from sqlalchemy import inspect
        if "barcode" not in [col["name"] for col in inspect(_engine).get_columns("prices")]:
            with _engine.begin() as c:
                c.execute(text("ALTER TABLE prices ADD COLUMN barcode TEXT"))
    return _engine


SCHEMA = """
CREATE TABLE IF NOT EXISTS prices (
    day TEXT, platform TEXT, store TEXT, product_id TEXT, name TEXT, brand TEXT,
    category TEXT, page_category TEXT, price REAL, original_price REAL,
    discount_pct REAL, in_stock INTEGER, size TEXT, url TEXT, scraped_at TEXT, barcode TEXT,
    PRIMARY KEY (day, platform, store, product_id)
);
CREATE TABLE IF NOT EXISTS matches (
    day TEXT, platform_a TEXT, platform_b TEXT, product_a TEXT, product_b TEXT, method TEXT, score INTEGER
);
CREATE INDEX IF NOT EXISTS matches_day ON matches (day);
CREATE TABLE IF NOT EXISTS runs (
    day TEXT, platform TEXT, store TEXT, products INTEGER, status TEXT, message TEXT,
    finished_at TEXT
)
"""

COLS = ["day", "platform", "store", "product_id", "name", "brand", "category", "page_category",
        "price", "original_price", "discount_pct", "in_stock", "size", "url", "scraped_at", "barcode"]


def save_prices(rows):
    """rows: list of dicts with COLS keys. Upserts on (day, platform, store, product_id)."""
    if not rows:
        return
    eng = engine()
    cols = ", ".join(COLS)
    vals = ", ".join(f":{c}" for c in COLS)
    if eng.dialect.name == "sqlite":
        sql = f"INSERT OR REPLACE INTO prices ({cols}) VALUES ({vals})"
    else:
        upd = ", ".join(f"{c}=EXCLUDED.{c}" for c in COLS[4:])
        sql = (f"INSERT INTO prices ({cols}) VALUES ({vals}) "
               f"ON CONFLICT (day, platform, store, product_id) DO UPDATE SET {upd}")
    with eng.begin() as c:
        c.execute(text(sql), [{k: r.get(k) for k in COLS} for r in rows])


def log_run(day, platform, store, products, status, message=""):
    import datetime as dt
    with engine().begin() as c:
        c.execute(text("INSERT INTO runs VALUES (:d,:p,:s,:n,:st,:m,:f)"),
                  dict(d=day, p=platform, s=store, n=products, st=status, m=message[:500],
                       f=dt.datetime.now().isoformat(timespec="seconds")))


def read_prices(columns=None):
    cols = ", ".join(columns) if columns else "*"
    return pd.read_sql(f"SELECT {cols} FROM prices", engine())


def read_runs():
    return pd.read_sql("SELECT * FROM runs", engine())
