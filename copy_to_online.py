"""
One-time: copy everything from the local prices.db into the online database (DATABASE_URL in .env).

    python copy_to_online.py

Safe to re-run: prices are upserted on (day, platform, store, product_id); run log rows
are only copied for days the online database doesn't have yet.
"""
import pandas as pd
from sqlalchemy import create_engine, text

import db

ROOT = db.ROOT


def main():
    url = db.database_url()
    if url.startswith("sqlite"):
        raise SystemExit("DATABASE_URL is not set in .env, so there is nowhere to copy to.")
    local = create_engine(f"sqlite:///{ROOT / 'prices.db'}")
    prices = pd.read_sql("SELECT * FROM prices", local)
    runs = pd.read_sql("SELECT * FROM runs", local)
    print(f"local: {len(prices)} price rows, {len(runs)} run rows")

    rows = prices.astype(object).where(prices.notna(), None).to_dict("records")
    for i in range(0, len(rows), 2000):
        db.save_prices(rows[i:i + 2000])
        print(f"  prices {min(i + 2000, len(rows))}/{len(rows)}")

    have = set(pd.read_sql("SELECT DISTINCT day FROM runs", db.engine()).day)
    new_runs = runs[~runs.day.isin(have)]
    with db.engine().begin() as c:
        for r in new_runs.astype(object).where(new_runs.notna(), None).to_dict("records"):
            c.execute(text("INSERT INTO runs VALUES (:day,:platform,:store,:products,:status,:message,:finished_at)"), r)
    online = pd.read_sql("SELECT platform, COUNT(*) AS n FROM prices GROUP BY platform", db.engine())
    print("online now:\n", online.to_string(index=False))


if __name__ == "__main__":
    main()
