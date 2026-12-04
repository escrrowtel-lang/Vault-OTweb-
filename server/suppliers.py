    for attempt in (1, 2, 3, 4):  # a big catalog can be slow to start or the supplier can be busy for a moment: wait and retry before giving up
        try:
            status, ctype, body = request(row, path, timeout=240, limit=25_000_000)
        except ApiError as e:
            if attempt == 4 or e.status not in (502, 504):
                raise
            time.sleep(5 * attempt)
            continue
        if status in (429, 502, 503, 504) and attempt < 4:
            time.sleep(8 * attempt)
            continue
        break
    if status in (429, 502, 503, 504):
        raise ApiError(400, "The supplier is busy right now (HTTP %d); the products already imported stay and it will try again in a few minutes" % status)
    if status != 200:
        raise ApiError(400, "Supplier returned HTTP %d for %s" % (status, path))
"""Supplier (reseller) API credentials, managed from the admin panel.

The API key is stored server-side only. It is never sent back to a browser (only a masked tail),
and outbound requests are limited to public https hosts.
"""
import ipaddress
import json
import os
import re
import secrets
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

import db
import store
from db import ApiError, tx

HEADER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,40}$")


def mask(key):
    return ("\u2022" * 8 + key[-4:]) if len(key) >= 8 else ("\u2022" * 8 if key else "")


def public(row):
    return {"id": row["id"], "name": row["name"], "base_url": row["base_url"], "auth_mode": row["auth_mode"],
            "auth_header": row["auth_header"], "active": bool(row["active"]), "kind": row["kind"], "auto_sync": bool(row["auto_sync"]),
            "catalog_path": row["catalog_path"], "markup": row["markup"], "rate": row["rate"], "sync_note": row["sync_note"], "synced_at": row["synced_at"], "key_hint": mask(row["api_key"]),
            "has_key": bool(row["api_key"])}


def check_url(url):
    u = urllib.parse.urlparse(url or "")
    if u.scheme != "https" or not u.hostname or u.username or u.password:
        raise ApiError(400, "Base URL must be a public https:// address")
    try:
        infos = socket.getaddrinfo(u.hostname, u.port or 443, proto=socket.IPPROTO_TCP)
    except OSError:
        raise ApiError(400, "Could not resolve this host")
    for i in infos:
        ip = ipaddress.ip_address(i[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            raise ApiError(400, "Private or local addresses are not allowed")
    return url.rstrip("/")


def save(conn, data, existing_id=None):
    name = str(data.get("name", "")).strip()[:60]
    if not name:
        raise ApiError(400, "Name is required")
    base = check_url(str(data.get("base_url", "")).strip())
    mode = data.get("auth_mode", "header")
    if mode not in ("header", "bearer"):
        raise ApiError(400, "Invalid auth mode")
    header = str(data.get("auth_header", "X-API-Key")).strip() or "X-API-Key"
    if not HEADER_RE.match(header):
        raise ApiError(400, "Invalid header name")
    key = str(data.get("api_key", "")).strip()
    kind = data.get("kind", "generic")
    if kind == "buyer" and key:  # pasted text often carries extra words or line breaks: keep just the tgb_ key
        m = re.search(r"tgb_[A-Za-z0-9]{8,}", key)
        if m:
            key = m.group(0)
    if len(key) > 500 or re.search(r"[\s\r\n]", key):
        raise ApiError(400, "Invalid API key: it must be one single word with no spaces or line breaks. Copy only the key itself.")
    active = 1 if data.get("active", 1) in (1, True, "1") else 0
    if kind not in ("generic", "prodseller", "buyer"):
        raise ApiError(400, "Invalid API type")
    rate = str(data.get("rate", "") or "").strip()
    if rate:
        try:
            if Decimal(rate) <= 0 or Decimal(rate) > 10_000_000:
                raise InvalidOperation
        except InvalidOperation:
            raise ApiError(400, "Supplier currency rate must be a positive number (for example 26000)")
    elif kind == "buyer":
        raise ApiError(400, "Enter how many supplier-currency units equal 1 USD (for example 26000 for VND)")
    sync = 1 if data.get("auto_sync", 0) in (1, True, "1") else 0
    markup = str(data.get("markup", "") if data.get("markup") is not None else "").strip()
    if markup:
        try:
            if not 0 <= float(markup) <= 1000:
                raise ValueError
        except ValueError:
            raise ApiError(400, "Markup must be between 0 and 1000 percent")
    with tx(conn):
        if existing_id:
            cur = conn.execute("SELECT * FROM suppliers WHERE id=?", (existing_id,)).fetchone()
            if not cur:
                raise ApiError(404, "Supplier not found")
            key = key or cur["api_key"]  # blank = keep the saved key
            conn.execute("UPDATE suppliers SET name=?,base_url=?,auth_mode=?,auth_header=?,api_key=?,active=?,kind=?,auto_sync=?,rate=?,markup=?,sync_note='',synced_at=0 WHERE id=?",
                         (name, base, mode, header, key, active, kind, sync, rate, markup or cur["markup"], existing_id))
            return existing_id
        return conn.execute("INSERT INTO suppliers(name,base_url,auth_mode,auth_header,api_key,active,created_at,kind,auto_sync,rate,markup) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                            (name, base, mode, header, key, active, store.now(), kind, sync, rate, markup or "20")).lastrowid


def _join(base, path):
    """base_url + path, without doubling a prefix the base already ends with (e.g. base .../v1 and path /v1/products)."""
    bp = urllib.parse.urlparse(base).path.rstrip("/")
    if bp and (path == bp or path.startswith(bp + "/")):
        path = path[len(bp):] or "/"
    return base + path


def request(row, path, timeout=10, limit=200_000, method="GET", body=None, extra=None):
    """Call base_url + path using the stored key. Returns (status, content_type, text)."""
    if not str(path).startswith("/") or "\n" in path or "\r" in path or " " in path:
        raise ApiError(400, "Path must start with / (for example /balance)")
    buyer = row["kind"] == "buyer"
    if buyer and row["api_key"]:  # "Buyer API": the key travels as ?key= on GET and as "key" in the JSON body on POST
        if body is None:
            path += ("&" if "?" in path else "?") + "key=" + urllib.parse.quote(row["api_key"], safe="")
        else:
            body = dict(body, key=row["api_key"])
    url = _join(check_url(row["base_url"]), path)
    headers = {"Accept": "application/json", "User-Agent": "VaultStore/1"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    headers.update(extra or {})
    if row["api_key"] and not buyer:
        if row["auth_mode"] == "bearer":
            headers["Authorization"] = "Bearer " + row["api_key"]
        else:
            headers[row["auth_header"]] = row["api_key"]

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None

    opener = urllib.request.build_opener(NoRedirect)
    data = json.dumps(body).encode() if body is not None else None
    try:
        with opener.open(urllib.request.Request(url, data=data, headers=headers, method=method), timeout=timeout) as r:
            buf, deadline = [], time.time() + (max(timeout * 2, 20) if timeout < 100 else timeout + 120)  # the socket timeout is per read, so a trickling reply needs its own total limit
            got = 0
            while got < limit:
                chunk = r.read(min(65536, limit - got))
                if not chunk:
                    break
                buf.append(chunk)
                got += len(chunk)
                if time.time() > deadline:
                    raise ApiError(504, "The supplier answered too slowly (%d KB received)" % (got // 1024))
            return r.status, r.headers.get("Content-Type", ""), b"".join(buf).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type", ""), e.read(20_000).decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as e:
        raise ApiError(502, "Could not reach the supplier: %s" % type(e).__name__)


def test(row, path):
    status, ctype, body = request(row, path)
    if row["api_key"]:
        body = body.replace(row["api_key"], "[hidden]")
    out = {"status": status, "ok": 200 <= status < 300, "content_type": ctype, "preview": body[:700]}
    try:
        j = json.loads(body)
        out["json"] = True
        out["keys"] = list(j.keys())[:12] if isinstance(j, dict) else "list(%d)" % len(j)
    except ValueError:
        out["json"] = False
    return out


# ------------------------------------------------------------------ catalog discovery + import
CANDIDATES = ["/api/v2/telegram-buyer/products", "/products", "/v1/products", "/api/products", "/api/v1/products", "/catalog", "/v1/catalog", "/api/catalog",
              "/api/reseller/products", "/api/reseller/v1/products", "/api/reseller/catalog", "/products/list", "/shop/products",
              "/categories", "/v1/categories"]
LIST_KEYS = ("products", "data", "items", "results", "result", "catalog", "categories", "list", "plans")


def _get(d, names):
    low = {str(k).lower(): v for k, v in d.items()}
    for n in names:
        v = low.get(n.lower())
        if v not in (None, "", [], {}):
            return v
    return None


def extract(j, cat=""):
    """Find product-like dicts in any reasonable catalog JSON. Returns [(category_name, item_dict)]."""
    out = []
    if isinstance(j, dict):
        for k in LIST_KEYS:
            if k in j and isinstance(j[k], (list, dict)):
                return extract(j[k], cat)
        return []
    if isinstance(j, list):
        for it in j:
            if not isinstance(it, dict):
                continue
            sub = _get(it, ["products", "items", "plans"])
            if isinstance(sub, list) and sub and isinstance(sub[0], dict) and not _get(it, ["price", "unit_price"]):
                out += extract(sub, str(_get(it, ["name", "title"]) or cat))
            else:
                out.append((cat, it))
    return out


def to_cents(v, cents_unit):
    try:
        d = Decimal(re.sub(r"[^0-9.\-]", "", str(v)) or "x")
    except InvalidOperation:
        return None
    if cents_unit:
        d = d / 100
    if d < 0:
        return None
    return int((d * 100).to_integral_value(ROUND_HALF_UP))


VARIANT_KEYS = ["variants", "plans", "options", "durations", "tiers", "packages", "pricing", "prices", "skus", "editions"]


def _expand(cat, it):
    """A product without its own price but with a list of priced variants (durations, plans) becomes one item per variant."""
    if _get(it, ["price", "resellerPrice", "reseller_price", "unitPrice", "unit_price", "wholesalePrice", "wholesale_price"]) is not None:
        return [(cat, it)]
    for k in VARIANT_KEYS:
        v = _get(it, [k])
        if isinstance(v, dict):
            v = [dict(val, name=val.get("name", key)) if isinstance(val, dict) else {"name": key, "price": val} for key, val in v.items()]
        if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
            out = []
            base = str(_get(it, ["name", "title", "productName", "product_name"]) or "")
            for x in v:
                vn = _get(x, ["name", "title", "label", "duration", "period", "plan"])
                x = dict(x)
                x["name"] = ("%s - %s" % (base, vn) if vn else base)
                for kk in ("category", "categoryName", "image", "imageUrl", "image_url", "description", "requiresEmailActivation"):
                    if _get(x, [kk]) is None and _get(it, [kk]) is not None:
                        x[kk] = it[kk]
                if _get(x, ["id", "_id", "productId", "product_id", "sku", "uuid", "slug", "code"]) is None:
                    continue
                out.append((cat, x))
            if out:
                return out
    return [(cat, it)]


def describe(j, limit=700):
    """Short structural summary of a JSON reply, for the admin when no products are recognised (never contains headers or keys)."""
    def shape(v, d=0):
        if isinstance(v, dict):
            return {k: shape(x, d + 1) if d < 2 else type(x).__name__ for k, x in list(v.items())[:12]}
        if isinstance(v, list):
            return [shape(v[0], d + 1)] if v else []
        return v if isinstance(v, (int, float, bool)) or v is None else str(v)[:40]
    return json.dumps(shape(j), ensure_ascii=False)[:limit]


def _buyer_unsupported(it):
    """Slot / account-upgrade products need extra customer input (months, accounts) that the store checkout does not collect, so they are skipped."""
    req = it.get("purchaseRequirements") if isinstance(it.get("purchaseRequirements"), dict) else {}
    ptype = str(it.get("productType") or "").lower()
    return bool(ptype.startswith("slot") or ptype == "upgrade_account" or req.get("customerEmail") or req.get("customerAccounts") or req.get("slotMonths"))


def normalize(j, cents_unit=False, rate=None, buyer=False):
    items = []
    flat = [pair for c0, it0 in extract(j) for pair in _expand(c0, it0)]
    for cat, it in flat:
        price = to_cents(_get(it, ["resellerPrice", "reseller_price", "wholesale_price", "wholesalePrice", "price", "unitPrice", "unit_price",
                                   "sellPrice", "sell_price", "cost", "rate", "amount"]), cents_unit)
        name = _get(it, ["name", "title", "productName", "product_name"])
        ext = _get(it, ["id", "_id", "productId", "product_id", "sku", "uuid", "slug", "code"])
        if price is None or not name or ext is None:
            continue
        if buyer and _buyer_unsupported(it):
            continue
        if rate:  # supplier currency (e.g. VND) -> USD cents
            price = int((Decimal(price) / Decimal(str(rate))).to_integral_value(ROUND_HALF_UP))
        c = _get(it, ["category", "categoryName", "category_name", "type", "group"])
        if isinstance(c, dict):
            c = _get(c, ["name", "title"])
        av = it.get("availability") if isinstance(it.get("availability"), dict) else None
        stock = av.get("available") if av else _get(it, ["stock", "quantity", "qty", "available", "inStock", "in_stock"])
        if stock is None and "stock" in {str(k).lower() for k in it}:
            stock = _get(it, ["inStock", "in_stock"])  # stock: null (custom delivery) + inStock flag
        note = ""
        if isinstance(stock, bool):
            stock, note = (999 if stock else 0), "availability only"
        elif stock is None and isinstance(_get(it, ["inStock", "in_stock", "available"]), bool):
            stock, note = (999 if _get(it, ["inStock", "in_stock", "available"]) else 0), "availability only"
        else:
            try:
                stock = max(0, int(float(stock))) if stock is not None else 0
            except (TypeError, ValueError):
                stock = 0
        img = _get(it, ["imageUrl", "image_url", "image", "thumbnail", "logo", "icon", "img", "picture"])
        if isinstance(img, dict):
            img = _get(img, ["url", "src"])
        items.append({"ext": str(ext)[:120], "name": str(name).strip()[:120], "category": str(c or cat or "General")[:60],
                      "description": str(_get(it, ["description", "desc", "details", "about"]) or "")[:2000],
                      "cost": price, "needs_email": bool(_get(it, ["requiresEmailActivation", "requires_email_activation", "requiresEmail"])), "stock": stock, "stock_note": note, "image": img if isinstance(img, str) else ""})
    return items


def discover(row):
    found = []
    for path in CANDIDATES:
        try:
            status, ctype, body = request(row, path, timeout=6)
            j = json.loads(body) if status == 200 else None
        except (ApiError, ValueError):
            continue
        if j is None:
            continue
        n = len(normalize(j, False, row["rate"] or None, row["kind"] == "buyer"))
        if n:
            found.append({"path": path, "count": n})
    return found


def _download_image(url):
    try:
        check_url(url)
        req = urllib.request.Request(url, headers={"User-Agent": "VaultStore/1", "Accept": "image/*"})
        with urllib.request.build_opener().open(req, timeout=10) as r:
            raw = r.read(1_000_001)
    except Exception:
        return ""
    if len(raw) > 1_000_000 or len(raw) < 100:
        return ""
    ext = ".png" if raw.startswith(b"\x89PNG") else ".jpg" if raw.startswith(b"\xff\xd8\xff") else ".webp" if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP" else ""
    if not ext:
        return ""
    name = secrets.token_hex(8) + ext
    try:
        with open(os.path.join(db.UPLOAD_DIR, name), "wb") as f:
            f.write(raw)
    except OSError:
        return ""
    return "/uploads/" + name


BUYER_CATALOG = "/api/v2/telegram-buyer/products"
KEY_REJECTED = "Key rejected by the supplier"


def sync(conn, row):
    """Bring EVERY product of an enabled supplier into the store (new ones created, known ones refreshed) with no manual import.
    The catalog path is found by itself the first time, then remembered. The result is saved as a note shown in the admin."""
    try:
        path = row["catalog_path"] or (BUYER_CATALOG if row["kind"] == "buyer" else "")
        if not path:
            found = discover(row)
            if not found:
                raise ApiError(400, "No product list found automatically. Open Import products once and enter the path from the supplier's docs.")
            path = found[0]["path"]
        out = import_catalog(conn, row, path, float(row["markup"] or 0), bool(row["cents"]), dry=False)
        note = "%d products · %d new · %d updated" % (out["total"], out["created"], out["updated"])
    except Exception as e:
        msg = str(getattr(e, "msg", None) or e)
        out, note = None, "Sync failed: %s" % msg
        if "HTTP 401" in msg or "HTTP 403" in msg:  # a wrong key must not be retried every 10 minutes (suppliers penalise repeated bad keys)
            note = KEY_REJECTED + ". Edit the supplier, paste the correct key and save. Auto-sync is paused until then."
    conn.execute("UPDATE suppliers SET sync_note=?, synced_at=? WHERE id=?", (note[:300], store.now(), row["id"]))
    store.clear_public_cache()
    return out


def _bulk_local(conn, row, todo, changed, cats, akeys, have):
    """SQLite (the database is on this machine, queries are instant): simple per-product writes in small transactions."""
    for it, m, aid in changed:
        with tx(conn):  # re-sync: refresh price and stock only, keep the admin's own edits to name/description/image
            conn.execute("UPDATE variations SET price=?, stock=? WHERE id=?", (it["price"], it["stock"], m["variation_id"]))
            conn.execute("UPDATE supplier_items SET cost=?, needs_email=? WHERE id=?", (it["cost"], 1 if it["needs_email"] else 0, m["sid"]))
            if aid:
                conn.execute("UPDATE products SET app_id=? WHERE id=? AND app_id=0", (aid, m["product_id"]))
    created = 0
    for i in range(0, len(todo), 40):
        with tx(conn):
            for it in todo[i:i + 40]:
                cid = cats.get(it["category"])
                if cid is None:
                    cid = cats[it["category"]] = conn.execute("INSERT INTO categories(name) VALUES(?)", (it["category"],)).lastrowid
                pid = conn.execute("INSERT INTO products(category_id,name,description,mode,glyph,color,app_id) VALUES(?,?,?,?,?,?,?)",
                                   (cid, it["name"], it["description"], "manual", "mono", "#0ea5e9", store.match_app(akeys, it["name"]))).lastrowid
                vid = conn.execute("INSERT INTO variations(product_id,name,price,min_qty,max_qty,stock) VALUES(?,?,?,?,?,?)",
                                   (pid, "Standard", it["price"], 1, 10 if row["kind"] in ("prodseller", "buyer") else 1, it["stock"])).lastrowid
                conn.execute("INSERT INTO supplier_items(supplier_id,external_id,product_id,variation_id,cost,needs_email) VALUES(?,?,?,?,?,?)",
                             (row["id"], it["ext"], pid, vid, it["cost"], 1 if it["needs_email"] else 0))
                have[it["ext"]] = {"product_id": pid}
                created += 1
        conn.execute("UPDATE suppliers SET sync_note=? WHERE id=?", ("Importing… %d of %d new products saved" % (min(i + 40, len(todo)), len(todo)), row["id"]))
    return created, len(changed)


def _bulk_pg(conn, row, todo, changed, cats, akeys, have):
    """Remote Postgres: every query is a slow network round trip, so the whole import is a handful of statements that carry all rows as JSON."""
    for it in todo:  # categories: usually none are new
        if it["category"] not in cats:
            cats[it["category"]] = conn.execute("INSERT INTO categories(name) VALUES(?)", (it["category"],)).lastrowid
    max_qty = 10 if row["kind"] in ("prodseller", "buyer") else 1
    created = 0
    if todo:
        n = len(todo)
        pids = [r[0] for r in conn.execute("SELECT nextval(pg_get_serial_sequence('products','id')) FROM generate_series(1,%d)" % n).fetchall()]
        vids = [r[0] for r in conn.execute("SELECT nextval(pg_get_serial_sequence('variations','id')) FROM generate_series(1,%d)" % n).fetchall()]
        rows = [{"ext": it["ext"], "name": it["name"], "description": it["description"], "category_id": cats[it["category"]],
                 "app_id": store.match_app(akeys, it["name"]) or 0, "price": it["price"], "stock": it["stock"], "max_qty": max_qty, "cost": it["cost"],
                 "needs_email": 1 if it["needs_email"] else 0, "pid": pids[i], "vid": vids[i]} for i, it in enumerate(todo)]
        with tx(conn):
            conn.execute(
                "WITH s AS (SELECT * FROM json_to_recordset(?::json) AS x(ext text, name text, description text, category_id bigint, app_id bigint, price bigint, "
                "stock bigint, max_qty bigint, cost bigint, needs_email bigint, pid bigint, vid bigint)), "
                "p AS (INSERT INTO products(id,category_id,name,description,mode,glyph,color,app_id) SELECT pid,category_id,name,description,'manual','mono','#0ea5e9',app_id FROM s), "
                "v AS (INSERT INTO variations(id,product_id,name,price,min_qty,max_qty,stock) SELECT vid,pid,'Standard',price,1,max_qty,stock FROM s) "
                "INSERT INTO supplier_items(supplier_id,external_id,product_id,variation_id,cost,needs_email) SELECT " + str(int(row["id"])) + ",ext,pid,vid,cost,needs_email FROM s",
                (json.dumps(rows),))
        for it, r in zip(todo, rows):
            have[it["ext"]] = {"product_id": r["pid"]}
        created = n
    if changed:
        rows = [{"vid": m["variation_id"], "sid": m["sid"], "pid": m["product_id"], "price": it["price"], "stock": it["stock"], "cost": it["cost"],
                 "needs_email": 1 if it["needs_email"] else 0, "app_id": aid} for it, m, aid in changed]
        rec = "json_to_recordset(?::json) AS s(vid bigint, sid bigint, pid bigint, price bigint, stock bigint, cost bigint, needs_email bigint, app_id bigint)"
        data = json.dumps(rows)
        with tx(conn):
            conn.execute("UPDATE variations SET price=s.price, stock=s.stock FROM " + rec + " WHERE variations.id=s.vid", (data,))
            conn.execute("UPDATE supplier_items SET cost=s.cost, needs_email=s.needs_email FROM " + rec + " WHERE supplier_items.id=s.sid", (data,))
            conn.execute("UPDATE products SET app_id=s.app_id FROM " + rec + " WHERE products.id=s.pid AND s.app_id<>0 AND products.app_id=0", (data,))
    return created, len(changed)


def import_catalog(conn, row, path, markup_pct, cents_unit, dry=True):
    for attempt in (1, 2, 3):  # a big catalog can be slow to start or stall once; retry before giving up
        try:
            status, ctype, body = request(row, path, timeout=240, limit=25_000_000)
            break
        except ApiError as e:
            if attempt == 3 or e.status not in (502, 504):
                raise
            time.sleep(3)
    if status != 200:
        raise ApiError(400, "Supplier returned HTTP %d for %s" % (status, path))
    try:
        j = json.loads(body)
    except ValueError:
        raise ApiError(400, "The supplier did not return JSON")
    rate = row["rate"] or None
    if row["kind"] == "buyer" and isinstance(j, dict) and str(j.get("walletCurrency", "")).upper() in ("USD", "USDT"):
        rate = None  # prices are already in dollars: a VND rate would turn them into ~0
    items = normalize(j, cents_unit, rate, row["kind"] == "buyer")
    if not items:
        try:
            shape = describe(json.loads(body))
        except ValueError:
            shape = ""
        raise ApiError(400, "No products recognised in this response. Structure received: %s" % shape)
    k = Decimal(1) + Decimal(str(markup_pct)) / 100
    if not dry:
        conn.execute("UPDATE suppliers SET sync_note=? WHERE id=?", ("Importing %d products…" % len(items), row["id"]))
    for it in items:
        it["price"] = int((Decimal(it["cost"]) * k).to_integral_value(ROUND_HALF_UP))
    if dry:
        return {"total": len(items), "preview": items[:12]}
    akeys = store.app_keys(conn)
    cats = {r["name"]: r["id"] for r in conn.execute("SELECT id,name FROM categories").fetchall()}
    # ONE query for everything already imported, so a re-sync only writes what really changed (the database may be remote: every query costs a round trip)
    cols = ("sid", "external_id", "product_id", "variation_id", "cost", "needs_email", "vprice", "vstock", "app_id")
    have = {m["external_id"]: {k: m[k] for k in cols} for m in conn.execute(
        "SELECT si.id sid, si.external_id, si.product_id, si.variation_id, si.cost, si.needs_email, v.price vprice, v.stock vstock, p.app_id "
        "FROM supplier_items si JOIN variations v ON v.id=si.variation_id JOIN products p ON p.id=si.product_id WHERE si.supplier_id=?", (row["id"],)).fetchall()}
    todo, changed = [], []
    for it in items:
        m = have.get(it["ext"])
        if m is None:
            todo.append(it)
            continue
        aid = 0 if m["app_id"] else store.match_app(akeys, it["name"])  # a product that has no app yet joins the app its name mentions
        if m["vprice"] != it["price"] or m["vstock"] != it["stock"] or m["cost"] != it["cost"] or bool(m["needs_email"]) != bool(it["needs_email"]) or aid:
            changed.append((it, m, aid))
    if db.USE_PG:
        try:
            created, updated = _bulk_pg(conn, row, todo, changed, cats, akeys, have)
        except Exception as e:  # never lose the import: fall back to the slower one-by-one way
            import sys
            print("bulk import failed (%s); using the slow way" % e, file=sys.stderr, flush=True)
            created, updated = _bulk_local(conn, row, todo, changed, cats, akeys, have)
    else:
        created, updated = _bulk_local(conn, row, todo, changed, cats, akeys, have)
    # products the supplier no longer lists become unavailable instead of keeping stale stock
    seen = {it["ext"] for it in items}
    with tx(conn):
        for ext, m in have.items():
            if ext not in seen and "variation_id" in m and m["vstock"]:
                conn.execute("UPDATE variations SET stock=0 WHERE id=?", (m["variation_id"],))
        conn.execute("UPDATE suppliers SET catalog_path=?, markup=?, cents=? WHERE id=?", (path, str(markup_pct), 1 if cents_unit else 0, row["id"]))
    # images (outside the DB transaction), bounded so one request cannot run forever
    t0, imgs = time.time(), 0
    noimg = {r["id"] for r in conn.execute("SELECT id FROM products WHERE image=''").fetchall()}
    for it in items:
        m = have.get(it["ext"])
        if not it["image"] or not m or m["product_id"] not in noimg:
            continue
        if time.time() - t0 > 45:
            break
        url = _download_image(it["image"])
        if url:
            conn.execute("UPDATE products SET image=? WHERE id=?", (url, m["product_id"]))
            imgs += 1
    return {"created": created, "updated": updated, "images": imgs, "total": len(items)}
