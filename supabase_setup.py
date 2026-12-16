"""
One-time: create the Supabase project for the online dashboard and put DATABASE_URL in .env.

Needs SUPABASE_ACCESS_TOKEN in .env (supabase.com > Account > Access Tokens). Nothing secret is printed.
    python supabase_setup.py            # creates project "grocery-prices"
"""
import secrets
import sys
import time
from pathlib import Path

import requests

import db

API = "https://api.supabase.com/v1"
ENV = Path(__file__).parent / ".env"
NAME = "grocery-prices"
REGION = "us-east-1"  # Streamlit Community Cloud runs in the US, so the dashboard is fastest here


def env_set(key, value):
    lines = ENV.read_text(encoding="utf-8").splitlines() if ENV.exists() else []
    lines = [l for l in lines if not l.startswith(f"{key}=")] + [f"{key}={value}"]
    ENV.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    import os
    db._load_env()
    tok = os.environ.get("SUPABASE_ACCESS_TOKEN")
    if not tok:
        sys.exit("Put SUPABASE_ACCESS_TOKEN=... in .env first (supabase.com > Account > Access Tokens).")
    s = requests.Session()
    s.headers["Authorization"] = f"Bearer {tok}"

    def call(method, path, **kw):
        r = s.request(method, API + path, timeout=60, **kw)
        if r.status_code >= 400:
            sys.exit(f"{method} {path} failed: {r.status_code} {r.text[:300]}")
        return r.json() if r.text else None

    projects = call("GET", "/projects")
    proj = next((p for p in projects if p["name"] == NAME), None)
    if proj and not os.environ.get("SUPABASE_DB_PASSWORD"):
        sys.exit(f"Project {NAME} already exists but its password is not in .env. Reset it in the Supabase "
                 "dashboard (Database > Settings) and put SUPABASE_DB_PASSWORD=... in .env, then re-run.")
    if not proj:
        orgs = call("GET", "/organizations")
        if not orgs:
            sys.exit("No Supabase organization on this account. Create one at supabase.com/dashboard first.")
        org = orgs[0]
        print(f"Creating project {NAME} in organization '{org['name']}', region {REGION} ...")
        pw = secrets.token_urlsafe(24)
        env_set("SUPABASE_DB_PASSWORD", pw)  # saved before the call, so it is never lost
        os.environ["SUPABASE_DB_PASSWORD"] = pw
        proj = call("POST", "/projects", json={
            "name": NAME, "organization_id": org.get("slug") or org["id"], "db_pass": pw,
            "region": REGION, "plan": "free"})
    ref = proj.get("ref") or proj["id"]
    env_set("SUPABASE_PROJECT_REF", ref)

    print("Waiting for the database to start (usually 1-3 minutes) ...")
    for _ in range(60):
        st = call("GET", f"/projects/{ref}").get("status")
        if st == "ACTIVE_HEALTHY":
            break
        time.sleep(10)
    else:
        sys.exit(f"Project is still '{st}'. Re-run this script in a few minutes.")

    # Session pooler: IPv4-friendly and works from Streamlit Cloud.
    pools = call("GET", f"/projects/{ref}/config/database/pooler")
    pool = pools[0] if isinstance(pools, list) else pools
    host = pool["db_host"]
    user = pool.get("db_user") or f"postgres.{ref}"
    url = f"postgresql+psycopg://{user}:{os.environ['SUPABASE_DB_PASSWORD']}@{host}:5432/postgres?sslmode=require"
    env_set("DATABASE_URL", url)
    print(f"Done. Project ref {ref}; DATABASE_URL written to .env (session pooler on {host}).")


if __name__ == "__main__":
    main()
