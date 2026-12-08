"""HTTP server (sirf Python standard library, koi pip install nahi).

Run:  python3 server/app.py            (default 127.0.0.1:8000)
Env:  VAULT_DB, VAULT_UPLOADS, PORT, HOST
"""
import base64
import gzip
import json
import mimetypes
import os
import re
import secrets
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import db
import mailer
import autopay
import aivideo
import suppliers
import fulfil
import tgbot
import store
from db import ApiError, connect, tx, to_cents, get_settings

WEB_DIR = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "web"))
MAX_BODY = 64 * 1024
MAX_UPLOAD_BODY = 2_500_000
IMG_MAGIC = {b"\x89PNG\r\n\x1a\n": ".png", b"\xff\xd8\xff": ".jpg", b"RIFF": ".webp"}

ROUTES = []  # (method, compiled regex, func, level)  level: pub | user | admin


def route(method, pattern, level="user"):
    def deco(fn):
        ROUTES.append((method, re.compile("^" + pattern + "$"), fn, level))
        return fn
    return deco


# ------------------------------------------------------------ rate limit (memory)
_hits = {}


def limited(key, limit, window):
    t = time.time()
    if len(_hits) > 4000:  # forget old visitors so this table cannot grow without end
        for k in [k for k, v in _hits.items() if not v or v[-1] < t - 3700]:
            _hits.pop(k, None)
    arr = [x for x in _hits.get(key, []) if x > t - window]
    if len(arr) >= limit:
        _hits[key] = arr
        return True
    arr.append(t)
    _hits[key] = arr
    return False


class Req:
    def __init__(self, h, params, body, user, conn, ip):
        self.h, self.params, self.body, self.user, self.conn, self.ip = h, params, body, user, conn, ip
        self.set_cookie = None

    def need(self, *keys):
        for k in keys:
            if k not in self.body:
                raise ApiError(400, "%s is required" % k)
        return [self.body[k] for k in keys]


def rowdict(r):
    return {k: r[k] for k in r.keys()}


def money(rows, keys):
    out = []
    for r in rows:
        d = rowdict(r)
        for k in keys:
            d[k] = d[k] / 100
        out.append(d)
    return out


# ============================================================ PUBLIC / AUTH
@route("GET", "/api/catalog", "pub")
def api_catalog(r):
    return {"categories": store.public_catalog(r.conn), "apps": store.public_apps(r.conn)}


@route("GET", "/api/settings", "pub")
def api_settings(r):
    s = get_settings(r.conn)
    en = s["methods_enabled"].split(",")
    return {
        "store_name": s["store_name"], "methods": en,
        "min_deposit": s["min_deposit"], "max_deposit": s["max_deposit"], "usd_inr_rate": s["usd_inr_rate"],
        "upi_id": s["upi_id"] if "upi" in en else "", "upi_name": s["upi_name"], "upi_qr": s.get("upi_qr", "") if "upi" in en else "",
        "binance_id": s["binance_id"] if "binance_id" in en else "",
        "usdt_address": s["usdt_address"] if "usdt_bep20" in en else "",
        "support_text": s["support_text"], "support_url": s["support_url"], "contacts": _contacts(s),
        "google_client_id": s.get("google_client_id", ""),
        "upi_auto": s["upi_auto"] == "1" and bool(autopay.cfg(s, "imap_user", "IMAP_USER")),
        "binance_auto": s["binance_auto"] == "1" and bool(autopay.cfg(s, "binance_api_key", "BINANCE_API_KEY")),
    }


def _contacts(s):
    """Support contacts the admin filled in -> [{kind,label,value,url}]; empty ones are never shown."""
    out = []
    tg = (s.get("support_telegram") or "").strip()
    if tg:
        out.append({"kind": "telegram", "label": "Telegram", "value": "@" + tg, "url": "https://t.me/" + tg})
    wa = (s.get("support_whatsapp") or "").strip()
    if wa:
        out.append({"kind": "whatsapp", "label": "WhatsApp", "value": "+" + wa, "url": "https://wa.me/" + wa})
    ig = (s.get("support_instagram") or "").strip()
    if ig:
        out.append({"kind": "instagram", "label": "Instagram", "value": "@" + ig, "url": "https://instagram.com/" + ig})
    em = (s.get("support_email") or "").strip()
    if em:
        out.append({"kind": "email", "label": "Email", "value": em, "url": "mailto:" + em})
    return out


def _clean_contact(k, v):
    """Accepts a plain handle, @handle or a full link and stores just the handle / number."""
    if not v:
        return ""
    if k == "support_email":
        if not re.match(r"^[^\s@,;<>]+@[^\s@,;<>]+\.[^\s@,;<>]+$", v):
            raise ApiError(400, "Enter a valid support email")
        return v
    if k == "support_whatsapp":
        m = re.search(r"wa\.me/\+?(\d+)", v)
        d = m.group(1) if m else re.sub(r"[\s+()-]", "", v)
        if not re.match(r"^\d{7,15}$", d):
            raise ApiError(400, "WhatsApp number: digits with country code, e.g. 919876543210")
        return d
    host = "t.me" if k == "support_telegram" else "instagram.com"
    m = re.match(r"^(?:https?://)?(?:www\.)?%s/@?([A-Za-z0-9_.]+)/?(?:\?.*)?$" % re.escape(host), v)
    h = m.group(1) if m else v.lstrip("@")
    if not re.match(r"^[A-Za-z0-9_.]{3,64}$", h):
        raise ApiError(400, "Enter just the username, e.g. mystore (no spaces)")
    return h


def _user_json(u):
    return {"id": u["id"], "email": u["email"], "name": u["name"], "is_admin": bool(u["is_admin"]), "is_support": bool(u["is_support"]),
            "balance": u["balance"] / 100, "ref_code": u["ref_code"], "created_at": u["created_at"],
            "picture": (u["picture"] if "picture" in u.keys() else "") or ""}


@route("POST", "/api/auth/register", "pub")
def api_register(r):
    if limited(("reg", r.ip), 8, 3600):
        raise ApiError(429, "Too many attempts. Please try again later")
    email, pw = r.need("email", "password")
    store.create_user(r.conn, email, pw, r.body.get("name", ""), r.body.get("ref", ""))
    token, u = store.login(r.conn, email, pw)
    r.set_cookie = token
    return {"user": _user_json(u)}


def verify_google_token(credential, client_id):
    """Ask Google to validate the ID token, then check it was issued for OUR client id."""
    import urllib.request, urllib.parse, urllib.error
    if not client_id:
        raise ApiError(400, "Google sign-in is not set up")
    if not credential or len(credential) > 4096 or credential.count(".") != 2:
        raise ApiError(400, "Invalid Google token")
    try:
        with urllib.request.urlopen("https://oauth2.googleapis.com/tokeninfo?" + urllib.parse.urlencode({"id_token": credential}), timeout=8) as resp:
            j = json.loads(resp.read(20000).decode())
    except urllib.error.HTTPError:
        raise ApiError(401, "Google rejected this sign-in. Please try again")
    except Exception:
        raise ApiError(502, "Could not reach Google. Please try again")
    if j.get("aud") != client_id or j.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
        raise ApiError(401, "This Google sign-in was not issued for this store")
    if str(j.get("email_verified")).lower() != "true":
        raise ApiError(401, "Your Google email address is not verified")
    if int(j.get("exp", 0)) < time.time():
        raise ApiError(401, "Google sign-in expired. Please try again")
    return j


def firebase_register(credential, api_key):
    """Create/refresh this Google user inside the shared Firebase project (Authentication → Users) and return (uid, email)."""
    import urllib.request, urllib.parse, urllib.error
    body = json.dumps({"postBody": "id_token=%s&providerId=google.com" % urllib.parse.quote(credential, safe=""),
                       "requestUri": "http://localhost", "returnIdpCredential": True, "returnSecureToken": True}).encode()
    req = urllib.request.Request("https://identitytoolkit.googleapis.com/v1/accounts:signInWithIdp?" + urllib.parse.urlencode({"key": api_key}),
                                 data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            j = json.loads(resp.read(50000).decode())
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read(5000).decode()).get("error", {}).get("message", "")
        except Exception:
            msg = ""
        print("firebase signInWithIdp failed: HTTP %s %s" % (e.code, msg), file=sys.stderr, flush=True)
        raise ApiError(502, "Firebase rejected the sign-in (%s). Check the Firebase API key and that Google sign-in is enabled" % (msg[:60] or e.code))
    except Exception:
        raise ApiError(502, "Could not reach Firebase. Please try again")
    if not j.get("localId"):
        raise ApiError(502, "Firebase returned no user")
    return str(j["localId"])


@route("POST", "/api/auth/google", "pub")
def api_google(r):
    if limited(("google", r.ip), 20, 300):
        raise ApiError(429, "Too many attempts. Please try again in 5 minutes")
    st = get_settings(r.conn)
    cid = st.get("google_client_id", "").strip()
    cred = str(r.body.get("credential", ""))
    j = verify_google_token(cred, cid)
    sub = str(j.get("sub", ""))[:64]
    fb = st.get("firebase_api_key", "").strip()
    if fb:  # same Firebase project as other sites -> the user is saved in Firebase Authentication too
        sub = "fb:" + firebase_register(cred, fb)[:60]
    token, u = store.google_login(r.conn, sub, j.get("email", ""), j.get("name", ""), str(r.body.get("ref", ""))[:20], j.get("picture", ""))
    r.set_cookie = token
    return {"user": _user_json(u)}


@route("POST", "/api/auth/login", "pub")
def api_login(r):
    if limited(("login", r.ip), 10, 300):
        raise ApiError(429, "Too many attempts. Please try again in 5 minutes")
    email, pw = r.need("email", "password")
    token, u = store.login(r.conn, email, pw)
    r.set_cookie = token
    return {"user": _user_json(u)}


@route("POST", "/api/auth/forgot", "pub")
def api_forgot(r):
    if limited(("forgot", r.ip), 5, 3600):
        raise ApiError(429, "Too many attempts. Please try again later")
    (email,) = r.need("email")
    u = r.conn.execute("SELECT id,email,blocked FROM users WHERE email=?", (str(email).strip().lower(),)).fetchone()
    base = get_settings(r.conn).get("site_url", "").rstrip("/")
    if u and not u["blocked"] and base.startswith(("http://", "https://")) and mailer.configured():
        token = store.make_reset_token(r.conn, u["id"])
        mailer.send_async(u["email"], "Password reset",
                          "Open this link to reset your password (valid for 1 hour):\n\n%s/reset.html?token=%s\n\n"
                          "If you did not request this, you can ignore this email." % (base, token))
    # email registered hai ya nahi, ye kabhi nahi batate
    return {"ok": True}


@route("POST", "/api/auth/reset", "pub")
def api_reset(r):
    if limited(("reset", r.ip), 10, 3600):
        raise ApiError(429, "Too many attempts. Please try again later")
    token, pw = r.need("token", "password")
    store.reset_password(r.conn, str(token), str(pw))
    return {"ok": True}


@route("POST", "/api/auth/logout", "pub")
def api_logout(r):
    store.logout(r.conn, r.h.cookie_token())
    r.set_cookie = ""
    return {"ok": True}


@route("GET", "/api/me", "pub")
def api_me(r):
    return {"user": _user_json(r.user) if r.user else None}


def _keep_category(conn, product_id):
    """Editing a product must not move it: reuse its current group (new products get the default one)."""
    row = conn.execute("SELECT category_id FROM products WHERE id=?", (_int(product_id),)).fetchone() if product_id else None
    return row["category_id"] if row else _default_category(conn)


def _default_category(conn):
    """Categories are no longer shown to anyone: products simply sit in one hidden default group (apps and plans are what people use)."""
    row = conn.execute("SELECT id FROM categories ORDER BY position,id LIMIT 1").fetchone()
    if row:
        return row["id"]
    return conn.execute("INSERT INTO categories(name,emoji,position,active,image) VALUES('General','',0,1,'')").lastrowid


# ============================================================ NOTICES (the bell)
NOTICE_DAYS = 30


def _notice_list(conn, user):
    since = store.now() - NOTICE_DAYS * 86400
    rows = conn.execute("SELECT id,title,body,link,created_at FROM notices WHERE created_at>? AND user_id IN (0,?) ORDER BY id DESC LIMIT 20", (since, user["id"])).fetchall()
    seen = user["notice_seen"] if "notice_seen" in user.keys() else 0
    items = [{"id": n["id"], "title": n["title"], "body": n["body"], "link": n["link"], "at": n["created_at"], "new": n["id"] > seen} for n in rows]
    return {"items": items, "unread": sum(1 for i in items if i["new"])}


@route("GET", "/api/notices", "user")
def api_notices(r):
    return _notice_list(r.conn, r.user)


@route("POST", "/api/notices/read", "user")
def api_notices_read(r):
    m = r.conn.execute("SELECT COALESCE(MAX(id),0) m FROM notices").fetchone()["m"]
    r.conn.execute("UPDATE users SET notice_seen=? WHERE id=?", (m, r.user["id"]))
    return {"ok": True}


@route("GET", "/api/admin/notices", "admin")
def admin_notices(r):
    return {"items": [{"id": n["id"], "title": n["title"], "body": n["body"], "link": n["link"], "at": n["created_at"]}
                      for n in r.conn.execute("SELECT * FROM notices WHERE user_id=0 ORDER BY id DESC LIMIT 50").fetchall()]}


@route("POST", "/api/admin/notice", "admin")
def admin_notice_add(r):
    title = " ".join(str(r.body.get("title", "")).split())[:80]
    body = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(r.body.get("body", ""))).strip()[:500]
    link = str(r.body.get("link", "")).strip()[:200]
    if not title:
        raise ApiError(400, "Write a short title")
    if link and not re.match(r"^(https://[^\s]+|[a-z0-9-]+\.html(#[\w-]+)?)$", link):
        raise ApiError(400, "Link must start with https:// or be a page like plans.html")
    cur = r.conn.execute("INSERT INTO notices(title,body,link,created_at) VALUES(?,?,?,?)", (title, body, link, store.now()))
    store.audit(r.conn, r.user["id"], "broadcast", title)
    return {"ok": True, "id": cur.lastrowid}


@route("POST", "/api/admin/notice/delete", "admin")
def admin_notice_del(r):
    r.conn.execute("DELETE FROM notices WHERE id=?", (_int(r.body.get("id")),))
    return {"ok": True}


# ============================================================ CUSTOMER
@route("POST", "/api/profile")
def api_profile(r):
    name = store.update_profile(r.conn, r.user["id"], r.body.get("name", ""))
    return {"name": name}


@route("POST", "/api/auth/change-password")
def api_change_password(r):
    if limited(("chpw", r.user["id"]), 8, 3600):
        raise ApiError(429, "Too many attempts. Please try again later")
    cur, new = r.need("current", "password")
    store.change_password(r.conn, r.user, str(cur), str(new), r.h.cookie_token())
    return {"ok": True}


@route("POST", "/api/coupon/check")
def api_coupon(r):
    return {"percent": store.check_coupon(r.conn, r.user["id"], r.body.get("code", ""))}


@route("POST", "/api/buy")
def api_buy(r):
    if limited(("buy", r.user["id"]), 20, 60):
        raise ApiError(429, "Please wait a moment and try again")
    vid, qty = r.need("variation_id", "qty")
    oid = store.buy(r.conn, r.user["id"], vid, qty, r.body.get("coupon", ""), str(r.body.get("email", ""))[:255],
                    str(r.body.get("phone", ""))[:40], str(r.body.get("password", ""))[:200], str(r.body.get("note", ""))[:2000])
    so = r.conn.execute("SELECT id FROM supplier_orders WHERE order_id=? AND status='queued'", (oid,)).fetchone()
    if so:
        fulfil.kick(so["id"])
    o = r.conn.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
    u = r.conn.execute("SELECT balance FROM users WHERE id=?", (r.user["id"],)).fetchone()
    return {"order": _order_json(o, r.conn), "balance": u["balance"] / 100}


def _order_json(o, conn, admin=False):
    d = rowdict(o)
    d["ref"] = store.public_ref(conn, o["id"])
    if not admin:
        d.pop("id", None)   # customers only ever see the opaque code
    for k in ("unit_price", "discount", "total"):
        d[k] = d[k] / 100
    d.pop("user_id", None)
    return d


@route("GET", "/api/orders")
def api_orders(r):
    rows = r.conn.execute("SELECT * FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 200", (r.user["id"],)).fetchall()
    return {"orders": [_order_json(o, r.conn) for o in rows]}


@route("GET", "/api/wallet")
def api_wallet(r):
    led = r.conn.execute("SELECT delta,reason,ref,balance_after,created_at FROM ledger WHERE user_id=? ORDER BY id DESC LIMIT 100",
                         (r.user["id"],)).fetchall()
    deps = r.conn.execute("SELECT id,method,amount,reference,status,note,created_at FROM deposits WHERE user_id=? ORDER BY id DESC LIMIT 50",
                          (r.user["id"],)).fetchall()
    u = r.conn.execute("SELECT balance FROM users WHERE id=?", (r.user["id"],)).fetchone()
    return {"balance": u["balance"] / 100,
            "ledger": money(led, ["delta", "balance_after"]), "deposits": money(deps, ["amount"])}


@route("POST", "/api/deposits/crypto-intent")
def api_crypto_intent(r):
    if limited(("intent", r.user["id"]), 10, 3600):
        raise ApiError(429, "Too many requests. Please try again later")
    (amount,) = r.need("amount")
    return store.create_crypto_intent(r.conn, r.user["id"], amount)


@route("POST", "/api/deposits")
def api_deposit(r):
    if limited(("dep", r.user["id"]), 15, 3600):
        raise ApiError(429, "Too many requests. Please try again later")
    method, ref = r.need("method", "reference")
    out = store.create_deposit(r.conn, r.user["id"], method, r.body.get("amount", 0), ref, amount_inr=r.body.get("amount_inr"))
    if out["status"] == "pending" and method in ("upi", "binance_id"):
        ref = r.body.get("reference", "").strip()  # email / Binance entry pehle aa chuki ho to turant approve
        if autopay.try_match_deposit(r.conn, method, ref):
            out = dict(out, status="approved")
    return out


@route("POST", "/api/deposits/upi-intent")
def api_upi_intent(r):
    """Step 1 of the automatic UPI top-up: the user gets the exact rupee amount to pay (unique paise); the alert mail then credits the wallet by itself."""
    if limited(("upiint", r.user["id"]), 10, 3600):
        raise ApiError(429, "Too many requests. Please try again later")
    return store.create_upi_intent(r.conn, r.user["id"], r.body.get("amount", 0), r.body.get("amount_inr"))


@route("GET", "/api/referral")
def api_referral(r):
    n = r.conn.execute("SELECT COUNT(*) n FROM users WHERE referred_by=?", (r.user["id"],)).fetchone()["n"]
    ok = r.conn.execute("SELECT COUNT(*) n FROM users WHERE referred_by=? AND ref_rewarded=1", (r.user["id"],)).fetchone()["n"]
    earned = r.conn.execute("SELECT COALESCE(SUM(delta),0) s FROM ledger WHERE user_id=? AND reason='referral'",
                            (r.user["id"],)).fetchone()["s"]
    s = get_settings(r.conn)
    return {"code": r.user["ref_code"], "invited": n, "rewarded": ok, "earned": earned / 100, "reward": s["referral_reward"]}


# ============================================================ ADMIN
@route("GET", "/api/admin/stats", "admin")
def adm_stats(r):
    q = lambda sql, *a: r.conn.execute(sql, a).fetchone()[0]
    return {
        "users": q("SELECT COUNT(*) FROM users"),
        "orders": q("SELECT COUNT(*) FROM orders"),
        "revenue": q("SELECT COALESCE(SUM(total),0) FROM orders WHERE status IN ('processing','completed','pending')") / 100,
        "pending_deposits": q("SELECT COUNT(*) FROM deposits WHERE status='pending'"),
        "processing_orders": q("SELECT COUNT(*) FROM orders WHERE status='processing'"),
        "preorders_waiting": q("SELECT COUNT(*) FROM orders WHERE status='pending' AND preorder=1"),
        "wallet_liability": q("SELECT COALESCE(SUM(balance),0) FROM users") / 100,
    }


@route("GET", "/api/product-desc", "pub")
def api_product_desc(r):
    """Full description of one product (the catalog list only carries the first 180 characters, so it stays small over a slow link)."""
    row = r.conn.execute("SELECT description FROM products WHERE id=? AND active=1", (_int(r.params.get("id")),)).fetchone()
    return {"description": row["description"] if row else ""}


@route("GET", "/api/admin/product-desc", "staff")
def adm_product_desc(r):
    row = r.conn.execute("SELECT description FROM products WHERE id=?", (_int(r.params.get("id")),)).fetchone()
    return {"description": row["description"] if row else ""}


@route("GET", "/api/admin/catalog", "staff")
def adm_catalog(r):
    _default_category(r.conn)
    inv = store.stock_map(r.conn)
    prods = store._group(r.conn.execute("SELECT id,category_id,name,image,glyph,color,mode,quick_drop,position,active,app_id,pinned,owner_id,substr(description,1,180) AS description FROM products ORDER BY position,id").fetchall(), "category_id")
    vars_ = store._group(r.conn.execute("SELECT * FROM variations ORDER BY position,id").fetchall(), "product_id")
    out = []
    for c in r.conn.execute("SELECT * FROM categories ORDER BY position,id").fetchall():
        cd = rowdict(c)
        cd["products"] = []
        for p in prods.get(c["id"], []):
            if not r.user["is_admin"] and p["owner_id"] not in (0, None, r.user["id"]):
                continue  # support staff never see other resellers' products
            pd = rowdict(p)
            pd["variations"] = []
            for v in vars_.get(p["id"], []):
                vd = rowdict(v)
                vd["price"] = vd["price"] / 100
                vd["available"] = inv.get(v["id"], 0) if p["mode"] == "auto" else v["stock"]
                vd["fields"] = store.collect_fields(v)
                pd["variations"].append(vd)
            cd["products"].append(pd)
        out.append(cd)
    apps = [rowdict(a) for a in r.conn.execute("SELECT * FROM apps ORDER BY position,name,id").fetchall()]
    counts = {}
    for p in r.conn.execute("SELECT app_id FROM products WHERE app_id<>0").fetchall():
        counts[p["app_id"]] = counts.get(p["app_id"], 0) + 1
    for a in apps:
        a["products"] = counts.get(a["id"], 0)
    return {"categories": out, "apps": apps}


# ---------------------------------------------------------------- resellers: support staff who sell their own products
_MONEY = ("gross", "confirmed", "pending", "refunded", "paid", "requested", "balance")


def _usd(d):
    return {k: (v / 100 if k in _MONEY else v) for k, v in d.items()}


def _own_variation(r, vid):
    row = r.conn.execute("SELECT p.owner_id FROM variations v JOIN products p ON p.id=v.product_id WHERE v.id=?", (vid,)).fetchone()
    if not row or row["owner_id"] not in (0, None, r.user["id"]):  # own products or the store's own (no reseller)
        raise ApiError(403, "You can only manage your own products")


def _profile(conn, uid):
    u = conn.execute("SELECT id,email,name,reseller_cut FROM users WHERE id=?", (uid,)).fetchone()
    if not u:
        raise ApiError(404, "User not found")
    sold = {x["pid"]: x for x in conn.execute(
        "SELECT v.product_id pid, COALESCE(SUM(o.qty),0) q, COALESCE(SUM(o.owner_earn),0) earn FROM orders o JOIN variations v ON v.id=o.variation_id "
        "WHERE o.owner_id=? AND o.status='completed' GROUP BY v.product_id", (uid,)).fetchall()}
    prods = []
    for p in conn.execute("SELECT p.id,p.name,p.active,c.name AS category FROM products p JOIN categories c ON c.id=p.category_id WHERE p.owner_id=? ORDER BY p.id DESC", (uid,)).fetchall():
        sd = sold.get(p["id"])
        prods.append({"id": p["id"], "name": p["name"], "active": bool(p["active"]), "category": p["category"],
                      "sold": sd["q"] if sd else 0, "earned": (sd["earn"] if sd else 0) / 100})
    sales = [{"id": o["id"], "ref": store.public_ref(conn, o["id"]), "product": o["product_name"], "plan": o["plan_name"], "qty": o["qty"], "total": o["total"] / 100, "earn": o["owner_earn"] / 100,
              "status": o["status"], "at": o["created_at"]} for o in conn.execute(
        "SELECT id,product_name,plan_name,qty,total,owner_earn,status,created_at FROM orders WHERE owner_id=? ORDER BY id DESC LIMIT 40", (uid,)).fetchall()]
    pays = [{"id": x["id"], "amount": x["amount"] / 100, "note": x["note"], "status": x["status"], "admin_note": x["admin_note"], "at": x["created_at"], "paid_at": x["paid_at"]}
            for x in conn.execute("SELECT id,amount,note,status,admin_note,created_at,paid_at FROM payouts WHERE owner_id=? ORDER BY id DESC LIMIT 50", (uid,)).fetchall()]
    tgrow = conn.execute("SELECT tg_chat_id FROM users WHERE id=?", (uid,)).fetchone()
    tgb = conn.execute("SELECT v FROM tg_state WHERE k='bot'").fetchone()
    return {"user": {"id": u["id"], "email": u["email"], "name": u["name"], "cut": u["reseller_cut"], "share": 100 - u["reseller_cut"],
                     "tg": (tgrow["tg_chat_id"] if tgrow else ""), "tg_bot": (tgb["v"] if tgb else "")},
            "totals": _usd(store.reseller_total(conn, uid)), "products": prods, "sales": sales, "payouts": pays}


@route("GET", "/api/staff/profile", "staff")
def staff_profile(r):
    return _profile(r.conn, r.user["id"])


@route("GET", "/api/staff/meta", "staff")
def staff_meta(r):
    return {"categories": [{"id": c["id"], "name": c["name"]} for c in r.conn.execute("SELECT id,name FROM categories WHERE active=1 ORDER BY position,id").fetchall()],
            "apps": [{"id": a["id"], "name": a["name"]} for a in r.conn.execute("SELECT id,name FROM apps WHERE active=1 ORDER BY name").fetchall()]}


@route("POST", "/api/staff/product", "staff")
def staff_product(r):
    if not r.user["is_support"]:
        raise ApiError(403, "Support access required")
    name, = r.need("name")
    b = r.body
    cat = _int(b.get("category_id")) or _keep_category(r.conn, b.get("id"))
    app_id = _int(b.get("app_id"))
    if app_id and not r.conn.execute("SELECT 1 FROM apps WHERE id=?", (app_id,)).fetchone():
        raise ApiError(404, "App not found")
    if not r.conn.execute("SELECT 1 FROM categories WHERE id=?", (_int(cat),)).fetchone():
        raise ApiError(404, "Category not found")
    vals = (_int(cat), str(name).strip()[:100], str(b.get("description", ""))[:4000], _image(b.get("image")), _b(b.get("active", 1)), app_id)
    if b.get("id"):
        cur = r.conn.execute("UPDATE products SET category_id=?,name=?,description=?,image=?,active=?,app_id=? WHERE id=? AND owner_id=?", vals + (_int(b["id"]), r.user["id"]))
        if cur.rowcount == 0:
            raise ApiError(403, "You can only edit your own products")
    else:  # reseller products are always inventory based (the reseller adds the accounts/keys, delivery is automatic)
        r.conn.execute("INSERT INTO products(category_id,name,description,image,active,app_id,mode,owner_id) VALUES(?,?,?,?,?,?,'auto',?)", vals + (r.user["id"],))
    store.audit(r.conn, r.user["id"], "reseller_product", str(name).strip()[:60])
    return {"ok": True}


@route("POST", "/api/staff/variation", "staff")
def staff_variation(r):
    if not r.user["is_support"]:
        raise ApiError(403, "Support access required")
    pid, name, price = r.need("product_id", "name", "price")
    b = r.body
    if not r.conn.execute("SELECT 1 FROM products WHERE id=? AND owner_id=?", (_int(pid), r.user["id"])).fetchone():
        raise ApiError(403, "You can only manage your own products")
    mn, mx = max(1, _int(b.get("min_qty"), 1)), max(1, _int(b.get("max_qty"), 1))
    if mx < mn:
        raise ApiError(400, "Max quantity cannot be less than min quantity")
    cents = to_cents(price)
    if cents <= 0:
        raise ApiError(400, "Enter a price above zero")
    collect = _collect(b.get("collect"))
    if b.get("id"):
        cur = r.conn.execute("UPDATE variations SET name=?,price=?,min_qty=?,max_qty=?,active=?,collect_fields=?,collect='' WHERE id=? AND product_id=?",
                             (str(name).strip()[:60], cents, mn, mx, _b(b.get("active", 1)), collect, _int(b["id"]), _int(pid)))
        if cur.rowcount == 0:
            raise ApiError(404, "Plan not found")
    else:
        r.conn.execute("INSERT INTO variations(product_id,name,price,min_qty,max_qty,stock,position,active,collect_fields) VALUES(?,?,?,?,?,0,0,?,?)",
                       (_int(pid), str(name).strip()[:60], cents, mn, mx, _b(b.get("active", 1)), collect))
    return {"ok": True}


@route("POST", "/api/staff/quickadd", "staff")
def quick_add(r):
    """One shot for admin and resellers: a product in any app, with its own description, several plans (price + qty) and inventory per plan."""
    b = r.body
    is_admin = bool(r.user["is_admin"])
    if not is_admin and not r.user["is_support"]:
        raise ApiError(403, "Support access required")
    if limited(("quickadd", r.user["id"]), 40, 60):
        raise ApiError(429, "Too many requests, try again in a minute")
    (name,) = r.need("name")
    name = str(name).strip()[:100]
    plans = b.get("plans")
    if not isinstance(plans, list) or not plans or len(plans) > 20:
        raise ApiError(400, "Add at least one plan (up to 20)")
    app_id = _int(b.get("app_id"))
    app = r.conn.execute("SELECT id,name FROM apps WHERE id=?", (app_id,)).fetchone() if app_id else None
    if app_id and not app:
        raise ApiError(404, "App not found")
    cat = _int(b.get("category_id"))
    if not cat:  # not asked: reuse the category the app's other products sit in, else the first one
        row = r.conn.execute("SELECT category_id FROM products WHERE app_id=? AND category_id IN (SELECT id FROM categories) LIMIT 1", (app_id,)).fetchone() if app_id else None
        cat = row["category_id"] if row else _default_category(r.conn)
    elif not r.conn.execute("SELECT 1 FROM categories WHERE id=?", (cat,)).fetchone():
        raise ApiError(404, "Category not found")
    clean = []
    for pl in plans:
        pn, price = str(pl.get("name", "")).strip()[:60], to_cents(pl.get("price"))
        if not pn or price <= 0:
            raise ApiError(400, "Every plan needs a name and a price above zero")
        mn, mx = max(1, _int(pl.get("min_qty"), 1)), max(1, _int(pl.get("max_qty"), 1))
        if mx < mn:
            raise ApiError(400, "Max quantity cannot be less than min quantity (%s)" % pn)
        clean.append((pn, price, mn, mx, [l for l in str(pl.get("items", "")).splitlines() if l.strip()], _collect(pl.get("collect"))))
    owner = 0 if is_admin else r.user["id"]
    with tx(r.conn):
        cur = r.conn.execute("INSERT INTO products(category_id,name,description,image,glyph,color,mode,active,app_id,owner_id) VALUES(?,?,?,?,?,?,'auto',?,?,?)",
                             (cat, name, str(b.get("description", ""))[:4000], _image(b.get("image")), "star", "#0ea5e9", _b(b.get("active", 1)), app_id, owner))
        pid = cur.lastrowid
        vids = []
        for i, (pn, price, mn, mx, _items, collect) in enumerate(clean):
            vids.append(r.conn.execute("INSERT INTO variations(product_id,name,price,min_qty,max_qty,stock,position,active,collect_fields) VALUES(?,?,?,?,?,0,?,1,?)", (pid, pn, price, mn, mx, i, collect)).lastrowid)
    added = 0
    for vid, c in zip(vids, clean):
        if c[4]:
            added += store.add_inventory(r.conn, vid, c[4])["added"]
    store.audit(r.conn, r.user["id"], "quick_add", "%s (%d plans, %d items)" % (name[:50], len(clean), added))
    return {"ok": True, "product_id": pid, "plans": len(clean), "items_added": added, "app": app["name"] if app else ""}


@route("POST", "/api/staff/telegram", "staff")
def staff_telegram(r):
    """A support/reseller saves their own Telegram ID; it is only kept if the bot can really message it."""
    if limited("tgid:%d" % r.user["id"], 8, 600):
        raise ApiError(429, "Too many attempts. Please wait a few minutes")
    cid = str(r.body.get("chat_id", "")).strip()
    if cid:
        if not tgbot.ID_RE.match(cid):
            raise ApiError(400, "Telegram ID is a number. Open the bot, send /start and it tells you the number")
        st = get_settings(r.conn)
        token = (st.get("tg_bot_token") or "").strip()
        if not token:
            raise ApiError(400, "The store owner has not switched the Telegram bot on yet")
        try:
            tgbot.send(token, cid, "✅ Alerts are on for your Vault Store panel: you will get a message here for every new order on your products.")
        except Exception:
            raise ApiError(400, "Telegram could not message this ID. Open the bot, press Start, check the number, then save again")
    r.conn.execute("UPDATE users SET tg_chat_id=? WHERE id=?", (cid, r.user["id"]))
    store.audit(r.conn, r.user["id"], "telegram_id", "set" if cid else "removed")
    return {"ok": True}


@route("POST", "/api/staff/payout", "staff")
def staff_payout(r):
    if not r.user["is_support"]:
        raise ApiError(403, "Support access required")
    if limited(("payout", r.user["id"]), 6, 3600):
        raise ApiError(429, "Too many requests, try again later")
    amount, note = r.need("amount", "note")
    cents = to_cents(amount)
    note = str(note).strip()[:200]
    if cents <= 0 or not note:
        raise ApiError(400, "Enter the amount and where we should pay you (UPI id, bank or wallet)")
    with tx(r.conn):
        bal = store.reseller_total(r.conn, r.user["id"])["balance"]
        if cents > bal:
            raise ApiError(400, "You can withdraw at most $%.2f right now (confirmed sales minus earlier payouts)" % (bal / 100))
        r.conn.execute("INSERT INTO payouts(owner_id,amount,note,status,created_at) VALUES(?,?,?,'requested',?)", (r.user["id"], cents, note, store.now()))
    store.audit(r.conn, r.user["id"], "payout_request", "$%.2f" % (cents / 100))
    return {"ok": True}


@route("GET", "/api/admin/resellers", "admin")
def adm_resellers(r):
    tot = store.reseller_totals(r.conn)
    out = []
    for u in r.conn.execute("SELECT id,email,name,reseller_cut FROM users WHERE is_support=1 ORDER BY id").fetchall():
        d = _usd(tot.get(u["id"]) or store.reseller_total(r.conn, u["id"]))
        d.update({"id": u["id"], "email": u["email"], "name": u["name"], "cut": u["reseller_cut"]})
        out.append(d)
    pend = [{"id": x["id"], "email": x["email"], "amount": x["amount"] / 100, "note": x["note"], "at": x["created_at"]} for x in r.conn.execute(
        "SELECT p.id,u.email,p.amount,p.note,p.created_at FROM payouts p JOIN users u ON u.id=p.owner_id WHERE p.status='requested' ORDER BY p.id").fetchall()]
    return {"resellers": out, "requests": pend}


@route("GET", "/api/admin/reseller", "admin")
def adm_reseller(r):
    return _profile(r.conn, _int(r.params.get("id")))


@route("POST", "/api/admin/reseller/cut", "admin")
def adm_reseller_cut(r):
    uid, cut = r.need("id", "cut")
    c = _int(cut, -1)
    if not 0 <= c <= 100:
        raise ApiError(400, "Enter a percentage from 0 to 100")
    r.conn.execute("UPDATE users SET reseller_cut=? WHERE id=?", (c, _int(uid)))
    store.audit(r.conn, r.user["id"], "reseller_cut", "user #%s keeps %d%%" % (_int(uid), c))
    return {"ok": True}


@route("POST", "/api/admin/payout/pay", "admin")
def adm_payout_pay(r):
    (pid,) = r.need("id")
    with tx(r.conn):
        cur = r.conn.execute("UPDATE payouts SET status='paid', paid_at=?, admin_note=? WHERE id=? AND status='requested'", (store.now(), str(r.body.get("note", ""))[:200], _int(pid)))
        if cur.rowcount == 0:
            raise ApiError(409, "This request was already handled")
    store.audit(r.conn, r.user["id"], "payout_paid", "payout #%s" % _int(pid))
    return {"ok": True}


@route("POST", "/api/admin/payout/reject", "admin")
def adm_payout_reject(r):
    (pid,) = r.need("id")
    with tx(r.conn):
        cur = r.conn.execute("UPDATE payouts SET status='rejected', admin_note=? WHERE id=? AND status='requested'", (str(r.body.get("note", ""))[:200], _int(pid)))
        if cur.rowcount == 0:
            raise ApiError(409, "This request was already handled")
    store.audit(r.conn, r.user["id"], "payout_rejected", "payout #%s" % _int(pid))
    return {"ok": True}



def _b(v):
    return 1 if v in (True, 1, "1", "true", "on") else 0


def _int(v, d=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return d


def _color(v):
    v = str(v or "#7c3aed")
    return v if re.match(r"^#[0-9a-fA-F]{6}$", v) else "#7c3aed"


def _image(v):
    v = str(v or "").strip()
    if v and not re.match(r"^(/uploads/[A-Za-z0-9._-]+|https://[^\s\"'<>]+)$", v):
        raise ApiError(400, "Image must be an uploaded file or an https link")
    return v


@route("POST", "/api/admin/category", "admin")
def adm_category(r):
    (name,) = r.need("name")
    b = r.body
    if not str(name).strip():
        raise ApiError(400, "Name is required")
    if b.get("id"):
        r.conn.execute("UPDATE categories SET name=?,emoji=?,position=?,active=?,image=? WHERE id=?",
                       (str(name).strip(), str(b.get("emoji", ""))[:8], _int(b.get("position")), _b(b.get("active", 1)), _image(b.get("image")), _int(b["id"])))
    else:
        r.conn.execute("INSERT INTO categories(name,emoji,position,active,image) VALUES(?,?,?,?,?)",
                       (str(name).strip(), str(b.get("emoji", ""))[:8], _int(b.get("position")), _b(b.get("active", 1)), _image(b.get("image"))))
    return {"ok": True}


@route("POST", "/api/admin/app", "staff")
def adm_app(r):
    """Create or edit an app (brand). One logo here is shown on all of its products."""
    b = r.body
    if not r.user["is_admin"]:  # support staff: only the picture of an existing app
        if not b.get("id"):
            raise ApiError(403, "Support can only change the picture of an existing app")
        r.conn.execute("UPDATE apps SET image=? WHERE id=?", (_image(b.get("image")), _int(b["id"])))
        store.audit(r.conn, r.user["id"], "app_image", "app #%s (support)" % _int(b["id"]))
        return {"ok": True}
    (name,) = r.need("name")
    if not str(name).strip():
        raise ApiError(400, "Name is required")
    vals = (str(name).strip()[:60], str(b.get("emoji", ""))[:8], _int(b.get("position")), _b(b.get("active", 1)), _image(b.get("image")), _b(b.get("pinned")))
    if b.get("id"):
        r.conn.execute("UPDATE apps SET name=?,emoji=?,position=?,active=?,image=?,pinned=? WHERE id=?", vals + (_int(b["id"]),))
    else:
        r.conn.execute("INSERT INTO apps(name,emoji,position,active,image,pinned) VALUES(?,?,?,?,?,?)", vals)
    return {"ok": True}


@route("POST", "/api/admin/app/delete", "admin")
def adm_app_delete(r):
    (aid,) = r.need("id")
    r.conn.execute("UPDATE products SET app_id=0 WHERE app_id=?", (_int(aid),))
    r.conn.execute("DELETE FROM apps WHERE id=?", (_int(aid),))
    store.audit(r.conn, r.user["id"], "app_delete", str(_int(aid)))
    return {"ok": True}


@route("POST", "/api/admin/apps/seed", "admin")
def adm_apps_seed(r):
    added, updated = store.seed_apps(r.conn, db.UPLOAD_DIR)
    assigned = store.auto_assign_apps(r.conn)
    store.audit(r.conn, r.user["id"], "apps_seed", "%d added, %d products assigned" % (added, assigned))
    return {"ok": True, "added": added, "updated": updated, "assigned": assigned}


@route("POST", "/api/admin/apps/auto-assign", "admin")
def adm_apps_assign(r):
    n = store.auto_assign_apps(r.conn)
    store.audit(r.conn, r.user["id"], "apps_auto_assign", "%d products" % n)
    left = [x["name"] for x in r.conn.execute("SELECT name FROM products WHERE app_id=0 ORDER BY id").fetchall()]
    total_in_apps = r.conn.execute("SELECT COUNT(*) FROM products WHERE app_id<>0").fetchone()[0]
    return {"ok": True, "assigned": n, "in_apps": total_in_apps, "without_app": len(left), "examples": left[:40]}


@route("POST", "/api/admin/apps/clean", "admin")
def adm_apps_clean(r):
    """Delete every app that has no product (they are never shown to customers anyway); the ready-made list can be added again any time."""
    rows = r.conn.execute("SELECT id FROM apps WHERE id NOT IN (SELECT app_id FROM products WHERE app_id<>0)").fetchall()
    for a in rows:
        r.conn.execute("DELETE FROM apps WHERE id=?", (a["id"],))
    store.audit(r.conn, r.user["id"], "apps_clean", "%d apps" % len(rows))
    return {"ok": True, "removed": len(rows)}


@route("POST", "/api/admin/product", "admin")
def adm_product(r):
    name, = r.need("name")
    b = r.body
    cat = _int(b.get("category_id")) or _keep_category(r.conn, b.get("id"))
    mode = b.get("mode", "auto")
    if mode not in ("auto", "manual"):
        raise ApiError(400, "Invalid mode")
    app_id = _int(b.get("app_id"))
    if app_id and not r.conn.execute("SELECT 1 FROM apps WHERE id=?", (app_id,)).fetchone():
        raise ApiError(404, "App not found")
    vals = (_int(cat), str(name).strip()[:100], str(b.get("description", ""))[:4000], _image(b.get("image")),
            str(b.get("glyph", "star"))[:20], _color(b.get("color")), mode, _b(b.get("quick_drop")),
            _int(b.get("position")), _b(b.get("active", 1)), app_id, _b(b.get("pinned")))
    if not r.conn.execute("SELECT 1 FROM categories WHERE id=?", (_int(cat),)).fetchone():
        raise ApiError(404, "Category not found")
    if b.get("id"):
        r.conn.execute("UPDATE products SET category_id=?,name=?,description=?,image=?,glyph=?,color=?,mode=?,quick_drop=?,position=?,active=?,app_id=?,pinned=? WHERE id=?",
                       vals + (_int(b["id"]),))
    else:
        r.conn.execute("INSERT INTO products(category_id,name,description,image,glyph,color,mode,quick_drop,position,active,app_id,pinned) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", vals)
    return {"ok": True}


def _collect(v):
    """Accepts a list or comma string of email/password/phone/note (or an old single option); returns the canonical comma string."""
    if isinstance(v, (list, tuple)):
        toks = [str(x) for x in v]
    else:
        v = str(v or "")
        toks = list(store._LEGACY_COLLECT.get(v, [])) if v in store._LEGACY_COLLECT else [x for x in v.split(",") if x]
    if any(t not in store.COLLECT_TOKENS for t in toks):
        raise ApiError(400, "Invalid 'collect from buyer' option")
    return ",".join(t for t in store.COLLECT_TOKENS if t in toks)


@route("POST", "/api/admin/variation", "admin")
def adm_variation(r):
    pid, name, price = r.need("product_id", "name", "price")
    b = r.body
    mn, mx = max(1, _int(b.get("min_qty"), 1)), max(1, _int(b.get("max_qty"), 1))
    if mx < mn:
        raise ApiError(400, "Max quantity cannot be less than min quantity")
    if not r.conn.execute("SELECT 1 FROM products WHERE id=?", (_int(pid),)).fetchone():
        raise ApiError(404, "Product not found")
    cents = to_cents(price)
    collect = _collect(b.get("collect"))
    if b.get("id"):
        r.conn.execute("UPDATE variations SET name=?,price=?,min_qty=?,max_qty=?,stock=?,position=?,active=?,collect_fields=?,collect='' WHERE id=?",
                       (str(name).strip()[:60], cents, mn, mx, max(0, _int(b.get("stock"))), _int(b.get("position")),
                        _b(b.get("active", 1)), collect, _int(b["id"])))
    else:
        r.conn.execute("INSERT INTO variations(product_id,name,price,min_qty,max_qty,stock,position,active,collect_fields) VALUES(?,?,?,?,?,?,?,?,?)",
                       (_int(pid), str(name).strip()[:60], cents, mn, mx, max(0, _int(b.get("stock"))), _int(b.get("position")),
                        _b(b.get("active", 1)), collect))
    return {"ok": True}


@route("POST", "/api/admin/inventory", "staff")
def adm_inv_add(r):
    vid, text = r.need("variation_id", "text")
    if not r.user["is_admin"]:
        _own_variation(r, _int(vid))
        store.audit(r.conn, r.user["id"], "inventory_add", "variation #%s (support)" % _int(vid))
    return store.add_inventory(r.conn, _int(vid), str(text).splitlines())


@route("GET", "/api/admin/inventory", "staff")
def adm_inv_list(r):
    vid = _int(r.params.get("variation_id"))
    if not r.user["is_admin"]:
        _own_variation(r, vid)
    rows = r.conn.execute("SELECT id,content,status,order_id FROM inventory WHERE variation_id=? ORDER BY id DESC LIMIT 500", (vid,)).fetchall()
    items = [rowdict(x) for x in rows]
    if not r.user["is_admin"]:  # a reseller sees the real content only for their own products, never the store's accounts
        own = r.conn.execute("SELECT 1 FROM variations v JOIN products p ON p.id=v.product_id WHERE v.id=? AND p.owner_id=?", (vid, r.user["id"])).fetchone()
        if not own:
            for it in items:
                it["content"] = "•••••• (hidden)"
    return {"items": items}


@route("POST", "/api/admin/inventory/delete", "admin")
def adm_inv_del(r):
    (iid,) = r.need("id")
    cur = r.conn.execute("DELETE FROM inventory WHERE id=? AND status='available'", (_int(iid),))
    if cur.rowcount == 0:
        raise ApiError(409, "Only available items can be deleted")
    return {"ok": True}


@route("GET", "/api/admin/orders", "admin")
def adm_orders(r):
    st = r.params.get("status", "")
    sql = ("SELECT o.*, u.email FROM orders o JOIN users u ON u.id=o.user_id "
           + ("WHERE o.status=? " if st else "") + "ORDER BY o.id DESC LIMIT 300")
    rows = r.conn.execute(sql, (st,) if st else ()).fetchall()
    q = str(r.params.get("q", "")).strip().upper().lstrip("#")
    if q:
        rows = [o for o in rows if q == str(o["id"]) or q in store.public_ref(r.conn, o["id"]) or q.lower() in o["email"].lower()]
    out = []
    for o in rows:
        d = _order_json(o, r.conn, True)
        d["email"] = o["email"]
        so = r.conn.execute("SELECT so.status, so.error, so.cost, so.external_id, s.name sname FROM supplier_orders so "
                            "JOIN suppliers s ON s.id=so.supplier_id WHERE so.order_id=?", (o["id"],)).fetchone()
        if so:
            d["supplier"] = {"name": so["sname"], "status": so["status"], "error": so["error"], "cost": so["cost"] / 100, "ref": so["external_id"]}
        out.append(d)
    return {"orders": out}


@route("POST", "/api/admin/order/deliver", "admin")
def adm_deliver(r):
    oid, text = r.need("id", "text")
    store.deliver_manual(r.conn, _int(oid), text)
    store.audit(r.conn, r.user["id"], "order_deliver", "order #%s" % _int(oid))
    return {"ok": True}


@route("POST", "/api/admin/order/refund", "admin")
def adm_refund(r):
    (oid,) = r.need("id")
    store.refund_order(r.conn, _int(oid))
    store.audit(r.conn, r.user["id"], "order_refund", "order #%s" % _int(oid))
    return {"ok": True}


@route("GET", "/api/admin/deposits", "admin")
def adm_deposits(r):
    st = r.params.get("status", "")
    rows = r.conn.execute("SELECT d.*, u.email FROM deposits d JOIN users u ON u.id=d.user_id "
                          + ("WHERE d.status=? " if st else "") + "ORDER BY d.id DESC LIMIT 300",
                          (st,) if st else ()).fetchall()
    rate = float(get_settings(r.conn).get("usd_inr_rate", "100") or 100)
    out = money(rows, ["amount"])
    for d in out:
        d["inr_expected"] = round(d["amount"] * rate, 2)
    return {"deposits": out}


@route("POST", "/api/admin/deposit/decide", "admin")
def adm_decide(r):
    did, action = r.need("id", "action")
    store.decide_deposit(r.conn, _int(did), action, r.body.get("note", ""))
    store.audit(r.conn, r.user["id"], "deposit_" + str(action)[:10], "deposit #%s" % _int(did))
    return {"ok": True}


@route("GET", "/api/admin/users", "admin")
def adm_users(r):
    rows = r.conn.execute("SELECT id,email,name,is_admin,is_support,blocked,balance,created_at FROM users ORDER BY id DESC LIMIT 500").fetchall()
    return {"users": money(rows, ["balance"])}


@route("POST", "/api/admin/user/adjust", "admin")
def adm_adjust(r):
    uid, amount = r.need("id", "amount")
    try:
        from decimal import Decimal
        sign = -1 if Decimal(str(amount)) < 0 else 1
    except Exception:
        raise ApiError(400, "Invalid amount")
    cents = to_cents(str(amount).lstrip("-")) * sign
    if cents == 0:
        raise ApiError(400, "Amount cannot be zero")
    reason = "admin:" + str(r.body.get("reason", "adjust"))[:60]
    with tx(r.conn):
        if not r.conn.execute("SELECT 1 FROM users WHERE id=?", (_int(uid),)).fetchone():
            raise ApiError(404, "User not found")
        store.credit(r.conn, _int(uid), cents, reason)
        store.audit(r.conn, r.user["id"], "balance_adjust", "user #%s %+.2f USD (%s)" % (_int(uid), cents / 100, reason))
    return {"ok": True}


@route("POST", "/api/admin/user/reset-link", "admin")
def adm_reset_link(r):
    (uid,) = r.need("id")
    u = r.conn.execute("SELECT id,email FROM users WHERE id=?", (_int(uid),)).fetchone()
    if not u:
        raise ApiError(404, "User not found")
    token = store.make_reset_token(r.conn, u["id"])
    store.audit(r.conn, r.user["id"], "reset_link", u["email"])
    return {"path": "/reset.html?token=" + token, "email": u["email"], "valid_minutes": store.RESET_TTL // 60}


@route("GET", "/api/admin/audit", "admin")
def adm_audit(r):
    rows = r.conn.execute("SELECT a.id,a.action,a.detail,a.created_at,u.email AS admin FROM audit a LEFT JOIN users u ON u.id=a.admin_id ORDER BY a.id DESC LIMIT 200").fetchall()
    return {"audit": [dict(x) for x in rows]}


@route("POST", "/api/admin/user/support", "admin")
def adm_support(r):
    """Make a user a support staff member (can set app pictures and add inventory, nothing else) or take it away."""
    uid, on = r.need("id", "on")
    u = r.conn.execute("SELECT id,is_admin FROM users WHERE id=?", (_int(uid),)).fetchone()
    if not u:
        raise ApiError(404, "User not found")
    if u["is_admin"]:
        raise ApiError(400, "This user is already an administrator")
    r.conn.execute("UPDATE users SET is_support=? WHERE id=?", (_b(on), u["id"]))
    store.audit(r.conn, r.user["id"], "support_on" if _b(on) else "support_off", "user #%s" % u["id"])
    return {"ok": True}


@route("POST", "/api/admin/user/block", "admin")
def adm_block(r):
    uid, blocked = r.need("id", "blocked")
    if _int(uid) == r.user["id"]:
        raise ApiError(400, "You cannot block yourself")
    r.conn.execute("UPDATE users SET blocked=? WHERE id=?", (_b(blocked), _int(uid)))
    if _b(blocked):
        r.conn.execute("DELETE FROM sessions WHERE user_id=?", (_int(uid),))
    store.audit(r.conn, r.user["id"], "user_block" if _b(blocked) else "user_unblock", "user #%s" % _int(uid))
    return {"ok": True}


@route("GET", "/api/admin/coupons", "admin")
def adm_coupons(r):
    return {"coupons": [rowdict(x) for x in r.conn.execute("SELECT * FROM coupons ORDER BY id DESC")]}


@route("POST", "/api/admin/coupon", "admin")
def adm_coupon(r):
    code, pct = r.need("code", "percent")
    code = re.sub(r"[^A-Za-z0-9_-]", "", str(code)).upper()[:24]
    pct = _int(pct)
    if not code or not 1 <= pct <= 100:
        raise ApiError(400, "Enter a valid code and a percent between 1 and 100")
    if r.body.get("id"):
        r.conn.execute("UPDATE coupons SET active=? WHERE id=?", (_b(r.body.get("active", 1)), _int(r.body["id"])))
    else:
        try:
            r.conn.execute("INSERT INTO coupons(code,percent,max_uses) VALUES(?,?,?)", (code, pct, max(1, _int(r.body.get("max_uses"), 1))))
        except Exception:
            raise ApiError(409, "This coupon code already exists")
    return {"ok": True}


@route("GET", "/api/admin/suppliers", "admin")
def adm_suppliers(r):
    return {"suppliers": [suppliers.public(x) for x in r.conn.execute("SELECT * FROM suppliers ORDER BY id").fetchall()]}


@route("POST", "/api/admin/supplier", "admin")
def adm_supplier(r):
    sid = _int(r.body.get("id")) or None
    sid = suppliers.save(r.conn, r.body, sid)
    store.audit(r.conn, r.user["id"], "supplier_save", "supplier #%s" % sid)  # key never logged
    fulfil.kick_sync(sid)  # all of its products appear within a minute, no manual import
    return {"id": sid}


@route("POST", "/api/admin/supplier/sync", "admin")
def adm_supplier_sync(r):
    sid = _int(r.need("id")[0])
    if not r.conn.execute("SELECT 1 FROM suppliers WHERE id=?", (sid,)).fetchone():
        raise ApiError(404, "Supplier not found")
    r.conn.execute("UPDATE suppliers SET sync_note='' WHERE id=? AND sync_note LIKE ?", (sid, suppliers.KEY_REJECTED + "%"))
    fulfil.kick_sync(sid)
    return {"ok": True}


@route("POST", "/api/admin/supplier/delete", "admin")
def adm_supplier_delete(r):
    sid = _int(r.need("id")[0])
    r.conn.execute("DELETE FROM suppliers WHERE id=?", (sid,))
    store.audit(r.conn, r.user["id"], "supplier_delete", "supplier #%s" % sid)
    return {"ok": True}


@route("POST", "/api/admin/supplier/test", "admin")
def adm_supplier_test(r):
    if limited(("suptest", r.user["id"]), 20, 60):
        raise ApiError(429, "Please wait a moment and try again")
    row = r.conn.execute("SELECT * FROM suppliers WHERE id=?", (_int(r.need("id")[0]),)).fetchone()
    if not row:
        raise ApiError(404, "Supplier not found")
    return suppliers.test(row, str(r.body.get("path", "/")))


@route("GET", "/api/admin/supplier-orders", "admin")
def adm_supplier_orders(r):
    rows = r.conn.execute(
        "SELECT so.id, so.order_id, so.status, so.error, so.cost, so.external_id, so.attempts, so.created_at, so.updated_at, s.name sname, "
        "o.product_name, o.plan_name, o.qty, o.total, o.status ostatus FROM supplier_orders so JOIN suppliers s ON s.id=so.supplier_id "
        "JOIN orders o ON o.id=so.order_id ORDER BY so.id DESC LIMIT 100").fetchall()
    return {"items": [dict(x, cost=x["cost"] / 100, total=x["total"] / 100) for x in rows]}


@route("POST", "/api/admin/supplier-order/retry", "admin")
def adm_supplier_retry(r):
    sid = _int(r.need("id")[0])
    row = r.conn.execute("SELECT * FROM supplier_orders WHERE id=?", (sid,)).fetchone()
    if not row or row["status"] != "attention":
        raise ApiError(409, "Only orders that need attention can be retried")
    o = r.conn.execute("SELECT status FROM orders WHERE id=?", (row["order_id"],)).fetchone()
    if not o or o["status"] != "processing":
        raise ApiError(409, "This order is no longer in processing")
    r.conn.execute("UPDATE supplier_orders SET status='queued', attempts=0, error='', updated_at=? WHERE id=?", (store.now(), sid))
    store.audit(r.conn, r.user["id"], "supplier_retry", "order #%s" % row["order_id"])
    fulfil.kick(sid)
    return {"ok": True}


@route("POST", "/api/admin/supplier/balance", "admin")
def adm_supplier_balance(r):
    row = r.conn.execute("SELECT * FROM suppliers WHERE id=?", (_int(r.need("id")[0]),)).fetchone()
    if not row:
        raise ApiError(404, "Supplier not found")
    if row["kind"] == "buyer":
        raise ApiError(400, "This supplier type has no balance endpoint. Use Test with the products path to check the key.")
    status, _, text = suppliers.request(row, "/balance", timeout=10)
    try:
        j = json.loads(text)
    except ValueError:
        j = {}
    if status != 200:
        raise ApiError(502, "Supplier answered HTTP %d%s" % (status, (": " + str(j.get("error"))) if j.get("error") else ""))
    return {"balance": j.get("balance"), "username": j.get("username"), "membership": j.get("membership")}


@route("POST", "/api/admin/supplier/discover", "admin")
def adm_supplier_discover(r):
    if limited(("supdisc", r.user["id"]), 6, 60):
        raise ApiError(429, "Please wait a moment and try again")
    row = r.conn.execute("SELECT * FROM suppliers WHERE id=?", (_int(r.need("id")[0]),)).fetchone()
    if not row:
        raise ApiError(404, "Supplier not found")
    return {"found": suppliers.discover(row)}


@route("POST", "/api/admin/supplier/import", "admin")
def adm_supplier_import(r):
    if limited(("supimp", r.user["id"]), 10, 60):
        raise ApiError(429, "Please wait a moment and try again")
    row = r.conn.execute("SELECT * FROM suppliers WHERE id=?", (_int(r.need("id")[0]),)).fetchone()
    if not row:
        raise ApiError(404, "Supplier not found")
    try:
        markup = float(r.body.get("markup", 0))
    except (TypeError, ValueError):
        markup = -1
    if not 0 <= markup <= 1000:
        raise ApiError(400, "Markup must be between 0 and 1000 percent")
    dry = bool(r.body.get("dry", True))
    out = suppliers.import_catalog(r.conn, row, str(r.body.get("path", "")), markup, bool(r.body.get("cents")), dry)
    if not dry:
        store.audit(r.conn, r.user["id"], "supplier_import", "supplier #%s: %d new, %d updated" % (row["id"], out["created"], out["updated"]))
    return out


@route("GET", "/api/admin/settings", "admin")
def adm_settings_get(r):
    st = get_settings(r.conn)
    hints = {}
    for k in db.SECRET_SETTINGS:
        v = st.get(k, "")
        hints[k] = ("saved \u2022\u2022\u2022\u2022" + v[-4:]) if len(v) >= 8 else ("saved" if v else "")
        st[k] = ""
    return {"settings": st, "secret_hints": hints}


@route("GET", "/api/admin/autopay", "admin")
def adm_autopay(r):
    st = get_settings(r.conn)
    ok = lambda *p: all(autopay.cfg(st, a, b) for a, b in p)
    return {"mail_env": ok(("imap_host", "IMAP_HOST"), ("imap_user", "IMAP_USER"), ("imap_pass", "IMAP_PASS")),
            "binance_env": ok(("binance_api_key", "BINANCE_API_KEY"), ("binance_api_secret", "BINANCE_API_SECRET")),
            "mail_on": st.get("upi_auto") == "1", "binance_on": st.get("binance_auto") == "1",
            "senders_set": bool((st.get("upi_alert_senders") or "").strip()),
            "status": autopay.STATUS, "now": int(time.time()),
            "upi_balance": _note(st.get("x_upi_balance"), money=True), "binance_balance": _note(st.get("x_binance_balance")),
            "recent": [{"source": x["source"], "ref": x["ref"], "amount": x["amount"] / 100, "currency": x["currency"] or ("INR" if x["source"] == "upi" else ""),
                        "at": x["created_at"], "credited_to": x["email"] or ""} for x in r.conn.execute(
                "SELECT i.source,i.ref,i.amount,i.currency,i.created_at,u.email FROM incoming i LEFT JOIN deposits d ON d.id=i.deposit_id LEFT JOIN users u ON u.id=d.user_id ORDER BY i.id DESC LIMIT 10").fetchall()]}


def _note(v, money=False):
    """'value|unix time' saved by the auto-payment poller -> {value, at} for the admin panel."""
    if not v or "|" not in v:
        return None
    a, t = v.rsplit("|", 1)
    try:
        return {"value": (int(a) / 100) if money else a, "at": int(t)}
    except ValueError:
        return None


@route("POST", "/api/admin/autopay/check", "admin")
def adm_autopay_check(r):
    """'Check now': really logs in to the mailbox / Binance and reports, then asks the poller to run straight away."""
    out = {}
    st = get_settings(r.conn)
    if autopay.cfg(st, "imap_user", "IMAP_USER"):
        out["mail"] = dict(zip(("ok", "message"), autopay.test_mail(r.conn)))
    if autopay.cfg(st, "binance_api_key", "BINANCE_API_KEY"):
        out["binance"] = dict(zip(("ok", "message"), autopay.test_binance(r.conn)))
    autopay.WAKE.set()
    return out


@route("POST", "/api/admin/autopay/test-parse", "admin")
def adm_autopay_parse(r):
    got = autopay.parse_alert(str(r.need("text")[0])[:20000])
    return {"ok": bool(got), "amount_inr": got[0] / 100 if got else None, "utr": got[1] if got else None}


@route("POST", "/api/admin/settings", "admin")
def adm_settings_set(r):
    allowed = set(db.DEFAULT_SETTINGS)
    with tx(r.conn):
        for k, v in r.body.items():
            if k in allowed:
                v = str(v).strip()
                if k == "imap_pass":
                    v = autopay.clean_secret(v)   # Google shows "abcd efgh ijkl mnop"; phones also paste invisible characters: none belong to the password
                elif k in ("imap_user", "imap_host"):
                    v = autopay.clean_secret(v)
                if k in db.SECRET_SETTINGS and not v:
                    continue  # empty = keep the saved secret
                if k in ("imap_host", "imap_user", "imap_pass", "binance_api_key", "binance_api_secret") and (len(v) > 300 or re.search(r"[\r\n\x00]", v)):
                    raise ApiError(400, "Invalid value for %s" % k)
                if k == "tg_bot_token" and not tgbot.TOKEN_RE.match(v):
                    raise ApiError(400, "That does not look like a Telegram bot token (from @BotFather, like 123456789:AA…)")
                if k == "tg_owner_id" and v and not all(tgbot.ID_RE.match(x) for x in re.split(r"[\s,]+", v) if x):
                    raise ApiError(400, "Telegram ID is a number (send /start to your bot to see it). Several IDs: separate with commas")
                if k == "tg_enabled" and v not in ("0", "1"):
                    raise ApiError(400, "tg_enabled must be 0 or 1")
                if k in ("min_deposit", "max_deposit", "referral_reward"):
                    to_cents(v)
                if k == "usd_inr_rate" and not re.match(r"^\d+(\.\d+)?$", v):
                    raise ApiError(400, "Invalid INR rate")
                if k == "usdt_address" and v and not re.match(r"^0x[0-9a-fA-F]{40}$", v):
                    raise ApiError(400, "Invalid USDT address")
                if k in ("upi_auto", "binance_auto", "upi_require_dkim") and v not in ("0", "1"):
                    raise ApiError(400, "%s must be 0 or 1" % k)
                if k == "upi_alert_senders" and v and not all(re.match(r"^@?[^\s@,]+(@[^\s@,]+)?$", x.strip()) for x in v.split(",")):
                    raise ApiError(400, "Invalid sender list (comma-separated, e.g. alerts@bank.com or @bank.com)")
                if k == "methods_enabled":
                    v = ",".join(x for x in v.split(",") if x in ("upi", "binance_id", "usdt_bep20"))
                if k in ("support_telegram", "support_email", "support_instagram", "support_whatsapp"):
                    v = _clean_contact(k, v)
                if k == "upi_qr":
                    v = _image(v)
                if k == "site_url" and v and not re.match(r"^https?://[^\s/]+$", v.rstrip("/")):
                    raise ApiError(400, "Site URL must look like https://example.com")
                if k in ("bsc_rpc", "support_url") and v and not v.startswith("https://"):
                    raise ApiError(400, "%s must start with https://" % k)
                r.conn.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))
        store.audit(r.conn, r.user["id"], "settings_update", ",".join(k for k in r.body if k in allowed and not (k in db.SECRET_SETTINGS and not str(r.body[k]).strip())))
    # saving a login switches that auto-payment on straight away and checks it, so the admin sees at once if it works
    out = {"ok": True}
    touched_mail = any(str(r.body.get(k, "")).strip() for k in ("imap_user", "imap_pass"))
    touched_bin = any(str(r.body.get(k, "")).strip() for k in ("binance_api_key", "binance_api_secret"))
    touched_tg = any(str(r.body.get(k, "")).strip() for k in ("tg_bot_token", "tg_owner_id"))
    if touched_tg:
        with tx(r.conn):
            r.conn.execute("INSERT INTO settings(key,value) VALUES('tg_enabled','1') ON CONFLICT(key) DO UPDATE SET value=excluded.value")
        out["telegram"] = dict(zip(("ok", "message"), tgbot.check(r.conn, get_settings(r.conn))))
        tgbot.WAKE.set()
    if touched_mail or touched_bin:
        flags = {}
        if touched_mail:
            flags["upi_auto"] = "1"
        if touched_bin:
            flags["binance_auto"] = "1"
        with tx(r.conn):
            for k, v in flags.items():
                r.conn.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))
        if touched_mail:
            out["mail"] = dict(zip(("ok", "message"), autopay.test_mail(r.conn)))
        if touched_bin:
            out["binance"] = dict(zip(("ok", "message"), autopay.test_binance(r.conn)))
        autopay.WAKE.set()
    return out


# ---------------------------------------------------------------- AI video generator (admin only, key stays on the server)
def _aiv_state(conn):
    st = get_settings(conn)
    k = aivideo.api_key(st)
    rows = conn.execute("SELECT * FROM ai_videos ORDER BY id DESC LIMIT 40").fetchall()
    return {"enabled": st.get("aivideo_enabled") == "1", "provider": "Agnes AI",
            "key_hint": ("saved \u2022\u2022\u2022\u2022" + k[-4:]) if len(k) >= 8 else ("saved" if k else ""),
            "key_from_env": bool(k) and not (st.get("agnes_api_key") or "").strip(),
            "status": aivideo.status_note(st), "site_url": (st.get("site_url") or "").rstrip("/") + "/" if st.get("site_url") else aivideo.DEFAULT_SITE,
            "models": [{"id": m, "label": v["label"], "sizes": v["sizes"], "max_images": v["max_images"]} for m, v in aivideo.MODELS.items()],
            "aspects": [{"id": a, "label": l} for a, l in aivideo.ASPECTS], "seconds": aivideo.SECONDS,
            "apps": aivideo.brand_assets(conn), "videos": [aivideo.public(x) for x in rows]}


@route("GET", "/api/admin/aivideo", "admin")
def adm_aivideo(r):
    return _aiv_state(r.conn)


@route("POST", "/api/admin/aivideo/enable", "admin")
def adm_aivideo_enable(r):
    on = "1" if r.body.get("enabled") else "0"
    with tx(r.conn):
        r.conn.execute("INSERT INTO settings(key,value) VALUES('aivideo_enabled',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (on,))
        store.audit(r.conn, r.user["id"], "aivideo_enable", on)
    return {"ok": True, "enabled": on == "1"}


@route("POST", "/api/admin/aivideo/key", "admin")
def adm_aivideo_key(r):
    key = str(r.need("api_key")[0]).strip()
    if not re.fullmatch(r"[\x21-\x7e]{8,300}", key):
        raise ApiError(400, "That does not look like an API key (no spaces, 8+ characters)")
    with tx(r.conn):
        r.conn.execute("INSERT INTO settings(key,value) VALUES('agnes_api_key',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key,))
        store.audit(r.conn, r.user["id"], "aivideo_key", "key updated")   # the key itself is never written to the log
    ok, msg = aivideo.test_connection(r.conn)
    return {"ok": True, "test": {"ok": ok, "message": msg}}


@route("POST", "/api/admin/aivideo/test", "admin")
def adm_aivideo_test(r):
    if limited(("aivtest", r.user["id"]), 10, 600):
        raise ApiError(429, "Too many tests. Try again in a few minutes")
    ok, msg = aivideo.test_connection(r.conn)
    return {"ok": ok, "message": msg}


@route("POST", "/api/admin/aivideo/generate", "admin")
def adm_aivideo_generate(r):
    vid = aivideo.create(r.conn, r.user["id"], r.body)
    return {"ok": True, "id": vid}


@route("GET", "/api/admin/aivideo/status", "admin")
def adm_aivideo_status(r):
    try:
        vid = int(r.params.get("id", 0))
    except ValueError:
        raise ApiError(400, "Bad id")
    row = r.conn.execute("SELECT * FROM ai_videos WHERE id=?", (vid,)).fetchone()
    if not row:
        raise ApiError(404, "Video not found")
    return aivideo.public(aivideo.refresh(r.conn, row))


@route("POST", "/api/admin/aivideo/delete", "admin")
def adm_aivideo_delete(r):
    try:
        vid = int(r.need("id")[0])
    except (TypeError, ValueError):
        raise ApiError(400, "Bad id")
    aivideo.delete(r.conn, r.user["id"], vid)
    return {"ok": True}


@route("POST", "/api/admin/upload", "staff")
def adm_upload(r):
    (data,) = r.need("data")
    try:
        raw = base64.b64decode(data, validate=True)
    except Exception:
        raise ApiError(400, "Invalid file")
    if len(raw) > 1_000_000:
        raise ApiError(400, "Image must be smaller than 1 MB")
    ext = next((e for m, e in IMG_MAGIC.items() if raw.startswith(m)), None)
    if ext == ".webp" and raw[8:12] != b"WEBP":
        ext = None
    if not ext:
        raise ApiError(400, "Only PNG, JPG or WEBP images are allowed")
    name = secrets.token_hex(8) + ext
    with open(os.path.join(db.UPLOAD_DIR, name), "wb") as f:
        f.write(raw)
    return {"url": "/uploads/" + name}


# ============================================================ server
_GZ = {}
CSP = ("default-src 'self'; img-src 'self' data: blob: https://*.googleusercontent.com; style-src 'self' 'unsafe-inline' https://accounts.google.com/gsi/style; script-src 'self' https://accounts.google.com/gsi/client; "
       "connect-src 'self' https://accounts.google.com/gsi/; frame-src https://accounts.google.com/gsi/; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


class Handler(BaseHTTPRequestHandler):
    server_version = "VaultStore"
    timeout = 30  # slow/atak gaye connections band
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *a):
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % a))

    def cookie_token(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "sid":
                return v
        return ""

    def client_ip(self):
        if self.client_address[0] in ("127.0.0.1", "::1"):
            return self.headers.get("X-Real-IP") or self.client_address[0]
        return self.client_address[0]

    def send_json(self, status, obj, cookie=None):
        try:
            self._send_json(status, obj, cookie)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True  # the browser gave up waiting; nothing more to send

    def _send_json(self, status, obj, cookie=None):
        body = json.dumps(obj).encode()
        gz = len(body) > 1400 and "gzip" in (self.headers.get("Accept-Encoding") or "")
        if gz:
            import gzip
            body = gzip.compress(body, 5)
        self.send_response(status)
        if gz:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if self.close_connection:
            self.send_header("Connection", "close")
        if cookie is not None:
            secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
            if cookie:
                self.send_header("Set-Cookie", "sid=%s; HttpOnly; SameSite=Lax; Path=/; Max-Age=%d%s" % (cookie, store.SESSION_TTL, secure))
            else:
                self.send_header("Set-Cookie", "sid=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0%s" % secure)
        self.end_headers()
        self.wfile.write(body)

    def handle_any(self, method):
        u = urlparse(self.path)
        path = u.path
        if method == "GET" and path == "/api/admin/aivideo/file":
            return self.serve_video({k: v[0] for k, v in parse_qs(u.query).items()})
        if path.startswith("/api/"):
            return self.handle_api(method, path, {k: v[0] for k, v in parse_qs(u.query).items()})
        if method == "GET" and path.startswith("/uploads/"):
            return self.serve_file(db.UPLOAD_DIR, path[len("/uploads/"):], upload=True)
        if method == "GET":
            return self.serve_file(WEB_DIR, path.lstrip("/") or "index.html")
        self.send_json(404, {"error": "Not found"})

    def handle_api(self, method, path, params):
        conn = None
        self._body_read = method != "POST"
        try:
            fn = level = None
            m = None
            for meth, rx, f, lv in ROUTES:
                mm = rx.match(path)
                if mm:
                    if meth == method:
                        fn, level, m = f, lv, mm
                        break
                    m = "method"
            if fn is None:
                raise ApiError(405 if m else 404, "Not found")
            body = {}
            if method == "POST":
                if self.headers.get("X-Requested-With") != "fetch":
                    raise ApiError(403, "Bad request")
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    raise ApiError(400, "Bad request")
                if n < 0:
                    raise ApiError(400, "Bad request")
                if n > (MAX_UPLOAD_BODY if path == "/api/admin/upload" else MAX_BODY):
                    raise ApiError(413, "Request is too large")
                raw = self.rfile.read(n) if n else b"{}"
                self._body_read = True
                try:
                    body = json.loads(raw.decode() or "{}")
                except ValueError:
                    raise ApiError(400, "Invalid JSON")
                if not isinstance(body, dict):
                    raise ApiError(400, "A JSON object is required")
            hit = store.PUBLIC_CACHE.get(path) if method == "GET" and level == "pub" and not params else None
            if hit and hit[0] == 0 and hit[2] < 3:
                hit = None  # a change happened and the page builds fast: rebuild it now so the change shows at once
            if hit:  # an old copy is better than a slow page: serve it at once, rebuild in the background when it is stale
                if time.time() - hit[0] >= store.PUBLIC_TTL:
                    store.refresh_public(path, PUBLIC_BUILD[path], connect)
                return self.send_json(200, hit[1])
            t_req = time.time()
            conn = connect()
            user = store.user_by_token(conn, self.cookie_token())
            if level in ("user", "admin", "staff") and not user:
                raise ApiError(401, "Please sign in first")
            if level == "admin" and not user["is_admin"]:
                raise ApiError(403, "Administrator access required")
            if level == "staff" and not (user["is_admin"] or user["is_support"]):
                raise ApiError(403, "Administrator or support access required")
            req = Req(self, params, body, user, conn, self.client_ip())
            out = fn(req)
            if method == "POST":
                store.clear_public_cache()  # any change (admin edit, purchase, deposit…) shows up immediately
            elif level == "pub" and not params and path in ("/api/catalog", "/api/settings") and not req.set_cookie:
                store.PUBLIC_CACHE[path] = (time.time(), out, time.time() - t_req)
            self.send_json(200, out, cookie=req.set_cookie)
        except ApiError as e:
            if not self._body_read:
                self.close_connection = True
            self.send_json(e.status, {"error": e.msg})
        except Exception as e:  # noqa
            if not self._body_read:
                self.close_connection = True
            sys.stderr.write("ERROR %r\n" % (e,))
            import traceback
            traceback.print_exc()
            self.send_json(500, {"error": "Server error"})
        finally:
            if conn:
                conn.close()

    def serve_file(self, root, rel, upload=False):
        root = os.path.realpath(root)
        full = os.path.realpath(os.path.join(root, rel))
        if not full.startswith(root + os.sep) or not os.path.isfile(full):
            return self.send_json(404, {"error": "Not found"})
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if upload and ctype not in ("image/png", "image/jpeg", "image/webp"):
            return self.send_json(404, {"error": "Not found"})
        with open(full, "rb") as f:
            data = f.read()
        gz = False
        if len(data) > 1200 and (ctype.startswith("text/") or ctype.endswith("javascript") or ctype.endswith("json") or ctype.endswith("svg+xml")) \
                and "gzip" in (self.headers.get("Accept-Encoding") or ""):
            key = (full, os.path.getmtime(full))   # compressed once, reused: far fewer bytes over the slow VPS link
            if key not in _GZ:
                _GZ[key] = gzip.compress(data, 6)
            data, gz = _GZ[key], True
        self.send_response(200)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith("text/") or ctype.endswith("javascript") else ""))
        if gz:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "public, max-age=300")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        if upload:
            self.send_header("Content-Security-Policy", "default-src 'none'")
        elif ctype == "text/html":
            self.send_header("Content-Security-Policy", CSP)
        self.end_headers()
        self.wfile.write(data)

    def serve_video(self, params):
        """Admin-only video file (preview with seeking, or download). Not in /uploads: that folder is public."""
        conn = None
        try:
            conn = connect()
            user = store.user_by_token(conn, self.cookie_token())
            if not user or not user["is_admin"]:
                return self.send_json(403, {"error": "Administrator access required"})
            try:
                vid = int(params.get("id", 0))
            except ValueError:
                return self.send_json(400, {"error": "Bad id"})
            row = conn.execute("SELECT local_file FROM ai_videos WHERE id=?", (vid,)).fetchone()
            full = os.path.join(aivideo.VIDEO_DIR, os.path.basename(row["local_file"])) if row and row["local_file"] else ""
            if not full or not os.path.isfile(full):
                return self.send_json(404, {"error": "Video file not available"})
        finally:
            if conn:
                conn.close()
        size = os.path.getsize(full)
        start, end, status = 0, size - 1, 200
        m = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range") or "")
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
            else:
                start = max(0, size - int(m.group(2)))
            end = min(end, size - 1)
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % size)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = 206
        self.send_response(status)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if status == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        if params.get("dl"):
            self.send_header("Content-Disposition", 'attachment; filename="vault-ott-video-%d.mp4"' % vid)
        self.send_header("Cache-Control", "private, no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            with open(full, "rb") as f:
                f.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = f.read(min(262144, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def do_GET(self):
        self.handle_any("GET")

    def do_POST(self):
        self.handle_any("POST")


class _Q:  # the little bit of a request that a public page builder needs
    def __init__(self, conn):
        self.conn, self.user, self.set_cookie = conn, None, None


PUBLIC_BUILD = {
    "/api/catalog": lambda conn: {"categories": store.public_catalog(conn), "apps": store.public_apps(conn)},
    "/api/settings": lambda conn: api_settings(_Q(conn)),
}


def main():
    db.init()
    for _p in PUBLIC_BUILD:  # build the shop pages right at start, so the first visitor does not wait
        store.refresh_public(_p, PUBLIC_BUILD[_p], connect)
    autopay.start()
    fulfil.start()
    tgbot.start()
    host, port = os.environ.get("HOST", "127.0.0.1"), int(os.environ.get("PORT", "8000"))
    srv = ThreadingHTTPServer((host, port), Handler)
    srv.daemon_threads = True
    print("Vault Store server http://%s:%d" % (host, port), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
