"""Telegram alert bot.

Owner (admin) and every support/reseller get a message on their own Telegram ID when something happens:
new order, deposit, payout request, new reseller product. The bot token is saved in the admin panel (never in code).
It also answers /start with the person's Telegram ID, so they can paste it into their panel.
A background thread long-polls Telegram and scans the database for news; nothing here can break an order or a payment.
"""
import json
import re
import sys
import threading
import time
import urllib.request

import db
import store

STATUS = {"at": 0, "state": "off", "bot": ""}
WAKE = threading.Event()
TOKEN_RE = re.compile(r"^\d{6,12}:[A-Za-z0-9_-]{30,60}$")
ID_RE = re.compile(r"^-?\d{5,15}$")


def api(token, method, data=None, timeout=15):
    body = json.dumps(data or {}).encode()
    req = urllib.request.Request("https://api.telegram.org/bot%s/%s" % (token, method), data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            out = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:  # Telegram answers 400/403 with a JSON reason
        try:
            out = json.loads(e.read().decode())
        except Exception:
            raise RuntimeError("Telegram HTTP %s" % e.code)
    if not out.get("ok"):
        raise RuntimeError(str(out.get("description") or "Telegram error")[:160])
    return out.get("result")


def owner_ids(s):
    return [x for x in re.split(r"[\s,]+", (s.get("tg_owner_id") or "").strip()) if ID_RE.match(x)]


def send(token, chat, text, call=api):
    call(token, "sendMessage", {"chat_id": chat, "text": text[:3800], "disable_web_page_preview": True})


def _get(conn, k, default=None):
    r = conn.execute("SELECT v FROM tg_state WHERE k=?", (k,)).fetchone()
    return r["v"] if r else default


def _put(conn, k, v):
    conn.execute("INSERT INTO tg_state(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))


def _done(conn, k):
    try:
        return set(json.loads(_get(conn, k, "[]")))
    except Exception:
        return set()


def _usd(c):
    return "$%.2f" % (c / 100)


def _buyer_has(info):
    names = [l.split(":", 1)[0] for l in (info or "").splitlines() if ":" in l]
    return ", ".join(n for n in names if n in ("Email", "Password", "Phone", "Details"))


def scan(conn, s, call=api):
    """Look for news since the last scan and message the right people. Returns how many messages were sent."""
    token = (s.get("tg_bot_token") or "").strip()
    if s.get("tg_enabled") != "1" or not token:
        return 0
    owners = owner_ids(s)
    staff = {str(u["id"]): u["tg_chat_id"] for u in conn.execute("SELECT id,tg_chat_id FROM users WHERE tg_chat_id<>'' AND is_support=1").fetchall()}
    t = int(time.time())
    first = _get(conn, "init") is None
    if first:  # start from "now": the history before switching alerts on is not sent
        for k, q in (("c_order", "orders"), ("c_prod", "products"), ("c_pay", "payouts")):
            _put(conn, k, conn.execute("SELECT COALESCE(MAX(id),0) m FROM %s" % q).fetchone()["m"])
        for k in ("d_ok", "d_new", "p_paid"):
            _put(conn, k, "[]")
        _put(conn, "init", 1)
    sent = 0
    out = []  # (chat ids, text)

    def to(ids, text):
        out.append((ids, text))

    c = int(_get(conn, "c_order", 0))
    for o in conn.execute("SELECT o.*, u.email buyer FROM orders o JOIN users u ON u.id=o.user_id WHERE o.id>? ORDER BY o.id LIMIT 40", (c,)).fetchall():
        c = o["id"]
        line = "#%d · %s · %s × %d · %s" % (o["id"], o["product_name"], o["plan_name"], o["qty"], _usd(o["total"]))
        extra = ""
        if o["status"] in ("processing", "pending"):
            extra = "\n⏳ Needs delivery" + ((" · buyer gave: " + _buyer_has(o["buyer_info"])) if o["buyer_info"] else "")
        to(owners, "🛒 New order\n%s\nBuyer: %s%s" % (line, o["buyer"], extra))
        if o["owner_id"] and staff.get(str(o["owner_id"])):
            rline = "%s · %s · %s × %d · %s" % (store.public_ref(conn, o["id"]), o["product_name"], o["plan_name"], o["qty"], _usd(o["total"]))
            to([staff[str(o["owner_id"])]], "🛒 New order on your product\n%s\nYou earn %s" % (rline, _usd(o["owner_earn"])))
    _put(conn, "c_order", c)

    done = _done(conn, "d_new")
    for d in conn.execute("SELECT d.*, u.email buyer FROM deposits d JOIN users u ON u.id=d.user_id WHERE d.status='pending' AND d.reference NOT LIKE 'AUTO-%' AND d.created_at>? ORDER BY d.id LIMIT 40", (t - 86400,)).fetchall():
        if d["id"] not in done:
            done.add(d["id"])
            if not first:
                to(owners, "💰 Deposit request to review\n#%d · %s · %s\nRef: %s\nUser: %s" % (d["id"], _usd(d["amount"]), d["method"], d["reference"], d["buyer"]))
    _put(conn, "d_new", json.dumps(sorted(done)[-300:]))

    done = _done(conn, "d_ok")
    for d in conn.execute("SELECT d.*, u.email buyer FROM deposits d JOIN users u ON u.id=d.user_id WHERE d.status='approved' AND d.decided_at>? ORDER BY d.id LIMIT 40", (t - 3600,)).fetchall():
        if d["id"] not in done:
            done.add(d["id"])
            if not first:
                to(owners, "✅ Deposit received\n#%d · %s · %s\nUser: %s" % (d["id"], _usd(d["amount"]), d["method"], d["buyer"]))
    _put(conn, "d_ok", json.dumps(sorted(done)[-300:]))

    c = int(_get(conn, "c_pay", 0))
    for p in conn.execute("SELECT p.*, u.email who FROM payouts p JOIN users u ON u.id=p.owner_id WHERE p.id>? ORDER BY p.id LIMIT 40", (c,)).fetchall():
        c = p["id"]
        to(owners, "🏦 Payout request\n%s · %s\nPay to: %s" % (p["who"], _usd(p["amount"]), p["note"]))
    _put(conn, "c_pay", c)
    done = _done(conn, "p_paid")
    for p in conn.execute("SELECT * FROM payouts WHERE status='paid' AND paid_at>? ORDER BY id LIMIT 40", (t - 3600,)).fetchall():
        if p["id"] not in done:
            done.add(p["id"])
            if not first and staff.get(str(p["owner_id"])):
                to([staff[str(p["owner_id"])]], "💸 Your payout of %s was marked paid" % _usd(p["amount"]))
    _put(conn, "p_paid", json.dumps(sorted(done)[-300:]))

    c = int(_get(conn, "c_prod", 0))
    for p in conn.execute("SELECT p.id,p.name,p.owner_id,u.email who FROM products p JOIN users u ON u.id=p.owner_id WHERE p.id>? AND p.owner_id<>0 ORDER BY p.id LIMIT 40", (c,)).fetchall():
        to(owners, "🆕 Reseller listed a product\n%s · %s" % (p["who"], p["name"]))
    _put(conn, "c_prod", conn.execute("SELECT COALESCE(MAX(id),0) m FROM products").fetchone()["m"])

    for ids, text in out:
        for chat in dict.fromkeys(ids):
            try:
                send(token, chat, text, call)
                sent += 1
            except Exception as e:
                print("telegram send: %s" % str(e)[:100], file=sys.stderr, flush=True)
    return sent


def answer_updates(conn, s, call=api, timeout=8):
    """Reply to /start and /id with the person's Telegram ID."""
    token = (s.get("tg_bot_token") or "").strip()
    off = int(_get(conn, "offset", 0))
    res = call(token, "getUpdates", {"offset": off, "timeout": timeout, "allowed_updates": ["message"]}, timeout + 10) or []
    for u in res:
        off = max(off, u["update_id"] + 1)
        m = u.get("message") or {}
        chat = m.get("chat") or {}
        if chat.get("type") == "private" and str(m.get("text", "")).startswith(("/start", "/id")):
            try:
                send(token, chat["id"], "Vault Store alerts\nYour Telegram ID: %s\n\nPaste this number in your panel (Admin → Settings → Telegram, or Profile → Telegram alerts)." % chat["id"], call)
            except Exception:
                pass
    _put(conn, "offset", off)
    return len(res)


def check(conn, s, call=api):
    """Used when the admin saves the settings: verify the token and message the owner IDs."""
    token = (s.get("tg_bot_token") or "").strip()
    if not token:
        return False, "Enter the bot token first"
    try:
        me = call(token, "getMe", {})
    except Exception as e:
        return False, "Bot token rejected: %s" % str(e)[:120]
    STATUS["bot"] = me.get("username", "")
    _put(conn, "bot", STATUS["bot"])
    ids = owner_ids(s)
    if not ids:
        return True, "Bot @%s is connected. Now send /start to it, copy your Telegram ID and paste it as Owner Telegram ID." % STATUS["bot"]
    bad = []
    for i in ids:
        try:
            send(token, i, "✅ Vault Store alerts are on. You will get new orders, deposits and payout requests here.", call)
        except Exception as e:
            bad.append("%s (%s)" % (i, str(e)[:60]))
    if bad:
        return False, "Bot @%s is fine, but could not message: %s. Open the bot and press Start first." % (STATUS["bot"], ", ".join(bad))
    return True, "Bot @%s connected. A test message was sent to your Telegram." % STATUS["bot"]


def _loop():
    conn = None
    while True:
        try:
            conn = conn or db.connect()
            s = db.get_settings(conn)
            if s.get("tg_enabled") == "1" and (s.get("tg_bot_token") or "").strip():
                try:
                    answer_updates(conn, s)
                    scan(conn, s)
                    STATUS.update(state="ok", at=int(time.time()))
                except Exception as e:
                    STATUS.update(state="error: %s" % str(e)[:100], at=int(time.time()))
                    print("telegram: %s" % str(e)[:120], file=sys.stderr, flush=True)
                    WAKE.wait(30)
                    WAKE.clear()
                continue
            STATUS["state"] = "off"
        except Exception as e:
            print("telegram loop: %s" % e, file=sys.stderr, flush=True)
            try:
                conn and conn.close()
            except Exception:
                pass
            conn = None
        WAKE.wait(15)
        WAKE.clear()


def start():
    threading.Thread(target=_loop, daemon=True, name="telegram").start()
