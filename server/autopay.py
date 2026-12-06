"""Automatic payment verification.

- UPI: bank / FamPay ke "credited" alert email (IMAP) se. Email se amount + 12-digit UTR nikalte hain.
- Binance ID: Binance Pay trade history API (read-only key) se incoming transfer.

Dono jagah user ka bataya hua amount kabhi nahi maana jata: amount hamesha email / API se aata hai.
Secrets admin panel (Settings) se, ya fallback ke taur par environment se (IMAP_*, BINANCE_API_*). Browser ko kabhi wapas nahi bheje jaate.
"""
import email
import datetime
import email.header
import email.policy
import email.utils
import hashlib
import hmac
import imaplib
import json
import os
import re
import sys
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from decimal import Decimal, InvalidOperation
from email.utils import parseaddr
from html import unescape

import store
from db import ApiError, connect, get_settings, tx

AMOUNT_RE = re.compile(r"(?:rs\.?|inr|₹)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)", re.I)
UTR_LABEL_RE = re.compile(r"(?:utr|rrn|ref(?:erence)?(?:\s*(?:no|number|id))?|upi\s*ref\w*)\D{0,12}(\d{10,12})\b", re.I)   # normal UPI: 12 digits; FamApp prints a 10-digit UTR
TWELVE_RE = re.compile(r"(?<!\d)(\d{12})(?!\d)")
CREDIT_RE = re.compile(r"credited|received|credit of|money in|deposited", re.I)
DEBIT_RE = re.compile(r"debited|sent to|paid to|withdrawn", re.I)

TXN_RE = re.compile(r"transaction\s*id\s*:?\s*([A-Za-z0-9_-]{8,40})", re.I)   # FamPay mails carry its own ID, not the 12-digit UTR

STABLE = {"USDT", "USDC", "BUSD", "FDUSD"}  # 1:1 USD maane jaate hain


# ------------------------------------------------------------------ parsing
def parse_alert(text):
    """Return (paise:int, utr:str) ya None agar ye saaf 'credit' alert nahi hai."""
    t = re.sub(r"\s+", " ", text or "")
    if not CREDIT_RE.search(t):
        return None
    if DEBIT_RE.search(t) and not re.search(r"credited", t, re.I):
        return None
    m = AMOUNT_RE.search(t)
    if not m:
        return None
    try:
        paise = int((Decimal(m.group(1).replace(",", "")) * 100).to_integral_value())
    except InvalidOperation:
        return None
    if paise <= 0:
        return None
    u = UTR_LABEL_RE.search(t)
    if u:
        utr = u.group(1)
    else:
        found = set(TWELVE_RE.findall(t))
        if len(found) > 1:  # more than one candidate: never guess
            return None
        if found:
            utr = found.pop()
        else:
            tm = TXN_RE.search(t)  # no UTR in the mail (FamPay): use the transaction ID it prints
            if not tm:
                return None
            utr = tm.group(1).upper()
    return paise, utr


BAL_RE = re.compile(r"(?:updated|available|closing|current|new)\s+(?:account\s+)?balance\s*(?:is|:|-)?\s*(?:rs\.?|inr|\u20b9)?\s*([\d,]+(?:\.\d{1,2})?)", re.I)


def parse_balance(text):
    """'Updated Balance: Rs 188.77' -> paise (what the bank / FamPay says is left after this alert)."""
    m = BAL_RE.search(re.sub(r"\s+", " ", text or ""))
    if not m:
        return None
    try:
        return int((Decimal(m.group(1).replace(",", "")) * 100).to_integral_value())
    except InvalidOperation:
        return None


def save_note(conn, key, value):
    """Small status values the admin panel shows (last UPI balance, Binance balance). Not editable settings."""
    with tx(conn):
        conn.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def _subject(msg):
    """Subjects with a rupee sign arrive as encoded words (=?UTF-8?...?=) or as Header objects; turn them into plain text."""
    try:
        return str(email.header.make_header(email.header.decode_header(str(msg.get("Subject", "")))))
    except Exception:
        return str(msg.get("Subject", ""))


def _mail_ts(msg):
    try:
        dt = email.utils.parsedate_to_datetime(str(msg.get("Date")))
        if dt.tzinfo is None:   # "-0000" means UTC; without this it would be read as the server's local time
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return int(dt.timestamp())
    except Exception:
        return int(time.time())


def _text_of(msg):
    parts, html = [], []
    for p in msg.walk():
        ct = p.get_content_type()
        if ct in ("text/plain", "text/html"):
            try:
                body = p.get_payload(decode=True).decode(p.get_content_charset() or "utf-8", "replace")
            except Exception:
                continue
            (parts if ct == "text/plain" else html).append(body)
    if parts:
        return "\n".join(parts)
    return unescape(re.sub(r"<[^>]+>", " ", "\n".join(html)))


def sender_ok(msg, allowed, require_dkim=True):
    name, addr = parseaddr(msg.get("From", ""))
    addr = addr.lower()
    allowed = [a.strip().lower() for a in (allowed or "").split(",") if a.strip()]
    if not addr or not allowed:
        return False
    if not any(addr == a or (a.startswith("@") and addr.endswith(a)) for a in allowed):
        return False
    if require_dkim:
        res = " ".join(msg.get_all("Authentication-Results", [])).lower()
        if "dkim=pass" not in res:
            return False
    return True


# ------------------------------------------------------------------ matching
def _rate(settings):
    try:
        return Decimal(settings.get("usd_inr_rate") or "100")
    except InvalidOperation:
        return Decimal(100)


def record_incoming(conn, source, ref, amount, currency=""):
    """Naya incoming payment save karo (duplicate ignore). True agar naya tha."""
    with tx(conn):
        if conn.execute("SELECT 1 FROM incoming WHERE source=? AND ref=?", (source, ref)).fetchone():
            return False
        conn.execute("INSERT INTO incoming(source,ref,amount,currency,created_at) VALUES(?,?,?,?,?)",
                     (source, ref, amount, currency, store.now()))
        return True


def match_incoming(conn, source, ref, alts=()):
    """Pending deposit se milao; amount kaafi ho to approve. True agar approve hua.
    `alts`: other IDs of the same payment (Binance shows an Order ID and a Transaction ID: the payer may type either)."""
    settings = get_settings(conn)
    method = "upi" if source == "upi" else "binance_id"
    inc = conn.execute("SELECT * FROM incoming WHERE source=? AND ref=?", (source, ref)).fetchone()
    if not inc or inc["deposit_id"]:
        return False
    ids = [x for x in (ref,) + tuple(alts) if x]
    d = conn.execute("SELECT * FROM deposits WHERE method=? AND status='pending' AND reference IN (%s) ORDER BY id LIMIT 1" % ",".join("?" * len(ids)),
                     (method,) + tuple(ids)).fetchone()
    if not d:
        return False
    if source == "upi":
        need = int((Decimal(d["amount"]) * _rate(settings)).to_integral_value())  # cents -> paise
    else:
        need = d["amount"]
    if inc["amount"] < need:
        return False  # kam paisa aaya: admin dekhega
    try:
        store.decide_deposit(conn, d["id"], "approve", "auto-verified (%s)" % source)
    except ApiError:
        return False  # kisi aur ne pehle decide kar diya
    with tx(conn):
        conn.execute("UPDATE incoming SET deposit_id=? WHERE id=?", (d["id"], inc["id"]))
    return True


INTENT_WINDOW = 2 * 3600


def expire_intents(conn):
    """Unpaid 'pay this exact amount' requests are closed after 2 hours so they do not pile up in the admin list."""
    if not conn.execute("SELECT 1 FROM deposits WHERE method='upi' AND pay_paise>0 AND status='pending' AND created_at<? LIMIT 1", (store.now() - INTENT_WINDOW,)).fetchone():
        return
    with tx(conn):
        conn.execute("UPDATE deposits SET status='rejected', note='expired: no payment received', decided_at=? WHERE method='upi' AND pay_paise>0 AND status='pending' AND created_at<?",
                     (store.now(), store.now() - INTENT_WINDOW))


def match_by_amount(conn, paise, when, source_ref):
    """A UPI alert with no usable reference: it belongs to the one open 'pay exactly this amount' request with that amount (every open request has its own amount)."""
    d = conn.execute("SELECT * FROM deposits WHERE method='upi' AND status='pending' AND pay_paise=? AND created_at<=? AND created_at>?",
                     (paise, when + 120, store.now() - INTENT_WINDOW)).fetchone()   # the mail must not be older than the request
    if not d:
        return False
    try:
        store.decide_deposit(conn, d["id"], "approve", "auto-verified (UPI exact amount)")
    except ApiError:
        return False
    with tx(conn):
        conn.execute("UPDATE incoming SET deposit_id=? WHERE source='upi' AND ref=? AND deposit_id IS NULL", (d["id"], source_ref))
    return True


def try_match_deposit(conn, method, ref):
    """Deposit submit hote hi try karo (email pehle aa chuki ho sakti hai)."""
    try:
        if match_incoming(conn, "upi" if method == "upi" else "binance_id", ref):
            return True
        if method != "upi":
            WAKE.set()   # the typed ID may be Binance's Order ID: the poller knows both IDs and settles it within seconds
        return False
    except Exception as e:  # submit kabhi fail na ho
        print("autopay match error: %s" % e, file=sys.stderr)
        return False


# ------------------------------------------------------------------ UPI (IMAP)
def clean_secret(v):
    """Remove spaces and invisible characters (zero-width, non-breaking space, control characters) that a phone keyboard or a copy
    from a web page adds. Visible characters, including symbols, are kept."""
    return "".join(ch for ch in str(v) if unicodedata.category(ch) not in ("Zs", "Zl", "Zp", "Cc", "Cf"))


def cfg(s, setting, env, default=""):
    """Admin-panel value first, server environment as fallback."""
    return (s.get(setting) or "").strip() or os.environ.get(env, default)


def poll_mail(conn, client_factory=None):
    s = get_settings(conn)
    if s.get("upi_auto") != "1":
        return 0
    host, user, pw = cfg(s, "imap_host", "IMAP_HOST"), cfg(s, "imap_user", "IMAP_USER"), cfg(s, "imap_pass", "IMAP_PASS")
    if not (host and user and pw):
        return 0
    box = (client_factory or (lambda: imaplib.IMAP4_SSL(host, int(os.environ.get("IMAP_PORT", "993")), timeout=30)))()
    n = 0
    try:
        box.login(user, pw)
        box.select("INBOX")
        typ, data = box.search(None, "UNSEEN")
        for num in (data[0].split() if typ == "OK" and data and data[0] else [])[:200]:
            typ, parts = box.fetch(num, "(BODY.PEEK[])")
            if typ != "OK" or not parts or not isinstance(parts[0], tuple):
                continue
            msg = email.message_from_bytes(parts[0][1], policy=email.policy.default)   # decodes encoded subjects (rupee sign) properly
            if sender_ok(msg, s.get("upi_alert_senders", ""), s.get("upi_require_dkim", "1") != "0"):
                full = _subject(msg) + "\n" + _text_of(msg)
                bal = parse_balance(full)
                if bal is not None:
                    save_note(conn, "x_upi_balance", "%d|%d" % (bal, int(time.time())))   # the newest trusted alert wins
                got = parse_alert(full)
                if got:
                    paise, utr = got
                    new = record_incoming(conn, "upi", utr, paise, "INR")
                    if match_incoming(conn, "upi", utr):
                        n += 1
                    elif new and match_by_amount(conn, paise, _mail_ts(msg), utr):
                        n += 1
            box.store(num, "+FLAGS", "\\Seen")
    finally:
        try:
            box.logout()
        except Exception:
            pass
    return n


# ------------------------------------------------------------------ Binance Pay history
def _binance_get(path, params, key, secret):
    params = dict(params, timestamp=int(time.time() * 1000), recvWindow=10000)
    q = urllib.parse.urlencode(params)
    sig = hmac.new(secret.encode(), q.encode(), hashlib.sha256).hexdigest()
    req = urllib.request.Request("https://api.binance.com%s?%s&signature=%s" % (path, q, sig),
                                 headers={"X-MBX-APIKEY": key})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode())


def _binance_by_amount(conn, cents, tid, ts):
    """Safety net for Binance: no ID match, so credit only when the case is unambiguous: exactly ONE open request for exactly this amount
    made within an hour of the payment, and exactly ONE unclaimed payment of this amount. Anything else stays for the admin."""
    inc = conn.execute("SELECT id,deposit_id FROM incoming WHERE source='binance_id' AND ref=?", (tid,)).fetchone()
    if not inc or inc["deposit_id"]:
        return False
    cands = conn.execute("SELECT id,created_at FROM deposits WHERE method='binance_id' AND status='pending' AND amount=? AND created_at BETWEEN ? AND ?",
                         (cents, ts - 3600, ts + 3600)).fetchall()
    if len(cands) != 1:
        return False
    rivals = conn.execute("SELECT COUNT(*) n FROM incoming WHERE source='binance_id' AND amount=? AND deposit_id IS NULL AND created_at>?",
                          (cents, cands[0]["created_at"] - 6 * 3600)).fetchone()["n"]
    if rivals != 1:
        return False
    try:
        store.decide_deposit(conn, cands[0]["id"], "approve", "auto-verified (Binance, amount + time)")
    except ApiError:
        return False
    with tx(conn):
        conn.execute("UPDATE incoming SET deposit_id=? WHERE id=?", (cands[0]["id"], inc["id"]))
    return True


SEEN = {"binance": 0}


def poll_binance(conn, call=_binance_get):
    s = get_settings(conn)
    key, secret = cfg(s, "binance_api_key", "BINANCE_API_KEY"), cfg(s, "binance_api_secret", "BINANCE_API_SECRET")
    if s.get("binance_auto") != "1" or not (key and secret):
        return 0
    out = call("/sapi/v1/pay/transactions", {"startTime": int((time.time() - 3 * 86400) * 1000), "limit": 100}, key, secret)
    if str(out.get("code")) != "000000":
        raise RuntimeError("Binance error: %s" % out.get("message"))
    n = 0
    SEEN["binance"] = len(out.get("data") or [])
    for t in out.get("data") or []:
        if t.get("orderType") not in ("C2C", "C2C_HOLDING", "PAY"):
            continue
        cur = str(t.get("currency", "")).upper()
        try:
            amt = Decimal(str(t.get("amount")))
        except InvalidOperation:
            continue
        tid, oid = str(t.get("transactionId") or ""), str(t.get("orderId") or "")
        tid = tid or oid
        if amt <= 0 or cur not in STABLE or not tid:
            continue  # sirf incoming stablecoin; baaki (BNB etc.) admin manual
        cents = int((amt * 100).to_integral_value(rounding="ROUND_DOWN"))
        record_incoming(conn, "binance_id", tid, cents, cur)
        if match_incoming(conn, "binance_id", tid, (oid,)):   # the payer may have typed either the Order ID or the Transaction ID
            n += 1
        elif _binance_by_amount(conn, cents, tid, int(t.get("transactionTime") or 0) // 1000 or int(time.time())):
            n += 1   # ID did not match (typed wrongly / Binance shows another number) but exactly one request fits this payment
    return n


# ------------------------------------------------------------------ quick connection tests (used right after the admin saves credentials)
def friendly_mail_error(e):
    msg = str(e)
    if "AUTHENTICATIONFAILED" in msg.upper() or "invalid credentials" in msg.lower():
        return ("Gmail refused the login. Check: (1) 2-Step Verification is ON for this Gmail, (2) the App Password was created while signed in to THIS "
                "Gmail (not another Google account on the phone), (3) IMAP is ON in Gmail settings, (4) re-type the new password and save")
    return msg[:140]


def test_mail(conn):
    s = get_settings(conn)
    host, user, pw = cfg(s, "imap_host", "IMAP_HOST"), cfg(s, "imap_user", "IMAP_USER"), cfg(s, "imap_pass", "IMAP_PASS")
    if not (host and user and pw):
        return False, "Email or password missing"
    try:
        box = imaplib.IMAP4_SSL(host, int(os.environ.get("IMAP_PORT", "993")), timeout=20)
        try:
            box.login(user, pw)
        finally:
            try:
                box.logout()
            except Exception:
                pass
        return True, "Email connected"
    except Exception as e:
        msg = friendly_mail_error(e)
        if "AUTHENTICATIONFAILED" in str(e).upper() or "invalid credentials" in str(e).lower():
            msg += " (the saved password has %d characters%s; a Gmail app password has exactly 16 letters)" % (len(pw), "" if pw.isascii() else " and unusual symbols")
        return False, msg


def test_binance(conn, call=_binance_get):
    s = get_settings(conn)
    key, secret = cfg(s, "binance_api_key", "BINANCE_API_KEY"), cfg(s, "binance_api_secret", "BINANCE_API_SECRET")
    if not (key and secret):
        return False, "API key or secret missing"
    try:
        out = call("/sapi/v1/pay/transactions", {"limit": 1}, key, secret)
        if str(out.get("code")) != "000000":
            return False, "Binance: %s" % str(out.get("message"))[:120]
    except Exception as e:
        return False, "Binance: %s" % str(e)[:120]
    note = ""
    try:  # balance is a bonus: it needs the "Enable Reading" permission on spot, so a failure here is not a failed connection
        acc = call("/api/v3/account", {}, key, secret)
        for b in acc.get("balances") or []:
            if b.get("asset") in ("USDT", "USDC", "FDUSD"):
                tot = Decimal(str(b.get("free", "0"))) + Decimal(str(b.get("locked", "0")))
                if tot > 0:
                    note += " %s %s" % (b["asset"], tot.quantize(Decimal("0.01")))
        note = note.strip() or "0.00"
        save_note(conn, "x_binance_balance", "%s|%d" % (note, int(time.time())))
    except Exception:
        pass
    return True, "Binance connected" + ((" · Spot balance: " + note) if note else "")


# ------------------------------------------------------------------ background
STATUS = {"mail": "", "binance": "", "at": 0}
WAKE = threading.Event()   # set to poll immediately (right after credentials are saved)


def _loop():
    conn = None
    while True:
        try:
            conn = conn or connect()
            for name, fn in (("mail", poll_mail), ("binance", poll_binance)):
                try:
                    STATUS[name] = "ok (%d)" % fn(conn) + ((", Binance returned %d payments" % SEEN["binance"]) if name == "binance" else "")
                except Exception as e:
                    STATUS[name] = "error: %s" % (friendly_mail_error(e) if name == "mail" else str(e)[:120])
                    print("autopay %s: %s" % (name, e), file=sys.stderr, flush=True)
            try:
                expire_intents(conn)
            except Exception as e:
                print("autopay expire: %s" % e, file=sys.stderr, flush=True)
            STATUS["at"] = int(time.time())
        except Exception as e:
            print("autopay loop: %s" % e, file=sys.stderr, flush=True)
            try:
                conn and conn.close()
            except Exception:
                pass
            conn = None
        WAKE.wait(int(os.environ.get("AUTOPAY_INTERVAL", "30")))
        WAKE.clear()


def start():
    threading.Thread(target=_loop, daemon=True, name="autopay").start()
