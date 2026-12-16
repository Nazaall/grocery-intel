"""
mitmproxy add-on used by ninja_scrape.py: saves the Ninja app's catalogue responses
(products and categories) to a JSON-lines file. Nothing else is stored: no request
headers, tokens or other traffic.

    mitmdump -s ninja_addon.py --set ninja_out=capture/ninja/2026-12-16.jsonl
"""
import json
import time

from mitmproxy import ctx, http

PATHS = ("/fahras/search/products", "/fahras/search/categories")


class NinjaSaver:
    def load(self, loader):
        loader.add_option("ninja_out", str, "capture/ninja/out.jsonl", "where to append responses")

    def response(self, flow: http.HTTPFlow):
        path = flow.request.path.split("?")[0]
        if "ananinja.com" not in flow.request.host or path not in PATHS:
            return
        if flow.response.status_code != 200:
            ctx.log.warn(f"ninja {path} -> {flow.response.status_code}")
            return
        try:
            body = json.loads(flow.response.content)
        except ValueError:
            return
        q = flow.request.query
        rec = {"ts": time.time(), "kind": path.rsplit("/", 1)[1],
               "categoryIds": q.get("categoryIds"), "status": q.get("status"), "body": body}
        with open(ctx.options.ninja_out, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


addons = [NinjaSaver()]
