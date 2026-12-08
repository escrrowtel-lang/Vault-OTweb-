"""Business logic: wallet, orders, inventory, deposits, referral."""
import hashlib
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_CEILING
import hmac
import os
import threading
import re
import secrets
import time

import payments
from db import ApiError, tx, to_cents, get_settings

EMAIL_RE = re.compile(r"^[^@\s<>\"'`]{1,64}@[^@\s<>\"'`]{1,255}\.[^@\s<>\"'`]{2,}$")  # no markup characters in an address
PHONE_RE = re.compile(r"^\+?[0-9][0-9\-\s]{6,18}[0-9]$")
SESSION_TTL = 30 * 86400
COLLECT_LABEL = {"email": "Email", "phone": "Phone", "email_pass": "Email & password"}


def now():
    return int(time.time())


# ---------------------------------------------------------------- auth
def _hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)


def _ref_code(conn):
    while True:
        c = secrets.token_hex(4).upper()
        if not conn.execute("SELECT 1 FROM users WHERE ref_code=?", (c,)).fetchone():
            return c


def create_user(conn, email, password, name="", ref="", is_admin=0):
    email = (email or "").strip().lower()
    if not EMAIL_RE.match(email):
        raise ApiError(400, "Invalid email address")
    if len(password or "") < 8 or len(password) > 200:
        raise ApiError(400, "Password must be at least 8 characters")
    salt = secrets.token_bytes(16)
    ph = _hash(password, salt)
    with tx(conn):
        if conn.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
            raise ApiError(409, "This email is already registered")
        referrer = None
        if ref:
            r = conn.execute("SELECT id FROM users WHERE ref_code=?", (ref.strip().upper(),)).fetchone()
            referrer = r["id"] if r else None
        cur = conn.execute(
            "INSERT INTO users(email,name,pass_hash,pass_salt,is_admin,ref_code,referred_by,created_at)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (email, (name or "").strip()[:60], ph, salt, 1 if is_admin else 0, _ref_code(conn), referrer, now()))
        return cur.lastrowid


def login(conn, email, password):
    email = (email or "").strip().lower()
    u = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    # constant-ish time: hash hamesha karo
    salt = u["pass_salt"] if u else b"\0" * 16
    ph = _hash(password or "", salt)
    if not u or not hmac.compare_digest(ph, u["pass_hash"]):
        raise ApiError(401, "Incorrect email or password")
    if u["blocked"]:
        raise ApiError(403, "This account has been blocked")
    token = secrets.token_urlsafe(32)
    conn.execute("INSERT INTO sessions(token_hash,user_id,expires_at) VALUES(?,?,?)",
                 (hashlib.sha256(token.encode()).hexdigest(), u["id"], now() + SESSION_TTL))
    conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now(),))
    return token, u


COLLECT_TOKENS = ("email", "password", "phone", "note")
_LEGACY_COLLECT = {"email": ["email"], "phone": ["phone"], "email_pass": ["email", "password"]}
NOTE_MAX = 1500  # about 200 words


def collect_fields(row, supplier_needs_email=False):
    """Which things the buyer must give at checkout for this plan (admin/reseller choice; falls back to the older single option)."""
    raw = (row["collect_fields"] if "collect_fields" in row.keys() else "") or ""
    f = [t for t in COLLECT_TOKENS if t in raw.split(",")]
    if not f:
        f = list(_LEGACY_COLLECT.get(row["collect"] or "", []))
    if not f and supplier_needs_email:
        f = ["email"]
    return f


def clean_picture(url):
    """Only keep a Google profile photo URL (https, *.googleusercontent.com)."""
    url = str(url or "").strip()
    m = re.match(r"^https://([a-z0-9-]+\.)*googleusercontent\.com/[A-Za-z0-9_./=~%+-]{1,300}$", url)
    return url if m else ""


def google_login(conn, sub, email, name, ref="", picture=""):
    """Sign in (or sign up) with a Google identity whose email Google has verified. Returns (session token, user row)."""
    email = (email or "").strip().lower()
    if not sub or not EMAIL_RE.match(email):
        raise ApiError(400, "Google did not return a usable email address")
    with tx(conn):
        u = conn.execute("SELECT * FROM users WHERE google_sub=?", (sub,)).fetchone()
        if not u:
            u = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
            if u:
                conn.execute("UPDATE users SET google_sub=? WHERE id=?", (sub, u["id"]))
            else:
                salt = secrets.token_bytes(16)
                referrer = None
                if ref:
                    r = conn.execute("SELECT id FROM users WHERE ref_code=?", (ref.strip().upper(),)).fetchone()
                    referrer = r["id"] if r else None
                # random password nobody knows: the account is reachable only through Google (or a password reset)
                conn.execute("INSERT INTO users(email,name,pass_hash,pass_salt,is_admin,ref_code,referred_by,created_at,google_sub)"
                             " VALUES(?,?,?,?,0,?,?,?,?)",
                             (email, (name or "").strip()[:60], _hash(secrets.token_urlsafe(32), salt), salt, _ref_code(conn), referrer, now(), sub))
                u = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        if u["blocked"]:
            raise ApiError(403, "This account has been blocked")
        pic = clean_picture(picture)
        if pic and pic != u["picture"]:
            conn.execute("UPDATE users SET picture=? WHERE id=?", (pic, u["id"]))
            u = conn.execute("SELECT * FROM users WHERE id=?", (u["id"],)).fetchone()
        token = secrets.token_urlsafe(32)
        conn.execute("INSERT INTO sessions(token_hash,user_id,expires_at) VALUES(?,?,?)",
                     (hashlib.sha256(token.encode()).hexdigest(), u["id"], now() + SESSION_TTL))
    return token, u


def user_by_token(conn, token):
    if not token:
        return None
    return conn.execute(
        "SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=? AND s.expires_at>? AND u.blocked=0",
        (hashlib.sha256(token.encode()).hexdigest(), now())).fetchone()


def logout(conn, token):
    if token:
        conn.execute("DELETE FROM sessions WHERE token_hash=?", (hashlib.sha256(token.encode()).hexdigest(),))


RESET_TTL = 3600


def audit(conn, admin_id, action, detail=""):
    conn.execute("INSERT INTO audit(admin_id,action,detail,created_at) VALUES(?,?,?,?)",
                 (admin_id, action[:40], str(detail)[:300], now()))


def make_reset_token(conn, user_id):
    token = secrets.token_urlsafe(32)
    with tx(conn):
        conn.execute("DELETE FROM password_resets WHERE user_id=? OR expires_at<?", (user_id, now()))
        conn.execute("INSERT INTO password_resets(token_hash,user_id,expires_at) VALUES(?,?,?)",
                     (hashlib.sha256(token.encode()).hexdigest(), user_id, now() + RESET_TTL))
    return token


def reset_password(conn, token, password):
    if len(password or "") < 8 or len(password) > 200:
        raise ApiError(400, "Password must be at least 8 characters")
    th = hashlib.sha256((token or "").encode()).hexdigest()
    salt = secrets.token_bytes(16)
    ph = _hash(password, salt)
    with tx(conn):
        row = conn.execute("SELECT user_id FROM password_resets WHERE token_hash=? AND expires_at>?", (th, now())).fetchone()
        if not row:
            raise ApiError(400, "This reset link is invalid or has expired")
        # token sirf ek baar chalta hai
        conn.execute("DELETE FROM password_resets WHERE token_hash=?", (th,))
        conn.execute("UPDATE users SET pass_hash=?, pass_salt=? WHERE id=?", (ph, salt, row["user_id"]))
        conn.execute("DELETE FROM sessions WHERE user_id=?", (row["user_id"],))
    return row["user_id"]


def update_profile(conn, user_id, name):
    name = " ".join(str(name or "").split())[:60]
    with tx(conn):
        conn.execute("UPDATE users SET name=? WHERE id=?", (name, user_id))
    return name


def change_password(conn, user, current, new, keep_token=""):
    """Current password check, then new hash; every other session is signed out."""
    if not hmac.compare_digest(_hash(current or "", user["pass_salt"]), user["pass_hash"]):
        raise ApiError(400, "Your current password is incorrect")
    if len(new or "") < 8 or len(new) > 200:
        raise ApiError(400, "Password must be at least 8 characters")
    if new == current:
        raise ApiError(400, "Choose a password different from the current one")
    salt = secrets.token_bytes(16)
    keep = hashlib.sha256(keep_token.encode()).hexdigest()
    with tx(conn):
        conn.execute("UPDATE users SET pass_hash=?, pass_salt=? WHERE id=?", (_hash(new, salt), salt, user["id"]))
        conn.execute("DELETE FROM sessions WHERE user_id=? AND token_hash<>?", (user["id"], keep))


# ---------------------------------------------------------------- wallet
_REF_SALT = []


def public_ref(conn, order_id):
    """What customers see instead of the running order number: an opaque code (VS-7K2Q9M). Only the shop owner can map it back to the real number."""
    if not _REF_SALT:
        row = conn.execute("SELECT v FROM tg_state WHERE k='ref_salt'").fetchone()
        if not row:
            conn.execute("INSERT INTO tg_state(k,v) VALUES('ref_salt',?) ON CONFLICT(k) DO NOTHING", (secrets.token_hex(16),))
            row = conn.execute("SELECT v FROM tg_state WHERE k='ref_salt'").fetchone()
        _REF_SALT.append(row["v"].encode())
    mac = hmac.new(_REF_SALT[0], b"order:%d" % int(order_id), "sha256").digest()
    alpha = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    n = int.from_bytes(mac[:6], "big")
    return "VS-" + "".join(alpha[(n >> (5 * i)) & 31] for i in range(6))


def notify_user(conn, user_id, title, body="", link=""):
    """A private message on the user's bell. Never allowed to break the money or delivery step it is called from."""
    try:
        conn.execute("INSERT INTO notices(title,body,link,user_id,created_at) VALUES(?,?,?,?,?)", (title[:80], body[:500], link, user_id, now()))
        conn.execute("DELETE FROM notices WHERE user_id<>0 AND created_at<?", (now() - 30 * 86400,))
    except Exception:
        pass


def credit(conn, user_id, delta, reason, ref=""):
    """tx ke andar hi call karo."""
    row = conn.execute("SELECT balance FROM users WHERE id=?", (user_id,)).fetchone()
    nb = row["balance"] + delta
    if nb < 0:
        raise ApiError(402, "Insufficient balance")
    conn.execute("UPDATE users SET balance=? WHERE id=?", (nb, user_id))
    conn.execute("INSERT INTO ledger(user_id,delta,reason,ref,balance_after,created_at) VALUES(?,?,?,?,?,?)",
                 (user_id, delta, reason, str(ref), nb, now()))
    if reason == "deposit" and delta > 0:
        notify_user(conn, user_id, "💰 $%.2f added to your wallet" % (delta / 100), "Your payment was received. You can order now.", "plans.html")
    return nb


# ---------------------------------------------------------------- catalog
def available(conn, variation_id, mode):
    if mode == "auto":
        return conn.execute("SELECT COUNT(*) n FROM inventory WHERE variation_id=? AND status='available'",
                            (variation_id,)).fetchone()["n"]
    return conn.execute("SELECT stock FROM variations WHERE id=?", (variation_id,)).fetchone()["stock"]


def stock_map(conn):
    """Available stock for every variation in two queries (auto = unsold inventory rows, manual = variations.stock)."""
    inv = {r["variation_id"]: r["n"] for r in conn.execute(
        "SELECT variation_id, COUNT(*) n FROM inventory WHERE status='available' GROUP BY variation_id").fetchall()}
    return inv


def _group(rows, key):
    d = {}
    for r in rows:
        d.setdefault(r[key], []).append(r)
    return d


# Shop pages that are the same for everybody are kept in memory, so visitors get them instantly without touching the database
# (with a far-away database the catalog can take many seconds to build). A page is never thrown away: an old copy is served at once
# while a fresh one is built in the background, and everything is rebuilt from the database by itself after a restart.
PUBLIC_CACHE = {}      # path -> (built_at, data, seconds the build took); built_at 0 = a change happened since
PUBLIC_TTL = 30
_REFRESHING = set()
_REFRESH_LOCK = threading.Lock()


def clear_public_cache():
    """Something changed: mark every kept page stale (it is still served until the fresh copy is ready)."""
    for k, v in list(PUBLIC_CACHE.items()):
        PUBLIC_CACHE[k] = (0, v[1], v[2])


def refresh_public(path, build, connect):
    """Build one shop page in the background (one build per page at a time)."""
    import sys
    with _REFRESH_LOCK:
        if path in _REFRESHING:
            return
        _REFRESHING.add(path)

    def run():
        conn = None
        try:
            conn = connect()
            t0 = time.time()
            data = build(conn)
            PUBLIC_CACHE[path] = (time.time(), data, time.time() - t0)
        except Exception as e:  # noqa
            sys.stderr.write("cache refresh %s failed: %r\n" % (path, e))
        finally:
            with _REFRESH_LOCK:
                _REFRESHING.discard(path)
            try:
                conn and conn.close()
            except Exception:  # noqa
                pass
    threading.Thread(target=run, daemon=True).start()


def public_apps(conn):
    """Active apps (brands). Each app has ONE logo that is shown on every product assigned to it."""
    return [{"id": a["id"], "name": a["name"], "emoji": a["emoji"], "image": a["image"], "pinned": a["pinned"]}
            for a in conn.execute("SELECT * FROM apps WHERE active=1 ORDER BY pinned DESC,position,name,id").fetchall()]


def public_catalog(conn):
    out = []
    needs = {r["variation_id"] for r in conn.execute("SELECT variation_id FROM supplier_items WHERE needs_email=1").fetchall()}
    inv = stock_map(conn)
    apps = {a["id"]: a for a in conn.execute("SELECT * FROM apps WHERE active=1").fetchall()}
    prods_by_cat = _group(conn.execute("SELECT id,category_id,name,substr(description,1,180) AS description,image,glyph,color,mode,app_id,pinned FROM products WHERE active=1 ORDER BY pinned DESC,position,id").fetchall(), "category_id")
    vars_by_prod = _group(conn.execute("SELECT id,product_id,name,price,stock,min_qty,max_qty,collect,collect_fields FROM variations WHERE active=1 ORDER BY position,price,id").fetchall(), "product_id")
    for c in conn.execute("SELECT * FROM categories WHERE active=1 ORDER BY position,id").fetchall():
        prods = []
        for p in prods_by_cat.get(c["id"], []):
            vs = []
            for v in vars_by_prod.get(p["id"], []):
                stock = inv.get(v["id"], 0) if p["mode"] == "auto" else v["stock"]
                # an admin-set "collect" on the plan wins; a supplier that itself requires an email still works if not overridden
                fields = collect_fields(v, v["id"] in needs)
                vs.append({"id": v["id"], "name": v["name"], "price": v["price"] / 100, "stock": stock,
                           "min_qty": v["min_qty"], "max_qty": v["max_qty"],
                           "prebook": p["mode"] == "auto" and stock == 0,
                           "needs_email": "email" in fields, "fields": fields})
            if vs:
                app = apps.get(p["app_id"] or 0)
                # the app's single logo wins over a product's own image, so every product of an app looks the same
                image = (app["image"] if app and app["image"] else "") or p["image"] or c["image"]
                prods.append({"id": p["id"], "name": p["name"], "description": p["description"] or "", "image": image,
                              "glyph": p["glyph"], "color": p["color"], "mode": p["mode"], "variations": vs,
                              "app_id": app["id"] if app else 0, "app_name": app["name"] if app else "", "pinned": p["pinned"]})
        if prods:
            out.append({"id": c["id"], "name": c["name"], "emoji": c["emoji"], "image": c["image"], "products": prods})
    return out


# Extra words that also mean an app (matched as whole words). The app's own name always counts.
APP_ALIASES = {
    "disney hotstar": ["hotstar", "disney"], "prime video": ["amazon prime", "primevideo", "prime"], "youtube premium": ["youtube", "yt premium"],
    "apple tv": ["appletv"], "microsoft 365": ["office 365", "office365", "microsoft office", "ms office", "m365"], "chatgpt": ["openai", "gpt"],
    "microsoft copilot": ["copilot"], "linkedin premium": ["linkedin"], "xbox game pass": ["game pass", "xbox"], "playstation plus": ["ps plus", "playstation"],
    "discord nitro": ["nitro", "discord"], "telegram premium": ["telegram"], "snapchat": ["snapchat plus", "snap"], "jiocinema": ["jio cinema", "jiohotstar"],
    "amazon music": ["amazon prime music"], "sonyliv": ["sony liv"], "zee5": ["zee 5"], "hbo max": ["max"],
}
APP_ALIASES.update({
    "nordvpn": ["nord vpn"], "expressvpn": ["express vpn"], "protonvpn": ["proton vpn", "proton"], "surfshark": ["surf shark"],
    "chatgpt": ["openai", "gpt", "codex", "chat gpt", "sora"], "gemini": ["google ai", "veo", "gemini ultra", "gemini pro", "antigravity", "google one"],
    "claude": ["anthropic"], "adobe": ["photoshop", "adobe express", "firefox express", "lightroom", "premiere", "acrobat"], "capcut": ["cap cut"],
    "perplexity": ["perplexity pro"], "grok": ["supergrok", "x premium"], "canva": ["canva pro"], "midjourney": ["mid journey"],
    "microsoft 365": ["office 365", "office365", "microsoft office", "ms office", "m365", "ms365", "ms 365"],
    "duolingo": ["duolingo super", "duo"], "spotify": ["spotify premium"], "youtube premium": ["youtube", "yt premium", "yt"],
})

# Well-known services that are NOT in the ready-made list. When a product mentions one, the app is created on the spot (name + letter tile; add the logo later).
EXTRA_BRANDS = {
    "Figma": [], "Zoom": [], "Udemy": [], "ElevenLabs": ["eleven labs", "elevenlabs"], "Replit": [], "Miro": [], "JetBrains": ["jetbrains", "pycharm", "intellij"],
    "Autodesk": ["autodesk"], "Framer": [], "Scribd": [], "edX": [], "iLovePDF": ["ilovepdf", "i love pdf", "pdf2go"], "HMA VPN": ["hma", "hma vpn"],
    "Gmail": ["gmail"], "Outlook & Hotmail": ["outlook", "hotmail"], "DeepSeek": ["deepseek"], "Kimi": ["kimi"], "Shahid": ["shahid"], "Render": [],
    "Cursor": [], "Windsurf": [], "Lovable": [], "GitHub Copilot": ["github copilot", "github"], "Quillbot": [], "Turnitin": [], "Semrush": [], "Ahrefs": [],
    "Envato": [], "Freepik": [], "PicsArt": ["picsart"], "Alight Motion": [], "Udacity": [], "Pluralsight": [], "Mubi": [], "Vimeo": [], "Dropbox": [],
    "Google One": [], "OneDrive": [], "Office 365": [], "Windows": ["windows key", "windows 11", "windows 10"], "Kaspersky": [], "McAfee": [], "Norton": [],
    "Higgsfield": [], "Artlist": [], "OpenArt": ["open art", "openart"], "LarAI": ["lar ai", "larai"], "Muse AI": ["muse"], "eSIM": ["esim"], "Amazon": ["amazon account"],
    "Krea": [], "Leonardo AI": ["leonardo"], "Runway": [], "Pika": [], "Kling": [], "Luma": [], "Suno": [], "Udio": [], "Hailuo": [], "PixVerse": [], "Vidu": [],
    "HeyGen": [], "Synthesia": [], "Descript": [], "VEED": [], "Gamma": [], "Poe": [], "Character AI": ["character ai"], "Jasper": [], "Writesonic": [],
    "Speechify": [], "Murf": [], "Otter": [], "Fireflies": [], "Wondershare": [], "Filmora": [], "Cutout Pro": ["cutout"], "Remini": [], "Lensa": [],
    "IPVanish": [], "PIA VPN": ["pia"], "CyberGhost": [], "Hotspot Shield": [], "Tunnelbear": [], "V2Ray": ["v2ray"], "Proxy": ["proxy", "proxies"],
}


def _words(s):
    return " " + re.sub(r"[^a-z0-9]+", " ", str(s).lower()).strip() + " "


def app_keys(conn):
    """[(app_id, [search phrases])] for every active app."""
    out = []
    for a in conn.execute("SELECT id,name FROM apps WHERE active=1").fetchall():
        w = _words(a["name"]).strip()
        out.append((a["id"], [w] + APP_ALIASES.get(w, [])))
    return out


def match_app(keys, product_name):
    """Best app for a product name: the longest whole-word match wins (so "YouTube Music" beats "YouTube"). 0 = none."""
    hay, best, best_len = _words(product_name), 0, 0
    for aid, terms in keys:
        for t in terms:
            if t and (" %s " % t) in hay and len(t) > best_len:
                best, best_len = aid, len(t)
    return best


def auto_assign_apps(conn):
    """Put every product that has no app yet into the app its name mentions. Never changes a product that already has an app.
    A product that names a well-known service we have no app for yet gets that app created (letter tile)."""
    keys = app_keys(conn)
    n = 0
    names = {r["name"].lower(): r["id"] for r in conn.execute("SELECT id,name FROM apps").fetchall()}
    extra = [(brand, [_words(brand).strip()] + [_words(t).strip() for t in terms]) for brand, terms in EXTRA_BRANDS.items()]
    pos = (conn.execute("SELECT COALESCE(MAX(position),0) AS p FROM apps").fetchone()["p"] or 0) + 1
    for p in conn.execute("SELECT id,name FROM products WHERE app_id=0").fetchall():
        aid = match_app(keys, p["name"])
        if not aid:
            hay = _words(p["name"])
            for brand, terms in extra:
                if any(t and (" %s " % t) in hay for t in terms):
                    aid = names.get(brand.lower())
                    if not aid:
                        aid = names[brand.lower()] = conn.execute("INSERT INTO apps(name,emoji,position,active,image) VALUES(?,?,?,?,?)", (brand, "", pos, 1, "")).lastrowid
                        pos += 1
                        keys.append((aid, [_words(brand).strip()] + [_words(t).strip() for t in dict(EXTRA_BRANDS)[brand]]))
                    break
        if aid:
            conn.execute("UPDATE products SET app_id=? WHERE id=?", (aid, p["id"]))
            n += 1
    return n


APPS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "web", "assets", "apps")


def seed_apps(conn, upload_dir):
    """Add the ready-made app list (name + logo from web/assets/apps) to the Apps table. Existing apps are kept; a missing logo is filled in."""
    import json, shutil
    with open(os.path.join(APPS_DIR, "apps.json"), encoding="utf-8") as f:
        apps = json.load(f)
    os.makedirs(upload_dir, exist_ok=True)
    have = {r["name"].lower(): r for r in conn.execute("SELECT id,name,image FROM apps").fetchall()}
    pos = (conn.execute("SELECT COALESCE(MAX(position),0) AS p FROM apps").fetchone()["p"] or 0) + 1
    added = updated = 0
    for a in apps:
        src = os.path.join(APPS_DIR, a["slug"] + ".png")
        if not os.path.isfile(src):
            continue
        fn = "app-%s.png" % a["slug"]
        shutil.copyfile(src, os.path.join(upload_dir, fn))
        url = "/uploads/" + fn
        row = have.get(a["name"].lower())
        if row:
            if not row["image"]:
                conn.execute("UPDATE apps SET image=? WHERE id=?", (url, row["id"]))
                updated += 1
        else:
            conn.execute("INSERT INTO apps(name,emoji,position,active,image) VALUES(?,?,?,?,?)", (a["name"], a.get("emoji", ""), pos, 1, url))
            pos += 1
            added += 1
    return added, updated


# ---------------------------------------------------------------- orders
def _find_coupon(conn, code, user_id):
    code = (code or "").strip().upper()
    if not code:
        return None
    c = conn.execute("SELECT * FROM coupons WHERE code=? AND active=1", (code,)).fetchone()
    if not c or c["uses"] >= c["max_uses"]:
        raise ApiError(400, "This coupon is invalid or has already been used up")
    if conn.execute("SELECT 1 FROM coupon_uses WHERE coupon_id=? AND user_id=?", (c["id"], user_id)).fetchone():
        raise ApiError(400, "You have already used this coupon")
    return c


def check_coupon(conn, user_id, code):
    c = _find_coupon(conn, code, user_id)
    return c["percent"] if c else 0


def _close_if_sold_out(conn, product_id):
    p = conn.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone()
    if not p["quick_drop"]:
        return
    for v in conn.execute("SELECT id FROM variations WHERE product_id=? AND active=1", (product_id,)):
        if available(conn, v["id"], p["mode"]) > 0:
            return
    conn.execute("UPDATE products SET active=0 WHERE id=?", (product_id,))


def _deliver_items(conn, variation_id, qty, order_id):
    rows = conn.execute("SELECT id,content FROM inventory WHERE variation_id=? AND status='available' ORDER BY id LIMIT ?",
                        (variation_id, qty)).fetchall()
    if len(rows) < qty:
        return None
    for r in rows:
        conn.execute("UPDATE inventory SET status='sold', order_id=? WHERE id=?", (order_id, r["id"]))
    return "\n".join(r["content"] for r in rows)


def buy(conn, user_id, variation_id, qty, coupon_code="", email="", phone="", password="", note=""):
    try:
        qty = int(qty)
        variation_id = int(variation_id)
    except (TypeError, ValueError):
        raise ApiError(400, "Invalid request")
    with tx(conn):
        u = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if not u or u["blocked"]:
            raise ApiError(403, "This account has been blocked")
        v = conn.execute(
            "SELECT v.*, p.name pname, p.mode, p.active pa, p.id pid, p.owner_id powner, c.active ca FROM variations v "
            "JOIN products p ON p.id=v.product_id JOIN categories c ON c.id=p.category_id WHERE v.id=?",
            (variation_id,)).fetchone()
        if not v or not (v["active"] and v["pa"] and v["ca"]):
            raise ApiError(404, "This plan is not available")
        if qty < v["min_qty"] or qty > v["max_qty"]:
            raise ApiError(400, "Choose a quantity between %d and %d" % (v["min_qty"], v["max_qty"]))
        si = conn.execute("SELECT si.supplier_id, si.external_id, si.needs_email, si.cost FROM supplier_items si "
                          "JOIN suppliers s ON s.id=si.supplier_id WHERE si.variation_id=? AND s.active=1 AND s.kind IN ('prodseller','buyer')",
                          (variation_id,)).fetchone() if v["mode"] == "manual" else None
        # admin-set "collect" on the plan itself (works for any product: auto, manual, supplier-linked or self-made)
        fields = collect_fields(v, bool(si and si["needs_email"]))
        emails = ""
        buyer_info = ""
        if fields:
            if qty != 1:
                raise ApiError(400, "This product can only be ordered one at a time")
            lines = []
            if "email" in fields:
                emails = " ".join(str(email or "").split()).lower()
                if not EMAIL_RE.match(emails) or "," in emails:
                    raise ApiError(400, "Enter the email address that should receive this subscription")
                lines.append("Email: %s" % emails)
            if "password" in fields:
                pw = str(password or "")
                if not pw or len(pw) > 200:
                    raise ApiError(400, "Enter the account password for this subscription")
                lines.append("Password: %s" % pw)
            if "phone" in fields:
                ph = re.sub(r"\s+", "", str(phone or ""))
                if not PHONE_RE.match(ph):
                    raise ApiError(400, "Enter the phone number that should receive this subscription")
                lines.append("Phone: %s" % ph)
            if "note" in fields:
                nt = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(note or "")).strip()
                if not nt:
                    raise ApiError(400, "Please fill in the details we asked for")
                if len(nt) > NOTE_MAX:
                    raise ApiError(400, "Details are too long (max %d characters, about 200 words)" % NOTE_MAX)
                lines.append("Details: %s" % nt)
            buyer_info = "\n".join(lines)
        stock = available(conn, variation_id, v["mode"])
        preorder = 0
        if v["mode"] == "auto":
            if stock == 0:
                preorder = 1
            elif stock < qty:
                raise ApiError(409, "Only %d available" % stock)
        elif stock < qty:
            raise ApiError(409, "Not enough stock (%d left)" % stock)
        gross = v["price"] * qty
        coupon = _find_coupon(conn, coupon_code, user_id)
        discount = gross * coupon["percent"] // 100 if coupon else 0
        total = gross - discount
        if u["balance"] < total:
            raise ApiError(402, "Insufficient wallet balance. Please top up first")
        owner = earn = 0
        if v["powner"]:  # a reseller's own product: remember who earns and how much (the cut can change later, past sales keep their share)
            ow = conn.execute("SELECT is_support, reseller_cut FROM users WHERE id=?", (v["powner"],)).fetchone()
            if ow and ow["is_support"]:
                owner, earn = v["powner"], total * (100 - min(100, max(0, ow["reseller_cut"]))) // 100
        t = now()
        status = "pending" if preorder else ("completed" if v["mode"] == "auto" else "processing")
        cur = conn.execute(
            "INSERT INTO orders(user_id,variation_id,product_name,plan_name,mode,qty,unit_price,discount,total,coupon_code,"
            "preorder,status,buyer_info,created_at,updated_at,owner_id,owner_earn) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (user_id, variation_id, v["pname"], v["name"], v["mode"], qty, v["price"], discount, total,
             coupon["code"] if coupon else "", preorder, status, buyer_info, t, t, owner, earn))
        oid = cur.lastrowid
        credit(conn, user_id, -total, "order", oid)
        if coupon:
            conn.execute("UPDATE coupons SET uses=uses+1 WHERE id=?", (coupon["id"],))
            conn.execute("INSERT INTO coupon_uses(coupon_id,user_id,order_id) VALUES(?,?,?)", (coupon["id"], user_id, oid))
        if v["mode"] == "auto" and not preorder:
            text = _deliver_items(conn, variation_id, qty, oid)
            conn.execute("UPDATE orders SET delivery_text=? WHERE id=?", (text, oid))
        elif v["mode"] == "manual":
            conn.execute("UPDATE variations SET stock=stock-? WHERE id=?", (qty, variation_id))
        if si:  # forwarded to the supplier by fulfil.py; same transaction, so a paid order is never left unqueued
            cost = si["cost"] * qty
            held = "Supplier cost $%.2f is above your selling price. Review it, then press Retry." % (cost / 100) if cost > gross else ""
            conn.execute("INSERT INTO supplier_orders(order_id,supplier_id,product_ext,emails,status,error,cost,created_at,updated_at) "
                         "VALUES(?,?,?,?,?,?,?,?,?)", (oid, si["supplier_id"], si["external_id"], emails,
                                                       "attention" if held else "queued", held, cost, t, t))
            audit(conn, None, "supplier_order", "order #%d queued for supplier (est. cost $%.2f)" % (oid, cost / 100))
        _close_if_sold_out(conn, v["pid"])
        return oid


def fulfil_preorders(conn, variation_id):
    """Inventory aane par pending pre-orders (purane pehle) apne aap deliver. tx ke andar call karo."""
    done = 0
    for o in conn.execute("SELECT * FROM orders WHERE variation_id=? AND preorder=1 AND status='pending' ORDER BY id",
                          (variation_id,)).fetchall():
        text = _deliver_items(conn, variation_id, o["qty"], o["id"])
        if text is None:
            break
        conn.execute("UPDATE orders SET status='completed', delivery_text=?, updated_at=? WHERE id=?", (text, now(), o["id"]))
        notify_user(conn, o["user_id"], "✅ Order %s is ready" % public_ref(conn, o["id"]), "Open My orders to see your delivery.", "account.html#orders")
        done += 1
    return done


def add_inventory(conn, variation_id, lines):
    lines = [l.strip() for l in lines if l and l.strip()]
    with tx(conn):
        v = conn.execute("SELECT v.id, p.mode, p.id pid FROM variations v JOIN products p ON p.id=v.product_id WHERE v.id=?",
                         (variation_id,)).fetchone()
        if not v:
            raise ApiError(404, "Plan not found")
        if v["mode"] != "auto":
            raise ApiError(400, "Inventory is only for AUTO plans. For manual plans, edit the stock number")
        have = {r["content"] for r in conn.execute("SELECT content FROM inventory WHERE variation_id=?", (variation_id,))}
        added = skipped = 0
        for l in lines:
            if l in have:
                skipped += 1
                continue
            have.add(l)
            conn.execute("INSERT INTO inventory(variation_id,content,created_at) VALUES(?,?,?)", (variation_id, l, now()))
            added += 1
        fulfilled = fulfil_preorders(conn, variation_id)
        return {"added": added, "skipped_duplicates": skipped, "preorders_fulfilled": fulfilled}


def deliver_manual(conn, order_id, text):
    text = (text or "").strip()
    if not text:
        raise ApiError(400, "Enter the delivery details")
    with tx(conn):
        o = conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
        if not o or o["status"] != "processing":
            raise ApiError(409, "Only orders in 'processing' can be delivered")
        conn.execute("UPDATE orders SET status='completed', delivery_text=?, updated_at=? WHERE id=?", (text, now(), order_id))
        notify_user(conn, o["user_id"], "✅ Order %s is ready" % public_ref(conn, order_id), "Open My orders to see your delivery.", "account.html#orders")
        conn.execute("UPDATE supplier_orders SET status='delivered', error='Delivered manually by an admin', updated_at=? WHERE order_id=? AND status IN ('queued','attention')",
                     (now(), order_id))


def refund_order(conn, order_id):
    with tx(conn):
        o = conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
        if not o or o["status"] in ("refunded", "cancelled"):
            raise ApiError(409, "This order cannot be refunded")
        if o["status"] in ("pending", "processing") and o["mode"] == "manual":
            conn.execute("UPDATE variations SET stock=stock+? WHERE id=?", (o["qty"], o["variation_id"]))
        credit(conn, o["user_id"], o["total"], "refund", order_id)
        conn.execute("UPDATE orders SET status='refunded', updated_at=? WHERE id=?", (now(), order_id))
        # never forward a refunded order to the supplier later
        conn.execute("UPDATE supplier_orders SET status='failed', error='Order refunded', updated_at=? WHERE order_id=? AND status IN ('queued','attention')",
                     (now(), order_id))


# ---------------------------------------------------------------- deposits
def _reward_referrer(conn, user_id):
    u = conn.execute("SELECT referred_by, ref_rewarded FROM users WHERE id=?", (user_id,)).fetchone()
    if u and u["referred_by"] and not u["ref_rewarded"]:
        reward = to_cents(get_settings(conn).get("referral_reward", "0"))
        conn.execute("UPDATE users SET ref_rewarded=1 WHERE id=?", (user_id,))
        if reward > 0:
            credit(conn, u["referred_by"], reward, "referral", user_id)


def _check_limits(settings, cents):
    lo, hi = to_cents(settings["min_deposit"]), to_cents(settings["max_deposit"])
    if cents < lo or cents > hi:
        raise ApiError(400, "Deposit must be between $%s and $%s" % (settings["min_deposit"], settings["max_deposit"]))


INTENT_TTL = 2 * 3600


def create_crypto_intent(conn, user_id, amount):
    """User ko unique exact USDT amount deta hai, taaki tx hash sirf usi se match ho (doosra user claim na kar sake)."""
    settings = get_settings(conn)
    if "usdt_bep20" not in settings["methods_enabled"].split(","):
        raise ApiError(400, "USDT payments are currently unavailable")
    base = to_cents(amount)
    _check_limits(settings, base)
    with tx(conn):
        t = now()
        conn.execute("UPDATE crypto_intents SET used=2 WHERE used=0 AND expires_at<?", (t,))
        ks = list(range(1, 100))
        secrets.SystemRandom().shuffle(ks)
        for k in ks:
            exp = base * 100 + k
            if not conn.execute("SELECT 1 FROM crypto_intents WHERE expected=? AND used=0", (exp,)).fetchone():
                conn.execute("INSERT INTO crypto_intents(user_id,expected,created_at,expires_at) VALUES(?,?,?,?)",
                             (user_id, exp, t, t + INTENT_TTL))
                return {"expected": "%d.%04d" % (exp // 10000, exp % 10000), "expires_in_minutes": INTENT_TTL // 60}
        raise ApiError(503, "The service is busy. Please try again shortly")


def _rate(settings):
    try:
        r = Decimal(settings.get("usd_inr_rate") or "100")
        return r if r > 0 else Decimal(100)
    except InvalidOperation:
        return Decimal(100)


def inr_to_cents(settings, inr):
    """Rupees the user typed -> wallet cents (USD). Rounds down, so the rupees paid always cover the credit."""
    try:
        d = Decimal(str(inr).strip())
    except (InvalidOperation, ValueError):
        raise ApiError(400, "Invalid amount")
    if not d.is_finite() or d <= 0:
        raise ApiError(400, "Invalid amount")
    paise = int((d * 100).to_integral_value(rounding=ROUND_DOWN))
    cents = int((Decimal(paise) / _rate(settings)).to_integral_value(rounding=ROUND_DOWN))
    return paise, cents


def _check_limits_inr(settings, cents):
    lo, hi = to_cents(settings["min_deposit"]), to_cents(settings["max_deposit"])
    if cents < lo or cents > hi:
        r = _rate(settings)
        raise ApiError(400, "Deposit must be between \u20b9%d and \u20b9%d" % (int((Decimal(lo) * r / 100).to_integral_value(rounding=ROUND_CEILING)), int((Decimal(hi) * r / 100).to_integral_value(rounding=ROUND_DOWN))))


def create_deposit(conn, user_id, method, amount, reference, rpc=payments.rpc_call, amount_inr=None):
    settings = get_settings(conn)
    if method not in settings["methods_enabled"].split(","):
        raise ApiError(400, "This payment method is currently unavailable")
    ref = payments.validate_reference(method, reference)
    if conn.execute("SELECT 1 FROM deposits WHERE method=? AND reference=? AND status IN ('pending','approved')",
                    (method, ref)).fetchone():
        raise ApiError(409, "This reference has already been submitted")
    units = None
    if method == "usdt_bep20":
        usdt = payments.verify_usdt_bep20(ref, settings, rpc)
        scaled = usdt * 10000
        if scaled != scaled.to_integral_value():
            raise ApiError(400, "The amount does not match exactly. You must send the exact amount shown; please contact support")
        units = int(scaled)
        cents = units // 100
        _check_limits_min_only(settings, cents)
        status = "approved"
    elif method == "upi" and amount_inr not in (None, ""):
        _, cents = inr_to_cents(settings, amount_inr)
        _check_limits_inr(settings, cents)
        status = "pending"
    else:
        cents = to_cents(amount)
        _check_limits(settings, cents)
        status = "pending"
    with tx(conn):
        if units is not None:
            it = conn.execute("SELECT id FROM crypto_intents WHERE user_id=? AND expected=? AND used=0 AND expires_at>=?",
                              (user_id, units, now())).fetchone()
            if not it:
                raise ApiError(409, "This payment does not match any of your active top-up requests. "
                                    "Create a USDT top-up request first and send the exact amount shown; "
                                    "if you made a mistake, please contact support")
            conn.execute("UPDATE crypto_intents SET used=1 WHERE id=?", (it["id"],))
        if conn.execute("SELECT 1 FROM deposits WHERE method=? AND reference=? AND status IN ('pending','approved')",
                        (method, ref)).fetchone():
            raise ApiError(409, "This reference has already been submitted")
        t = now()
        cur = conn.execute("INSERT INTO deposits(user_id,method,amount,reference,status,created_at,decided_at) VALUES(?,?,?,?,?,?,?)",
                           (user_id, method, cents, ref, status, t, t if status == "approved" else None))
        if status == "approved":
            credit(conn, user_id, cents, "deposit", cur.lastrowid)
            _reward_referrer(conn, user_id)
        return {"id": cur.lastrowid, "status": status, "amount": cents / 100}


def _check_limits_min_only(settings, cents):
    if cents < to_cents(settings["min_deposit"]):
        raise ApiError(400, "The minimum deposit is $%s" % settings["min_deposit"])


def create_upi_intent(conn, user_id, amount, amount_inr=None):
    """'Pay exactly this amount' request: every open request gets its own paise (e.g. Rs 160.37), so the alert mail alone
    tells us who paid - no UTR needed (FamPay mails do not contain one)."""
    settings = get_settings(conn)
    if "upi" not in settings["methods_enabled"].split(","):
        raise ApiError(400, "This payment method is currently unavailable")
    if amount_inr not in (None, ""):
        base, cents = inr_to_cents(settings, amount_inr)             # the user typed rupees: that is what they pay (plus the unique paise)
        _check_limits_inr(settings, cents)
    else:
        cents = to_cents(amount)
        _check_limits(settings, cents)
        base = int((Decimal(cents) * _rate(settings)).to_integral_value())          # cents -> paise
    window = now() - 2 * 3600
    with tx(conn):
        if conn.execute("SELECT COUNT(*) n FROM deposits WHERE user_id=? AND method='upi' AND pay_paise>0 AND status='pending' AND created_at>?", (user_id, window)).fetchone()["n"] >= 3:
            raise ApiError(429, "You already have open payment requests. Pay one of them, or wait for it to expire")
        taken = {r["pay_paise"] for r in conn.execute("SELECT pay_paise FROM deposits WHERE method='upi' AND pay_paise>0 AND status='pending' AND created_at>?", (window,)).fetchall()}
        free = [k for k in range(1, 100) if base + k not in taken]
        if not free:
            raise ApiError(503, "Many payments are in progress for this amount. Please try again in a few minutes")
        k = secrets.choice(free)
        cur = conn.execute("INSERT INTO deposits(user_id,method,amount,reference,status,created_at,pay_paise) VALUES(?,?,?,?,'pending',?,?)",
                           (user_id, "upi", cents, "AUTO-" + secrets.token_hex(6), now(), base + k))
        return {"id": cur.lastrowid, "amount": cents / 100, "pay_inr": (base + k) / 100, "expires_in": 2 * 3600}


def decide_deposit(conn, deposit_id, action, note=""):
    if action not in ("approve", "reject"):
        raise ApiError(400, "Invalid action")
    with tx(conn):
        d = conn.execute("SELECT * FROM deposits WHERE id=?", (deposit_id,)).fetchone()
        if not d or d["status"] != "pending":
            raise ApiError(409, "This deposit is not pending")
        st = "approved" if action == "approve" else "rejected"
        conn.execute("UPDATE deposits SET status=?, note=?, decided_at=? WHERE id=?", (st, (note or "")[:200], now(), deposit_id))
        if st == "approved":
            credit(conn, d["user_id"], d["amount"], "deposit", deposit_id)
            _reward_referrer(conn, d["user_id"])


# ---------------------------------------------------------------- resellers (support staff who sell their own products)
def reseller_totals(conn, owner_ids=None):
    """Per reseller: sales and earnings (cents). Earnings count as confirmed only once the order is completed."""
    out = {}

    def row(uid):
        return out.setdefault(uid, {"products": 0, "sales": 0, "gross": 0, "confirmed": 0, "pending": 0, "refunded": 0, "paid": 0, "requested": 0})
    for r in conn.execute("SELECT owner_id, status, COUNT(*) n, COALESCE(SUM(total),0) gross, COALESCE(SUM(owner_earn),0) earn FROM orders WHERE owner_id<>0 GROUP BY owner_id, status").fetchall():
        d = row(r["owner_id"])
        if r["status"] == "completed":
            d["sales"] += r["n"]
            d["gross"] += r["gross"]
            d["confirmed"] += r["earn"]
        elif r["status"] in ("pending", "processing"):
            d["pending"] += r["earn"]
        else:
            d["refunded"] += r["earn"]
    for r in conn.execute("SELECT owner_id, status, COALESCE(SUM(amount),0) amt FROM payouts GROUP BY owner_id, status").fetchall():
        d = row(r["owner_id"])
        if r["status"] == "paid":
            d["paid"] += r["amt"]
        elif r["status"] == "requested":
            d["requested"] += r["amt"]
    for r in conn.execute("SELECT owner_id, COUNT(*) n FROM products WHERE owner_id<>0 GROUP BY owner_id").fetchall():
        row(r["owner_id"])["products"] = r["n"]
    for d in out.values():
        d["balance"] = d["confirmed"] - d["paid"] - d["requested"]   # what can still be requested
    return out


def reseller_total(conn, uid):
    return reseller_totals(conn).get(uid) or {"products": 0, "sales": 0, "gross": 0, "confirmed": 0, "pending": 0, "refunded": 0, "paid": 0, "requested": 0, "balance": 0}
