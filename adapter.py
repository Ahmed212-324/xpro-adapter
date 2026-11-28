# -*- coding: utf-8 -*-
"""X Pro Store -> SMM API v2 adapter for X2Panel.

Exposes the SMM panel API shape X2Panel expects and proxies it to
X Pro Store's REST API (https://xprostore.store/api/v1).

Env:
  XPRO_BASE_URL   default https://xprostore.store/api/v1
  XPRO_API_KEY    X Pro bk_ key (required)
  PANEL_KEY       shared key the panel must send as `key` (required)
  MARKUP_PERCENT  default 50
  EGP_PER_USD     default 56.04 (used to convert X Pro EGP prices to USD)
  RATE_MODE       'unit' (price per single unit) or 'per1000' (SMM classic)
"""
import json
import os
import ssl
import sys
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

XPRO_BASE = os.environ.get("XPRO_BASE_URL", "https://xprostore.store/api/v1").rstrip("/")
XPRO_KEY = os.environ.get("XPRO_API_KEY", "").strip()
PANEL_KEY = os.environ.get("PANEL_KEY", "").strip()
MARKUP = float(os.environ.get("MARKUP_PERCENT", "50"))
EGP_PER_USD = float(os.environ.get("EGP_PER_USD", "56.04"))
RATE_MODE = os.environ.get("RATE_MODE", "unit").strip().lower()
# Services hidden temporarily at Ahmed's request (221 = eSIM 500MB, supplier returns HTTP 500 on orders).
HIDDEN_IDS = {x.strip() for x in os.environ.get("HIDDEN_IDS", "221").split(",") if x.strip()}
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
CTX = ssl.create_default_context()


def xpro(method, path, body=None, timeout=30):
    url = XPRO_BASE + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, method=method, data=data, headers={
        "Authorization": "Bearer " + XPRO_KEY,
        "Content-Type": "application/json",
        "User-Agent": UA,
        "Accept": "application/json",
    })
    with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
        return json.loads(r.read().decode())


def sale_usd(egp_price):
    return round(float(egp_price) * (1 + MARKUP / 100.0) / EGP_PER_USD, 4)


def _cat_name(cat):
    if isinstance(cat, dict):
        return (cat.get("name_ar") or cat.get("name_en") or "X Pro").strip()
    return (cat or "X Pro").strip() if isinstance(cat, str) else "X Pro"


def services():
    # X Pro retired by owner decision: expose no services so the panel hides every X Pro product.
    # one inert placeholder (never imported) so the panel does not treat the list as empty
    return [{"service": "retired-0", "name": "X Pro retired", "type": "Default", "category": "retired",
             "rate": "999", "min": "1", "max": "1", "refill": False, "cancel": False,
             "active": False, "stock": 0, "description": "retired"}]


def _services_old():
    out, cursor, seen = [], None, 0
    while True:
        path = "/services?limit=100" + (("&cursor=" + urllib.parse.quote(str(cursor))) if cursor else "")
        payload = xpro("GET", path)
        for it in payload.get("data", []):
            # Hide services that are out of stock or inactive at X Pro: the
            # panel sync then treats them as removed and hides them.
            if str(it.get("id")) in HIDDEN_IDS or it.get("stock_status") == "out_of_stock" or not it.get("is_active", True):
                continue
            name = (it.get("name_ar") or it.get("name_en") or str(it.get("id"))).strip()
            price = sale_usd(it.get("price_amount") or 0)
            rate = price if RATE_MODE != "per1000" else round(price * 1000, 4)
            stock = it.get("available_inventory_count")
            if it.get("track_inventory"):
                minq, maxq = 1, max(1, int(stock or 1))
            else:
                minq, maxq = 1, 100
            out.append({
                "service": str(it.get("id")),
                "name": name,
                "type": "Default",
                "category": _cat_name(it.get("category")),
                "rate": str(rate),
                "min": str(minq),
                "max": str(maxq),
                "refill": False,
                "cancel": False,
                "active": bool(it.get("is_active", True)),
                "stock": stock,
                "description": (it.get("description_ar") or it.get("description_en") or ""),
            })
        cursor = payload.get("next_cursor")
        seen += 1
        if not cursor or seen > 50:
            break
    return out


def balance():
    w = xpro("GET", "/me/wallet").get("data", {})
    egp = float(w.get("balance") or 0)
    return {"balance": str(round(egp / EGP_PER_USD, 4)),
            "balance_egp": str(egp), "currency": "USD"}


def add_order(params):
    return {"error": "X Pro retired"}


def _add_order_old(params):
    sid = params.get("service") or params.get("service_id")
    qty = int(float(params.get("quantity") or 1))
    body = {"service_id": int(float(sid)), "quantity": qty}
    link = params.get("link")
    if link:
        body["target"] = link
    headers_key = params.get("idempotency_key")
    url = XPRO_BASE + "/orders"
    data = json.dumps(body).encode()
    hdrs = {"Authorization": "Bearer " + XPRO_KEY, "Content-Type": "application/json",
            "User-Agent": UA, "Accept": "application/json"}
    if headers_key:
        hdrs["Idempotency-Key"] = headers_key
    req = urllib.request.Request(url, method="POST", data=data, headers=hdrs)
    with urllib.request.urlopen(req, timeout=45, context=CTX) as r:
        d = json.loads(r.read().decode())
    o = d.get("data", d)
    return {"order": str(o.get("order_number") or o.get("id") or ""), "status": o.get("status", "")}


class Handler(BaseHTTPRequestHandler):
    server_version = "xpro-adapter/1.0"

    def _send(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def do_GET(self):
        if self.path in ("/", "/health", "/healthz"):
            return self._send(200, {"ok": True, "service": "xpro-adapter",
                                    "configured": bool(XPRO_KEY and PANEL_KEY),
                                    "markup": MARKUP, "egp_per_usd": EGP_PER_USD,
                                    "rate_mode": RATE_MODE})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8", "replace") if length else ""
        params = {}
        ctype = (self.headers.get("Content-Type") or "").lower()
        if "application/json" in ctype:
            try:
                params = json.loads(raw or "{}")
            except Exception:
                params = {}
        else:
            params = dict(urllib.parse.parse_qsl(raw))
        if not params and self.path:
            q = urllib.parse.urlparse(self.path).query
            params = dict(urllib.parse.parse_qsl(q))
        key = str(params.get("key") or self.headers.get("X-Api-Key") or "")
        if not PANEL_KEY or key != PANEL_KEY:
            return self._send(200, {"error": "invalid key"})
        action = (params.get("action") or "").strip().lower()
        try:
            if action == "services":
                return self._send(200, services())
            if action == "balance":
                return self._send(200, balance())
            if action == "add":
                return self._send(200, add_order(params))
            if action in ("status", "orders"):
                return self._send(200, {"error": "status not supported"})
            return self._send(200, {"error": "unknown action"})
        except Exception as e:  # noqa: BLE001
            return self._send(200, {"error": "upstream: %s" % str(e)[:200]})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "10000"))
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
