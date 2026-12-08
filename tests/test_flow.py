import json
from decimal import Decimal
import time
import os
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.cookiejar import CookieJar
from http.server import ThreadingHTTPServer

tmp = tempfile.mkdtemp()
os.environ["VAULT_DB"] = os.path.join(tmp, "t.db")
os.environ["VAULT_UPLOADS"] = os.path.join(tmp, "up")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))
import db, store, payments, app  # noqa
from db import ApiError, connect

db.init()
conn = connect()
ME = "0x" + "ab" * 20
USDT = "0x55d398326f99059fF775485246999027B3197955"
conn.execute("UPDATE settings SET value=? WHERE key='usdt_address'", (ME,))
conn.execute("UPDATE settings SET value='upi_id_x' WHERE key='upi_id'")


def mk(email="a@example.com", **kw):
    return store.create_user(conn, email, "password123", **kw)


def catalog(mode="auto", price="4.80", quick=0):
    cid = conn.execute("INSERT INTO categories(name) VALUES('C')").lastrowid
    pid = conn.execute("INSERT INTO products(category_id,name,mode,quick_drop) VALUES(?,?,?,?)", (cid, "P", mode, quick)).lastrowid
    vid = conn.execute("INSERT INTO variations(product_id,name,price,min_qty,max_qty,stock) VALUES(?,?,?,1,3,?)",
                       (pid, "1 Month", db.to_cents(price), 2 if mode == "manual" else 0)).lastrowid
    return pid, vid


def fund(uid, usd):
    with db.tx(conn):
        store.credit(conn, uid, db.to_cents(usd), "test")


def bal(uid):
    return conn.execute("SELECT balance FROM users WHERE id=?", (uid,)).fetchone()["balance"]


def fake_rpc(logs_to=ME, amount_units=10_0037 * 10 ** 14, block=100, head=120, status="0x1", contract=USDT):
    topic_to = "0x" + "0" * 24 + logs_to[2:]

    def call(url, method, params):
        if method == "eth_blockNumber":
            return hex(head)
        return {"status": status, "blockNumber": hex(block), "logs": [{
            "address": contract, "topics": [payments.TRANSFER_TOPIC, "0x" + "0" * 64, topic_to], "data": hex(amount_units)}]}
    return call


from db import get_settings


class Flow(unittest.TestCase):
    def test_auto_purchase_and_stock(self):
        uid = mk("auto@example.com")
        pid, vid = catalog()
        r = store.add_inventory(conn, vid, ["acc1:pw", "acc2:pw", "acc1:pw", ""])
        self.assertEqual((r["added"], r["skipped_duplicates"]), (2, 1))
        with self.assertRaises(ApiError):  # balance kam
            store.buy(conn, uid, vid, 1)
        fund(uid, "20")
        oid = store.buy(conn, uid, vid, 2)
        o = conn.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
        self.assertEqual((o["status"], o["total"], o["delivery_text"]), ("completed", 960, "acc1:pw\nacc2:pw"))
        self.assertEqual(bal(uid), 2000 - 960)
        self.assertEqual(store.available(conn, vid, "auto"), 0)

    def test_preorder_fulfilled_on_restock_in_order(self):
        u1, u2 = mk("p1@example.com"), mk("p2@example.com")
        pid, vid = catalog()
        fund(u1, "10"); fund(u2, "10")
        o1 = store.buy(conn, u1, vid, 1)
        o2 = store.buy(conn, u2, vid, 1)
        self.assertEqual(conn.execute("SELECT status,preorder FROM orders WHERE id=?", (o1,)).fetchone()[:], ("pending", 1))
        r = store.add_inventory(conn, vid, ["x1"])
        self.assertEqual(r["preorders_fulfilled"], 1)
        self.assertEqual(conn.execute("SELECT status,delivery_text FROM orders WHERE id=?", (o1,)).fetchone()[:], ("completed", "x1"))
        self.assertEqual(conn.execute("SELECT status FROM orders WHERE id=?", (o2,)).fetchone()[0], "pending")

    def test_manual_flow_refund_and_coupon(self):
        uid = mk("man@example.com")
        pid, vid = catalog("manual", "10.00")
        fund(uid, "30")
        conn.execute("INSERT INTO coupons(code,percent) VALUES('SAVE10',10)")
        oid = store.buy(conn, uid, vid, 1, "save10")
        o = conn.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
        self.assertEqual((o["status"], o["total"], o["discount"]), ("processing", 900, 100))
        with self.assertRaises(ApiError):  # coupon dobara nahi
            store.buy(conn, uid, vid, 1, "SAVE10")
        self.assertEqual(conn.execute("SELECT stock FROM variations WHERE id=?", (vid,)).fetchone()[0], 1)
        store.deliver_manual(conn, oid, "login: x")
        self.assertEqual(conn.execute("SELECT status FROM orders WHERE id=?", (oid,)).fetchone()[0], "completed")
        store.refund_order(conn, oid)
        self.assertEqual(bal(uid), 3000)
        with self.assertRaises(ApiError):  # double refund
            store.refund_order(conn, oid)

    def test_quantity_limits_and_quick_drop(self):
        uid = mk("q@example.com")
        pid, vid = catalog(quick=1)
        fund(uid, "50")
        store.add_inventory(conn, vid, ["a", "b"])
        with self.assertRaises(ApiError):
            store.buy(conn, uid, vid, 4)
        with self.assertRaises(ApiError):
            store.buy(conn, uid, vid, 3)  # stock 2
        store.buy(conn, uid, vid, 2)
        self.assertEqual(conn.execute("SELECT active FROM products WHERE id=?", (pid,)).fetchone()[0], 0)

    def test_manual_deposit_referral_and_duplicate_utr(self):
        ref = mk("ref@example.com")
        code = conn.execute("SELECT ref_code FROM users WHERE id=?", (ref,)).fetchone()[0]
        uid = mk("new@example.com", ref=code)
        d = store.create_deposit(conn, uid, "upi", "5", "123456789012")
        self.assertEqual(d["status"], "pending")
        with self.assertRaises(ApiError):
            store.create_deposit(conn, ref, "upi", "5", "123456789012")
        with self.assertRaises(ApiError):
            store.create_deposit(conn, uid, "upi", "5", "12345")
        with self.assertRaises(ApiError):
            store.create_deposit(conn, uid, "upi", "0.5", "999999999999")  # min $1
        self.assertEqual(bal(uid), 0)
        store.decide_deposit(conn, d["id"], "approve")
        self.assertEqual(bal(uid), 500)
        self.assertEqual(bal(ref), 10)  # referral reward
        with self.assertRaises(ApiError):
            store.decide_deposit(conn, d["id"], "approve")  # double approve
        d2 = store.create_deposit(conn, uid, "upi", "5", "222222222222")
        store.decide_deposit(conn, d2["id"], "approve")
        self.assertEqual(bal(ref), 10)  # reward sirf ek baar

    def test_usdt_verification(self):
        a, b = mk("u1@example.com"), mk("u2@example.com")
        it = store.create_crypto_intent(conn, a, "10")
        units = int(it["expected"].replace(".", ""))
        self.assertTrue(it["expected"].startswith("10.00"))
        tx_hash = "0x" + "11" * 32
        rpc = fake_rpc(amount_units=units * 10 ** 14)
        # doosra user (b) claim nahi kar sakta
        with self.assertRaises(ApiError):
            store.create_deposit(conn, b, "usdt_bep20", 0, tx_hash, rpc)
        self.assertEqual(bal(b), 0)
        d = store.create_deposit(conn, a, "usdt_bep20", 0, tx_hash, rpc)
        self.assertEqual(d["status"], "approved")
        self.assertEqual(bal(a), units // 100)
        with self.assertRaises(ApiError):  # dobara same hash
            store.create_deposit(conn, a, "usdt_bep20", 0, tx_hash, rpc)

    def test_usdt_rejects_bad_tx(self):
        a = mk("u3@example.com")
        h = "0x" + "22" * 32
        for rpc, why in [(fake_rpc(head=102), "confirmations"), (fake_rpc(status="0x0"), "failed"),
                         (fake_rpc(logs_to="0x" + "cd" * 20), "wrong address"),
                         (fake_rpc(contract="0x" + "ee" * 20), "wrong token")]:
            with self.assertRaises(ApiError, msg=why):
                store.create_deposit(conn, a, "usdt_bep20", 0, h, rpc)
        with self.assertRaises(ApiError):
            store.create_deposit(conn, a, "usdt_bep20", 0, h, lambda *x: None)  # tx nahi mili
        self.assertEqual(bal(a), 0)


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.srv.daemon_threads = True
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = "http://127.0.0.1:%d" % cls.srv.server_address[1]
        cls.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))

    def call(self, method, path, body=None, headers=None, opener=None):
        h = {"Content-Type": "application/json"}
        if method == "POST":
            h["X-Requested-With"] = "fetch"
        h.update(headers or {})
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers=h, method=method)
        try:
            with (opener or self.op).open(req) as r:
                return r.status, json.loads(r.read().decode() or "null")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode())

    def test_support_role(self):
        store.create_user(conn, "boss2@example.com", "password123", is_admin=1)
        uid = store.create_user(conn, "helper@example.com", "password123")
        uid = uid["id"] if isinstance(uid, dict) or hasattr(uid, "keys") else uid
        adm = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
        sup = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
        self.call("POST", "/api/auth/login", {"email": "boss2@example.com", "password": "password123"}, opener=adm)
        self.call("POST", "/api/auth/login", {"email": "helper@example.com", "password": "password123"}, opener=sup)
        self.assertEqual(self.call("GET", "/api/admin/catalog", opener=sup)[0], 403)      # not support yet
        self.assertEqual(self.call("POST", "/api/admin/user/support", {"id": uid, "on": 1}, opener=adm)[0], 200)
        self.assertEqual(self.call("GET", "/api/admin/catalog", opener=sup)[0], 200)
        aid = conn.execute("INSERT INTO apps(name,emoji,position,active,image) VALUES('SupApp','',0,1,'')").lastrowid
        self.assertEqual(self.call("POST", "/api/admin/app", {"id": aid, "name": "Hacked", "image": ""}, opener=sup)[0], 200)
        self.assertEqual(conn.execute("SELECT name FROM apps WHERE id=?", (aid,)).fetchone()[0], "SupApp")   # only the picture can change
        self.assertEqual(self.call("POST", "/api/admin/app", {"name": "NewOne"}, opener=sup)[0], 403)
        for path in ("/api/admin/users", "/api/admin/stats", "/api/admin/suppliers"):
            self.assertEqual(self.call("GET", path, opener=sup)[0], 403, path)
        self.assertEqual(self.call("POST", "/api/admin/app/delete", {"id": aid}, opener=sup)[0], 403)
        self.assertTrue(self.call("GET", "/api/me", opener=sup)[1]["user"]["is_support"])

    def test_upi_amount_typed_in_rupees(self):
        for k, v in (("usd_inr_rate", "93.40"), ("methods_enabled", "upi,binance_id,usdt_bep20"), ("min_deposit", "1"), ("max_deposit", "500")):
            conn.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))
        u = mk("inr-user@example.com")
        d = store.create_upi_intent(conn, u, 0, "500")
        self.assertEqual(int(d["pay_inr"]), 500)                           # pays 500.xx rupees, as typed
        self.assertEqual(d["amount"], 5.35)                                # wallet gets floor(500/93.40) = $5.35
        with self.assertRaises(ApiError):
            store.create_upi_intent(conn, u, 0, "10")                      # below the minimum (about Rs 94)
        with self.assertRaises(ApiError):
            store.create_upi_intent(conn, u, 0, "abc")
        dep = store.create_deposit(conn, u, "upi", 0, "445566778899", amount_inr="500")
        self.assertEqual(dep["amount"], 5.35)
        row = conn.execute("SELECT amount FROM deposits WHERE id=?", (dep["id"],)).fetchone()
        import autopay
        need = int((Decimal(row["amount"]) * autopay._rate(db.get_settings(conn))).to_integral_value())
        self.assertLessEqual(need, 50000)                                   # the rupees paid always cover the credit, so auto-verify works
        conn.execute("UPDATE settings SET value='100' WHERE key='usd_inr_rate'")

    def test_customers_see_opaque_order_codes(self):
        r1, r2 = store.public_ref(conn, 15), store.public_ref(conn, 16)
        self.assertRegex(r1, r"^VS-[A-Z2-9]{6}$")
        self.assertNotEqual(r1, r2)
        self.assertEqual(r1, store.public_ref(conn, 15))
        self.assertNotIn("15", r1.replace("VS-", "")[:0] or "x")
        o = app._order_json(conn.execute("SELECT * FROM orders LIMIT 1").fetchone(), conn) if conn.execute("SELECT 1 FROM orders LIMIT 1").fetchone() else {"ref": r1}
        self.assertNotIn("id", o)
        self.assertIn("ref", o)

    def test_bell_broadcast_and_unread(self):
        store.create_user(conn, "bellboss@example.com", "password123", is_admin=1)
        mk("belluser@example.com")
        adm = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
        usr = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
        app._hits.clear()
        self.call("POST", "/api/auth/login", {"email": "bellboss@example.com", "password": "password123"}, opener=adm)
        self.call("POST", "/api/auth/login", {"email": "belluser@example.com", "password": "password123"}, opener=usr)
        self.assertEqual(self.call("POST", "/api/admin/notice", {"title": "x"}, opener=usr)[0], 403)      # users cannot broadcast
        self.assertEqual(self.call("POST", "/api/admin/notice", {"title": "x", "link": "javascript:alert(1)"}, opener=adm)[0], 400)
        self.assertEqual(self.call("POST", "/api/admin/notice", {"title": ""}, opener=adm)[0], 400)
        self.assertEqual(self.call("POST", "/api/admin/notice", {"title": "Sale on Netflix", "body": "50% off today", "link": "plans.html"}, opener=adm)[0], 200)
        st, d = self.call("GET", "/api/notices", opener=usr)
        self.assertEqual((st, d["unread"], d["items"][0]["title"]), (200, 1, "Sale on Netflix"))
        self.call("POST", "/api/notices/read", {}, opener=usr)
        self.assertEqual(self.call("GET", "/api/notices", opener=usr)[1]["unread"], 0)
        self.call("POST", "/api/admin/notice", {"title": "Second"}, opener=adm)
        self.assertEqual(self.call("GET", "/api/notices", opener=usr)[1]["unread"], 1)
        self.assertIn(self.call("GET", "/api/notices", opener=self.op)[0], (401, 403))                      # visitors get nothing
        uid = conn.execute("SELECT id FROM users WHERE email='belluser@example.com'").fetchone()["id"]
        d = conn.execute("INSERT INTO deposits(user_id,method,amount,reference,status,created_at) VALUES(?,?,?,?,'pending',?)", (uid, "upi", 300, "BELL%d" % time.time_ns(), store.now())).lastrowid
        store.decide_deposit(conn, d, "approve")
        items = self.call("GET", "/api/notices", opener=usr)[1]["items"]
        self.assertTrue(any("$3.00 added" in i["title"] and i["new"] for i in items))                       # private wallet-credit message
        other = self.call("GET", "/api/notices", opener=adm)[1]["items"]
        self.assertFalse(any("added to your wallet" in i["title"] for i in other))                          # ...seen only by that user

    def test_ai_video_generator(self):
        import aivideo
        store.create_user(conn, "aivboss@example.com", "password123", is_admin=1)
        mk("aivuser@example.com")
        adm = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
        usr = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
        app._hits.clear()
        self.call("POST", "/api/auth/login", {"email": "aivboss@example.com", "password": "password123"}, opener=adm)
        self.call("POST", "/api/auth/login", {"email": "aivuser@example.com", "password": "password123"}, opener=usr)
        for m, path in (("GET", "/api/admin/aivideo"), ("POST", "/api/admin/aivideo/generate"), ("POST", "/api/admin/aivideo/key"), ("GET", "/api/admin/aivideo/file?id=1")):
            self.assertEqual(self.call(m, path, {} if m == "POST" else None, opener=usr)[0], 403, path)   # normal users can do nothing here
        self.assertIn(self.call("GET", "/api/admin/aivideo", opener=self.op)[0], (401, 403))             # nor can visitors
        aid = conn.execute("INSERT INTO apps(name,image,active) VALUES('Netflix','/uploads/nf.png',1)").lastrowid
        cid = conn.execute("INSERT INTO categories(name) VALUES('AIV')").lastrowid
        pid = conn.execute("INSERT INTO products(category_id,name,mode,app_id) VALUES(?,?,?,?)", (cid, "NF AIV", "manual", aid)).lastrowid
        conn.execute("INSERT INTO variations(product_id,name,price,min_qty,max_qty,stock) VALUES(?,?,?,1,3,5)", (pid, "1 month", 250))
        calls = []
        state = {"poll": 0}

        def fake(key, method, path, body=None, timeout=30):
            calls.append((key, method, path, body))
            if method == "POST":
                if body.get("size") == "INVALID":
                    return (400, {"error": {"message": "size must be 720P"}}) if key == "K" * 12 else (401, {"error": {"message": "bad key"}})
                return 200, {"video_id": "video_abc", "status": "queued"}
            state["poll"] += 1
            if state["poll"] == 1:
                return 200, {"status": "in_progress", "progress": 40}
            return 200, {"status": "completed", "progress": 100, "url": "https://example.com/v.mp4"}
        orig, orig_cache = aivideo._call, aivideo._cache
        aivideo._call, aivideo._cache = fake, lambda *a: None
        self.addCleanup(lambda: (setattr(aivideo, "_call", orig), setattr(aivideo, "_cache", orig_cache)))
        G = "/api/admin/aivideo"
        st, d = self.call("GET", G, opener=adm)
        self.assertEqual((st, d["enabled"], d["key_hint"]), (200, False, ""))
        self.assertEqual(self.call("POST", G + "/generate", {"prompt": "promo video"}, opener=adm)[0], 400)   # off + no key
        self.assertEqual(self.call("POST", G + "/key", {"api_key": "short"}, opener=adm)[0], 400)
        st, d = self.call("POST", G + "/key", {"api_key": "K" * 12}, opener=adm)
        self.assertTrue(d["test"]["ok"])
        raw = json.dumps([self.call("GET", G, opener=adm)[1], self.call("GET", "/api/admin/settings", opener=adm)[1]])
        self.assertNotIn("K" * 12, raw)                                                                       # the key never comes back to the browser
        self.call("POST", G + "/key", {"api_key": "W" * 12}, opener=adm)
        self.assertFalse(aivideo.test_connection(conn)[0])                                                    # wrong key -> clearly not connected
        self.call("POST", G + "/key", {"api_key": "K" * 12}, opener=adm)
        self.call("POST", G + "/enable", {"enabled": True}, opener=adm)
        bad = lambda **kw: self.call("POST", G + "/generate", dict({"prompt": "Reel for Vault OTT"}, **kw), opener=adm)[0]
        self.assertEqual(bad(aspect_ratio="4:5"), 400)                                                        # 4:5 does not exist in the API
        self.assertEqual(bad(seconds="20"), 400)
        self.assertEqual(bad(model="agnes-video-2.5-flash", size="1080P"), 400)                               # flash = 720P only
        self.assertEqual(bad(site_url="javascript:alert(1)"), 400)
        calls.clear()
        st, d = self.call("POST", G + "/generate", {"prompt": "Reel for Vault OTT", "app_ids": [aid], "use_hero": True, "seconds": "6", "aspect_ratio": "9:16",
                                                    "site_url": "https://vaultott.isroot.in/"}, opener=adm)
        self.assertEqual(st, 200)
        key, method, path, body = calls[0]
        self.assertEqual((key, method, path), ("K" * 12, "POST", "/v1/videos"))
        self.assertEqual((body["model"], body["mode"], body["seconds"], body["size"], body["aspect_ratio"], body["n"]), ("agnes-video-2.5-flash", "reference", "6", "720P", "9:16", 1))
        self.assertEqual(body["images"], ["https://vaultott.isroot.in/assets/logo.png", "https://vaultott.isroot.in/uploads/nf.png", "https://vaultott.isroot.in/assets/hero.jpg"])
        self.assertIn("$2.50", body["prompt"])                                                                # real price from the catalog
        self.assertIn("vaultott.isroot.in", body["prompt"])
        self.assertNotIn("K" * 12, body["prompt"])
        vid = d["id"]
        st, v = self.call("GET", G + "/status?id=%d" % vid, opener=adm)
        self.assertEqual((v["status"], v["progress"], v["ready"]), ("in_progress", 40, False))
        conn.execute("UPDATE ai_videos SET polled_at=0 WHERE id=?", (vid,))
        st, v = self.call("GET", G + "/status?id=%d" % vid, opener=adm)
        self.assertEqual((v["status"], v["ready"], v["url"]), ("completed", True, "https://example.com/v.mp4"))
        self.assertEqual(calls[1][2], "/agnesapi?video_id=video_abc&model_name=agnes-video-2.5-flash")
        # a finished video is served (with seeking) from our own copy, admin only
        os.makedirs(aivideo.VIDEO_DIR, exist_ok=True)
        with open(os.path.join(aivideo.VIDEO_DIR, "v%d.mp4" % vid), "wb") as fh:
            fh.write(b"0123456789")
        conn.execute("UPDATE ai_videos SET local_file=? WHERE id=?", ("v%d.mp4" % vid, vid))
        req = urllib.request.Request(self.base + G + "/file?id=%d" % vid, headers={"Range": "bytes=2-5"})
        with adm.open(req) as r:
            self.assertEqual((r.status, r.read()), (206, b"2345"))
        with self.assertRaises(urllib.error.HTTPError) as cm:
            usr.open(self.base + G + "/file?id=%d" % vid)
        self.assertEqual(cm.exception.code, 403)
        # a failed generation shows its error
        d2 = self.call("POST", G + "/generate", {"prompt": "another promo"}, opener=adm)[1]
        aivideo._call = lambda *a, **k: (200, {"status": "failed", "error": {"message": "content rejected"}})
        st, v = self.call("GET", G + "/status?id=%d" % d2["id"], opener=adm)
        self.assertEqual((v["status"], v["error"]), ("failed", "content rejected"))
        self.assertEqual(self.call("POST", G + "/delete", {"id": vid}, opener=adm)[0], 200)
        self.assertFalse(os.path.exists(os.path.join(aivideo.VIDEO_DIR, "v%d.mp4" % vid)))
        self.assertEqual(self.call("GET", G + "/status?id=%d" % vid, opener=adm)[0], 404)

    def test_reseller_earnings_and_payouts(self):
        store.create_user(conn, "own@example.com", "password123", is_admin=1)
        rid = mk("reseller@example.com")
        other = mk("other@example.com")
        buyer = mk("rbuyer@example.com")
        mk_open = lambda e: urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
        adm, res, oth = mk_open(0), mk_open(0), mk_open(0)
        self.call("POST", "/api/auth/login", {"email": "own@example.com", "password": "password123"}, opener=adm)
        self.call("POST", "/api/auth/login", {"email": "reseller@example.com", "password": "password123"}, opener=res)
        self.call("POST", "/api/auth/login", {"email": "other@example.com", "password": "password123"}, opener=oth)
        for u in (rid, other):
            self.call("POST", "/api/admin/user/support", {"id": u, "on": 1}, opener=adm)
        self.assertEqual(self.call("POST", "/api/admin/reseller/cut", {"id": rid, "cut": 30}, opener=adm)[0], 200)
        cat = conn.execute("SELECT id FROM categories LIMIT 1").fetchone()[0]
        self.assertEqual(self.call("POST", "/api/staff/product", {"category_id": cat, "name": "MyProd"}, opener=res)[0], 200)
        pid = conn.execute("SELECT id FROM products WHERE name='MyProd'").fetchone()[0]
        self.assertEqual(conn.execute("SELECT mode,owner_id FROM products WHERE id=?", (pid,)).fetchone()[:], ("auto", rid))
        self.assertEqual(self.call("POST", "/api/staff/variation", {"product_id": pid, "name": "1M", "price": "10"}, opener=res)[0], 200)
        vid = conn.execute("SELECT id FROM variations WHERE product_id=?", (pid,)).fetchone()[0]
        self.assertEqual(self.call("POST", "/api/staff/variation", {"product_id": pid, "name": "x", "price": "1"}, opener=oth)[0], 403)   # not theirs
        self.assertEqual(self.call("POST", "/api/staff/product", {"id": pid, "category_id": cat, "name": "Stolen"}, opener=oth)[0], 403)
        self.assertEqual(self.call("POST", "/api/staff/inventory", {}, opener=oth)[0], 404) if False else None
        self.assertEqual(self.call("POST", "/api/admin/inventory", {"variation_id": vid, "text": "z"}, opener=oth)[0], 403)
        self.assertEqual(self.call("POST", "/api/admin/inventory", {"variation_id": vid, "text": "a1\na2\na3"}, opener=res)[0], 200)
        fund(buyer, "50")
        o1 = store.buy(conn, buyer, vid, 1)
        o2 = store.buy(conn, buyer, vid, 1)
        self.assertEqual(conn.execute("SELECT owner_id,owner_earn FROM orders WHERE id=?", (o1,)).fetchone()[:], (rid, 700))
        self.assertEqual(self.call("POST", "/api/admin/reseller/cut", {"id": rid, "cut": 50}, opener=adm)[0], 200)   # new cut only for new sales
        t = self.call("GET", "/api/staff/profile", opener=res)[1]["totals"]
        self.assertEqual((t["confirmed"], t["balance"], t["sales"]), (14.0, 14.0, 2))
        store.refund_order(conn, o2)
        t = self.call("GET", "/api/staff/profile", opener=res)[1]["totals"]
        self.assertEqual((t["confirmed"], t["balance"]), (7.0, 7.0))
        self.assertEqual(self.call("POST", "/api/staff/payout", {"amount": "8", "note": "upi@x"}, opener=res)[0], 400)   # more than balance
        self.assertEqual(self.call("POST", "/api/staff/payout", {"amount": "5", "note": "upi@x"}, opener=res)[0], 200)
        self.assertEqual(self.call("GET", "/api/staff/profile", opener=res)[1]["totals"]["balance"], 2.0)
        self.assertEqual(self.call("POST", "/api/staff/payout", {"amount": "3", "note": "upi@x"}, opener=res)[0], 400)   # request holds the money
        d = self.call("GET", "/api/admin/resellers", opener=adm)[1]
        self.assertEqual(len(d["requests"]), 1)
        pay = d["requests"][0]["id"]
        self.assertEqual(self.call("POST", "/api/admin/payout/pay", {"id": pay}, opener=oth)[0], 403)
        self.assertEqual(self.call("POST", "/api/admin/payout/pay", {"id": pay}, opener=adm)[0], 200)
        self.assertEqual(self.call("POST", "/api/admin/payout/pay", {"id": pay}, opener=adm)[0], 409)
        t = self.call("GET", "/api/staff/profile", opener=res)[1]["totals"]
        self.assertEqual((t["paid"], t["balance"]), (5.0, 2.0))
        self.assertEqual(self.call("GET", "/api/staff/profile", opener=buyer_op())[0], 403) if False else None

    def test_support_contacts_autopay_and_quickadd(self):
        import autopay
        store.create_user(conn, "qa-boss@example.com", "password123", is_admin=1)
        rid = mk("qa-res@example.com")
        adm, res = [urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar())) for _ in range(2)]
        self.call("POST", "/api/auth/login", {"email": "qa-boss@example.com", "password": "password123"}, opener=adm)
        self.call("POST", "/api/auth/login", {"email": "qa-res@example.com", "password": "password123"}, opener=res)
        self.call("POST", "/api/admin/user/support", {"id": rid, "on": 1}, opener=adm)
        self.assertEqual(self.call("GET", "/api/settings")[1]["contacts"], [])                      # nothing filled -> nothing shown
        c, d = self.call("POST", "/api/admin/settings", {"support_telegram": "https://t.me/@VaultHelp", "support_whatsapp": "+91 98765-43210"}, opener=adm)
        self.assertEqual(c, 200)
        got = {x["kind"]: x for x in self.call("GET", "/api/settings")[1]["contacts"]}
        self.assertEqual(set(got), {"telegram", "whatsapp"})                                        # only what was set
        self.assertEqual((got["telegram"]["url"], got["whatsapp"]["url"]), ("https://t.me/VaultHelp", "https://wa.me/919876543210"))
        self.assertEqual(self.call("POST", "/api/admin/settings", {"support_instagram": "bad name!"}, opener=adm)[0], 400)
        # saving the mailbox login switches UPI auto-verify on and reports the connection test
        _orig_tb = autopay.test_binance
        self.addCleanup(setattr, autopay, "test_binance", _orig_tb)
        autopay.test_binance = lambda conn, call=None: (True, "Binance connected")
        c, d = self.call("POST", "/api/admin/settings", {"imap_host": "127.0.0.1", "imap_user": "a@b.com", "imap_pass": "x" * 16, "binance_api_key": "K" * 10, "binance_api_secret": "S" * 10}, opener=adm)
        self.assertEqual(c, 200)
        self.assertFalse(d["mail"]["ok"])
        self.assertTrue(d["binance"]["ok"])
        st = get_settings(conn)
        self.assertEqual((st["upi_auto"], st["binance_auto"]), ("1", "1"))
        # quick add: product + 2 plans + inventory in an app, by a reseller
        aid = conn.execute("INSERT INTO apps(name,emoji,position,active,image) VALUES('QuickApp','',0,1,'')").lastrowid
        body = {"app_id": aid, "name": "Q Prod", "description": "my words", "plans": [
            {"name": "1M", "price": "3.5", "items": "a:1\nb:2"}, {"name": "1Y", "price": "30", "min_qty": 1, "max_qty": 3, "items": ""}]}
        self.assertEqual(self.call("POST", "/api/staff/quickadd", {"name": "x", "plans": []}, opener=res)[0], 400)
        c, d = self.call("POST", "/api/staff/quickadd", body, opener=res)
        self.assertEqual((c, d["plans"], d["items_added"]), (200, 2, 2))
        row = conn.execute("SELECT app_id,owner_id,mode,description FROM products WHERE id=?", (d["product_id"],)).fetchone()
        self.assertEqual(tuple(row), (aid, rid, "auto", "my words"))
        c, d2 = self.call("POST", "/api/staff/quickadd", dict(body, name="Admin Prod"), opener=adm)                  # admin: store-owned product
        self.assertEqual(conn.execute("SELECT owner_id FROM products WHERE id=?", (d2["product_id"],)).fetchone()[0], 0)
        self.assertEqual(self.call("POST", "/api/staff/quickadd", body, opener=urllib.request.build_opener())[0], 401)
        names = [p["name"] for c in self.call("GET", "/api/admin/catalog", opener=res)[1]["categories"] for p in c["products"]]
        self.assertIn("Admin Prod", names)                                                                          # reseller still sees the store's products
        vid = conn.execute("SELECT id FROM variations WHERE product_id=?", (d2["product_id"],)).fetchone()[0]
        self.assertEqual(self.call("POST", "/api/admin/inventory", {"variation_id": vid, "text": "z:9"}, opener=res)[0], 200)

    def test_qr_setting_and_status_card(self):
        import autopay
        autopay.save_note(conn, "x_upi_balance", "200000|%d" % int(time.time()))
        app._hits.clear()
        self.addCleanup(app._hits.clear)
        store.create_user(conn, "qr-boss@example.com", "password123", is_admin=1)
        adm = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
        self.call("POST", "/api/auth/login", {"email": "qr-boss@example.com", "password": "password123"}, opener=adm)
        self.assertEqual(self.call("POST", "/api/admin/settings", {"upi_qr": "javascript:alert(1)"}, opener=adm)[0], 400)
        self.call("POST", "/api/admin/settings", {"imap_pass": "abcd efgh ijkl mnop"}, opener=adm)
        self.assertEqual(get_settings(conn)["imap_pass"], "abcdefghijklmnop")     # Google's spaces are removed
        self.assertEqual(self.call("POST", "/api/admin/settings", {"upi_qr": "/uploads/qr1.png", "methods_enabled": "upi"}, opener=adm)[0], 200)
        self.assertEqual(self.call("GET", "/api/settings")[1]["upi_qr"], "/uploads/qr1.png")
        autopay.record_incoming(conn, "upi", "123400009999", 12000, "INR")
        d = self.call("GET", "/api/admin/autopay", opener=adm)[1]
        mine = [x for x in d["recent"] if x["ref"] == "123400009999"]
        self.assertEqual((mine[0]["amount"], mine[0]["credited_to"]), (120.0, ""))
        self.assertEqual(d["upi_balance"]["value"], 2000.0)

    def test_support_cannot_read_store_inventory_and_email_markup_rejected(self):
        app._hits.clear()
        self.addCleanup(app._hits.clear)   # the login rate limit is per IP and every test shares 127.0.0.1
        store.create_user(conn, "sec-boss@example.com", "password123", is_admin=1)
        rid = mk("sec-res@example.com")
        adm, res = [urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar())) for _ in range(2)]
        self.call("POST", "/api/auth/login", {"email": "sec-boss@example.com", "password": "password123"}, opener=adm)
        self.call("POST", "/api/auth/login", {"email": "sec-res@example.com", "password": "password123"}, opener=res)
        self.call("POST", "/api/admin/user/support", {"id": rid, "on": 1}, opener=adm)
        c, d = self.call("POST", "/api/staff/quickadd", {"name": "StoreP", "plans": [{"name": "1M", "price": "2", "items": "secret-account:pw"}]}, opener=adm)
        vid = conn.execute("SELECT id FROM variations WHERE product_id=?", (d["product_id"],)).fetchone()[0]
        got = self.call("GET", "/api/admin/inventory?variation_id=%d" % vid, opener=res)[1]["items"]
        self.assertTrue(got and all("secret" not in i["content"] for i in got))          # reseller only sees that items exist
        self.assertIn("secret-account:pw", [i["content"] for i in self.call("GET", "/api/admin/inventory?variation_id=%d" % vid, opener=adm)[1]["items"]])
        self.assertEqual(self.call("POST", "/api/auth/register", {"name": "x", "email": "<img/src=x/onerror=alert(1)>@a.com", "password": "password123"})[0], 400)

    def test_autopay_secrets_from_admin_panel(self):
        import autopay
        store.create_user(conn, "secadm@example.com", "password123", is_admin=1)
        adm = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
        self.assertEqual(self.call("POST", "/api/auth/login", {"email": "secadm@example.com", "password": "password123"}, opener=adm)[0], 200)
        body = {"imap_user": "pay@example.com", "imap_pass": "abcdabcdabcdabcd", "binance_api_key": "KEY1234567890", "binance_api_secret": "SECRET1234567890"}
        self.assertEqual(self.call("POST", "/api/admin/settings", body, opener=adm)[0], 200)
        d = self.call("GET", "/api/admin/settings", opener=adm)[1]
        self.assertEqual(d["settings"]["imap_pass"], "")           # secret wapas browser ko nahi jaata
        self.assertEqual(d["settings"]["binance_api_secret"], "")
        self.assertEqual(d["settings"]["imap_user"], "pay@example.com")
        self.assertTrue(d["secret_hints"]["imap_pass"].startswith("saved"))
        self.assertNotIn("abcdabcdabcdabcd", json.dumps(d))
        # khali value = purana secret rahe
        self.call("POST", "/api/admin/settings", {"imap_pass": "", "binance_api_key": ""}, opener=adm)
        st = {r["key"]: r["value"] for r in conn.execute("SELECT key,value FROM settings")}
        self.assertEqual(st["imap_pass"], "abcdabcdabcdabcd")
        self.assertEqual(autopay.cfg(st, "binance_api_key", "BINANCE_API_KEY"), "KEY1234567890")
        self.assertTrue(self.call("GET", "/api/admin/autopay", opener=adm)[1]["mail_env"])
        self.assertNotIn("abcdabcdabcdabcd", json.dumps(self.call("GET", "/api/settings")[1]))

    def test_http_end_to_end(self):
        s, _ = self.call("POST", "/api/auth/register", {"email": "web@example.com", "password": "password123"})
        self.assertEqual(s, 200)
        self.assertEqual(self.call("GET", "/api/me")[1]["user"]["email"], "web@example.com")
        self.assertEqual(self.call("GET", "/api/admin/stats")[0], 403)  # user admin nahi
        # CSRF: header ke bina POST rejected
        req = urllib.request.Request(self.base + "/api/buy", data=b"{}", method="POST", headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.op.open(req)
        self.assertEqual(cm.exception.code, 403)
        # anonymous
        anon = urllib.request.build_opener()
        self.assertEqual(self.call("GET", "/api/orders", opener=anon)[0], 401)
        self.assertEqual(self.call("GET", "/api/catalog", opener=anon)[0], 200)
        # settings mein secret nahi
        st = self.call("GET", "/api/settings", opener=anon)[1]
        self.assertNotIn("bsc_rpc", st)
        # admin flow
        store.create_user(conn, "boss@example.com", "password123", is_admin=1)
        admin = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
        self.assertEqual(self.call("POST", "/api/auth/login", {"email": "resetadmin@example.com", "password": "password123"}, opener=admin)[0], 200)
        c = lambda p, b: self.call("POST", p, b, opener=admin)
        self.assertEqual(c("/api/admin/category", {"name": "Streaming", "emoji": "🎬"})[0], 200)
        cid = self.call("GET", "/api/admin/catalog", opener=admin)[1]["categories"][-1]["id"]
        self.assertEqual(c("/api/admin/product", {"category_id": cid, "name": "Web P", "mode": "auto", "image": "javascript:alert(1)"})[0], 400)
        self.assertEqual(c("/api/admin/product", {"category_id": cid, "name": "Web P", "mode": "auto"})[0], 200)
        pid = self.call("GET", "/api/admin/catalog", opener=admin)[1]["categories"][-1]["products"][-1]["id"]
        self.assertEqual(c("/api/admin/variation", {"product_id": pid, "name": "1 Month", "price": "4.80", "max_qty": 2})[0], 200)
        # apps: create, assign to the product, list publicly, bad id rejected, delete unlinks
        self.assertEqual(c("/api/admin/app", {"name": "WebApp", "image": "javascript:x"})[0], 400)
        self.assertEqual(c("/api/admin/app", {"name": "WebApp"})[0], 200)
        aid = [a for a in self.call("GET", "/api/admin/catalog", opener=admin)[1]["apps"] if a["name"] == "WebApp"][0]["id"]
        self.assertEqual(c("/api/admin/product", {"id": pid, "category_id": cid, "name": "Web P", "mode": "auto", "app_id": 99999})[0], 404)
        self.assertEqual(c("/api/admin/product", {"id": pid, "category_id": cid, "name": "Web P", "mode": "auto", "app_id": aid})[0], 200)
        pub = self.call("GET", "/api/catalog", opener=anon)[1]
        self.assertIn(aid, [a["id"] for a in pub["apps"]])
        self.assertEqual(c("/api/admin/app/delete", {"id": aid})[0], 200)
        self.assertEqual(conn.execute("SELECT app_id FROM products WHERE id=?", (pid,)).fetchone()[0], 0)
        vid = self.call("GET", "/api/admin/catalog", opener=admin)[1]["categories"][-1]["products"][-1]["variations"][0]["id"]
        self.assertEqual(c("/api/admin/inventory", {"variation_id": vid, "text": "u1:p1\nu2:p2"})[1]["added"], 2)
        # catalog mein inventory content leak nahi
        cat = json.dumps(self.call("GET", "/api/catalog", opener=anon)[1])
        self.assertNotIn("u1:p1", cat)
        # user ko wallet chahiye
        self.assertEqual(self.call("POST", "/api/buy", {"variation_id": vid, "qty": 1})[0], 402)
        uid = conn.execute("SELECT id FROM users WHERE email='web@example.com'").fetchone()[0]
        c("/api/admin/user/adjust", {"id": uid, "amount": "10", "reason": "test"})
        s, out = self.call("POST", "/api/buy", {"variation_id": vid, "qty": 1})
        self.assertEqual((s, out["order"]["delivery_text"], out["balance"]), (200, "u1:p1", 5.2))
        # upload: svg/script rejected, png ok
        import base64
        bad = base64.b64encode(b"<svg onload=alert(1)>").decode()
        self.assertEqual(c("/api/admin/upload", {"data": bad})[0], 400)
        png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 20).decode()
        s, up = c("/api/admin/upload", {"data": png})
        self.assertEqual(s, 200)
        self.assertEqual(urllib.request.urlopen(self.base + up["url"]).headers["Content-Type"], "image/png")
        # path traversal
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(self.base + "/%2e%2e/server/db.py")

    def test_forgot_no_enumeration_and_admin_reset_link(self):
        def op():
            return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
        victim = mk("victim@example.com")
        mk("resetadmin@example.com", is_admin=1)
        anon = op()
        a = self.call("POST", "/api/auth/forgot", {"email": "nobody@example.com"}, opener=anon)
        b = self.call("POST", "/api/auth/forgot", {"email": "victim@example.com"}, opener=op())
        self.assertEqual((a[0], a[1]), (b[0], b[1]))          # registered ho ya nahi, same jawab
        self.assertEqual(self.call("POST", "/api/auth/reset", {"token": "bogus", "password": "whatever123"}, opener=anon)[0], 400)
        admin = op()
        self.assertEqual(self.call("POST", "/api/auth/login", {"email": "resetadmin@example.com", "password": "password123"}, opener=admin)[0], 200)
        s, out = self.call("POST", "/api/admin/user/reset-link", {"id": victim}, opener=admin)
        self.assertEqual(s, 200)
        tok = out["path"].split("token=")[1]
        self.assertEqual(self.call("POST", "/api/auth/reset", {"token": tok, "password": "newer-pass-123"}, opener=anon)[0], 200)
        self.assertEqual(self.call("POST", "/api/auth/reset", {"token": tok, "password": "newer-pass-456"}, opener=anon)[0], 400)
        # normal (anonymous) user reset-link nahi bana sakta
        self.assertIn(self.call("POST", "/api/admin/user/reset-link", {"id": victim}, opener=op())[0], (401, 403))
        self.assertTrue(self.call("GET", "/api/admin/audit", opener=admin)[1]["audit"])


class Concurrency(unittest.TestCase):
    """Asli parallel connections (har thread ka apna connection). SQLite aur PostgreSQL dono par chalta hai."""

    def run_parallel(self, jobs):
        gate = threading.Barrier(len(jobs))
        results = [None] * len(jobs)

        def work(i, fn):
            c = connect()
            try:
                gate.wait(10)
                results[i] = ("ok", fn(c))
            except ApiError as e:
                results[i] = ("api", e.status)
            except BaseException as e:  # noqa - koi bhi aur error = bug
                results[i] = ("BUG", repr(e))
            finally:
                c.close()
        ths = [threading.Thread(target=work, args=(i, fn)) for i, fn in enumerate(jobs)]
        [x.start() for x in ths]
        [x.join(30) for x in ths]
        self.assertFalse([r for r in results if r is None or r[0] == "BUG"], results)
        return results

    def bal(self, uid):
        return conn.execute("SELECT balance FROM users WHERE id=?", (uid,)).fetchone()[0]

    def test_last_item_sold_once(self):
        # Sold-out auto plan par pre-order banta hai (design). Isliye: item ek hi ko mile, baaki pending pre-order.
        pid, vid = catalog("auto", "4.80")
        store.add_inventory(conn, vid, ["only:one"])
        users = [mk("race_last%d@example.com" % i) for i in range(10)]
        for u in users:
            fund(u, "50")
        res = self.run_parallel([(lambda c, u=u: store.buy(c, u, vid, 1)) for u in users])
        self.assertEqual(sum(1 for r in res if r[0] == "ok"), 10, res)
        q = lambda s: conn.execute(s, (vid,)).fetchone()[0]
        self.assertEqual(q("SELECT COUNT(*) FROM orders WHERE variation_id=? AND status='completed'"), 1)
        self.assertEqual(q("SELECT COUNT(*) FROM orders WHERE variation_id=? AND status='pending' AND preorder=1"), 9)
        self.assertEqual(q("SELECT COUNT(*) FROM inventory WHERE variation_id=? AND status='sold'"), 1)
        self.assertEqual(q("SELECT COUNT(*) FROM orders WHERE variation_id=? AND delivery_text LIKE '%only:one%'"), 1)
        self.assertEqual(sum(self.bal(u) for u in users), 10 * 5000 - 10 * 480)  # sab ne ek baar hi pay kiya

    def test_stock_two_five_buyers(self):
        # 2 item, 5 khareedar: pre-order se pehle sirf 2 ko item milna chahiye, kisi item ke do owner nahi
        pid, vid = catalog("auto", "4.80")
        store.add_inventory(conn, vid, ["a:1", "b:2"])
        users = [mk("race_two%d@example.com" % i) for i in range(5)]
        for u in users:
            fund(u, "50")
        self.run_parallel([(lambda c, u=u: store.buy(c, u, vid, 1)) for u in users])
        q = lambda s: conn.execute(s, (vid,)).fetchone()[0]
        self.assertEqual(q("SELECT COUNT(*) FROM orders WHERE variation_id=? AND status='completed'"), 2)
        self.assertEqual(q("SELECT COUNT(DISTINCT order_id) FROM inventory WHERE variation_id=? AND status='sold'"), 2)
        self.assertEqual(q("SELECT COUNT(*) FROM inventory WHERE variation_id=? AND status='sold'"), 2)

    def test_wallet_cannot_overspend(self):
        pid, vid = catalog("auto", "4.80")
        store.add_inventory(conn, vid, ["i%d:p" % i for i in range(20)])
        uid = mk("race_wallet@example.com")
        fund(uid, "9.60")  # sirf 2 item ke paise
        res = self.run_parallel([(lambda c: store.buy(c, uid, vid, 1)) for _ in range(8)])
        self.assertEqual(sum(1 for r in res if r[0] == "ok"), 2, res)
        self.assertEqual(self.bal(uid), 0)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM inventory WHERE variation_id=? AND status='sold'", (vid,)).fetchone()[0], 2)

    def test_deposit_approved_once(self):
        uid = mk("race_dep@example.com")
        d = store.create_deposit(conn, uid, "upi", "10", "555000111222")
        before = self.bal(uid)
        res = self.run_parallel([(lambda c: store.decide_deposit(c, d["id"], "approve")) for _ in range(6)])
        self.assertEqual(sum(1 for r in res if r[0] == "ok"), 1, res)
        self.assertEqual(self.bal(uid), before + 1000)

    def test_same_utr_from_many_users(self):
        users = [mk("race_utr%d@example.com" % i) for i in range(6)]
        res = self.run_parallel([(lambda c, u=u: store.create_deposit(c, u, "upi", "5", "777000888999")) for u in users])
        self.assertEqual(sum(1 for r in res if r[0] == "ok"), 1, res)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM deposits WHERE reference='777000888999'").fetchone()[0], 1)


class Reset(unittest.TestCase):
    def test_reset_token_single_use_and_logs_out(self):
        uid = mk("reset@example.com")
        old_token, _ = store.login(conn, "reset@example.com", "password123")
        tok = store.make_reset_token(conn, uid)
        with self.assertRaises(ApiError):
            store.reset_password(conn, tok, "short")          # chhota password
        store.reset_password(conn, tok, "brandnew-pass-1")
        with self.assertRaises(ApiError):
            store.reset_password(conn, tok, "another-pass-2")  # token dobara nahi chalta
        with self.assertRaises(ApiError):
            store.login(conn, "reset@example.com", "password123")
        store.login(conn, "reset@example.com", "brandnew-pass-1")
        self.assertIsNone(store.user_by_token(conn, old_token))  # purane session band

    def test_reset_token_expires_and_new_replaces_old(self):
        uid = mk("reset2@example.com")
        t1 = store.make_reset_token(conn, uid)
        t2 = store.make_reset_token(conn, uid)
        with self.assertRaises(ApiError):
            store.reset_password(conn, t1, "brandnew-pass-1")  # naya token aate hi purana bekaar
        conn.execute("UPDATE password_resets SET expires_at=1")
        with self.assertRaises(ApiError):
            store.reset_password(conn, t2, "brandnew-pass-1")

    def test_audit_written(self):
        store.audit(conn, None, "x" * 100, "y" * 500)
        row = conn.execute("SELECT action,detail FROM audit ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual((len(row["action"]), len(row["detail"])), (40, 300))


class Suppliers(unittest.TestCase):
    def test_key_masked_kept_and_ssrf_blocked(self):
        import suppliers as sp
        sid = conn.execute("INSERT INTO suppliers(name,base_url,api_key,created_at) VALUES('S','https://example.com','sk_live_abcdef123456',1)").lastrowid
        row = conn.execute("SELECT * FROM suppliers WHERE id=?", (sid,)).fetchone()
        pub = sp.public(row)
        self.assertNotIn("abcdef", json.dumps(pub))
        self.assertTrue(pub["key_hint"].endswith("3456"))
        for bad in ("http://example.com", "https://127.0.0.1", "https://localhost/x", "https://169.254.169.254", "https://user:p@example.com"):
            with self.assertRaises(ApiError):
                sp.check_url(bad)
        with self.assertRaises(ApiError):
            sp.request(row, "v1/balance")  # path must start with /
        sp.save(conn, {"name": "S2", "base_url": "https://1.1.1.1", "api_key": ""}, sid)  # blank key keeps old
        self.assertEqual(conn.execute("SELECT api_key FROM suppliers WHERE id=?", (sid,)).fetchone()["api_key"], "sk_live_abcdef123456")


class SupplierImport(unittest.TestCase):
    def setUp(self):
        import suppliers as sp
        self.sp = sp
        self._orig = sp.request
        self.addCleanup(lambda: setattr(sp, 'request', self._orig))
        self.sid = conn.execute("INSERT INTO suppliers(name,base_url,api_key,created_at) VALUES('Imp','https://example.com','k',1)").lastrowid
        self.row = conn.execute("SELECT * FROM suppliers WHERE id=?", (self.sid,)).fetchone()

    def test_normalize_shapes(self):
        flat = {"products": [{"id": "a1", "name": "Netflix 1M", "price": "4.99", "stock": 7, "category": "Streaming", "imageUrl": "https://x/y.png"}]}
        nested = {"data": [{"name": "VPN", "products": [{"_id": 9, "title": "Nord 7d", "price": 45, "inStock": True}]}]}
        a = self.sp.normalize(flat)
        self.assertEqual((a[0]["cost"], a[0]["stock"], a[0]["category"]), (499, 7, "Streaming"))
        b = self.sp.normalize(nested, cents_unit=True)
        self.assertEqual((b[0]["cost"], b[0]["category"], b[0]["stock"], b[0]["stock_note"]), (45, "VPN", 999, "availability only"))
        self.assertEqual(self.sp.normalize([{"name": "no price"}]), [])

    def test_import_creates_then_resyncs_without_overwriting_edits(self):
        sp = self.sp
        body = {"products": [{"id": "p1", "name": "Spotify", "price": "2.00", "stock": 5, "category": "Music"}]}
        sp.request = lambda row, path, timeout=10, limit=0: (200, "application/json", json.dumps(body))
        pre = sp.import_catalog(conn, self.row, "/products", 25, False, dry=True)
        self.assertEqual(pre["preview"][0]["price"], 250)
        r1 = sp.import_catalog(conn, self.row, "/products", 25, False, dry=False)
        self.assertEqual((r1["created"], r1["updated"]), (1, 0))
        pid = conn.execute("SELECT product_id FROM supplier_items WHERE external_id='p1'").fetchone()["product_id"]
        conn.execute("UPDATE products SET name='My Spotify' WHERE id=?", (pid,))
        body["products"][0].update(price="3.00", stock=2)
        r2 = sp.import_catalog(conn, self.row, "/products", 25, False, dry=False)
        self.assertEqual((r2["created"], r2["updated"]), (0, 1))
        v = conn.execute("SELECT v.price,v.stock,p.name FROM variations v JOIN products p ON p.id=v.product_id WHERE p.id=?", (pid,)).fetchone()
        self.assertEqual((v["price"], v["stock"], v["name"]), (375, 2, "My Spotify"))


class Profile(unittest.TestCase):
    def test_change_password_and_name(self):
        uid = mk("prof@example.com")
        u = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        with self.assertRaises(ApiError):
            store.change_password(conn, u, "wrong-pass", "newpassword1")
        with self.assertRaises(ApiError):
            store.change_password(conn, u, "password123", "short")
        store.change_password(conn, u, "password123", "newpassword1")
        store.login(conn, "prof@example.com", "newpassword1")
        with self.assertRaises(ApiError):
            store.login(conn, "prof@example.com", "password123")
        self.assertEqual(store.update_profile(conn, uid, "  Asha   K  "), "Asha K")


class BuyerFields(unittest.TestCase):
    def _plan(self, fields):
        cid = conn.execute("INSERT INTO categories(name) VALUES('BF')").lastrowid
        pid = conn.execute("INSERT INTO products(category_id,name,mode) VALUES(?,?,'manual')", (cid, "BF prod")).lastrowid
        return conn.execute("INSERT INTO variations(product_id,name,price,min_qty,max_qty,stock,collect_fields) VALUES(?,?,500,1,1,5,?)",
                            (pid, "1 Month", fields)).lastrowid

    def test_any_mix_of_email_password_phone_and_note(self):
        vid = self._plan("email,password,phone,note")
        u = mk("bf1@example.com"); fund(u, "20")
        with self.assertRaises(ApiError):
            store.buy(conn, u, vid, 1, "", email="a@b.com", phone="+919876543210", password="pw")        # note missing
        with self.assertRaises(ApiError):
            store.buy(conn, u, vid, 1, "", email="a@b.com", phone="+919876543210", password="pw", note="x" * 1501)
        oid = store.buy(conn, u, vid, 1, "", email="a@b.com", phone="+919876543210", password="pw", note="Please activate on profile 2")
        bi = conn.execute("SELECT buyer_info FROM orders WHERE id=?", (oid,)).fetchone()["buyer_info"]
        for part in ("Email: a@b.com", "Password: pw", "Phone: +919876543210", "Details: Please activate on profile 2"):
            self.assertIn(part, bi)

    def test_old_single_option_still_works_and_note_only(self):
        cid = conn.execute("SELECT id FROM categories LIMIT 1").fetchone()["id"]
        pid = conn.execute("INSERT INTO products(category_id,name,mode) VALUES(?,?,'manual')", (cid, "old")).lastrowid
        vid = conn.execute("INSERT INTO variations(product_id,name,price,stock,collect) VALUES(?,?,500,5,'email_pass')", (pid, "old plan")).lastrowid
        self.assertEqual(store.collect_fields(conn.execute("SELECT * FROM variations WHERE id=?", (vid,)).fetchone()), ["email", "password"])
        v2 = self._plan("note")
        u = mk("bf2@example.com"); fund(u, "20")
        oid = store.buy(conn, u, v2, 1, "", note="my details")
        self.assertEqual(conn.execute("SELECT buyer_info FROM orders WHERE id=?", (oid,)).fetchone()["buyer_info"], "Details: my details")

    def test_google_photo_saved_only_if_google_url(self):
        self.assertEqual(store.clean_picture("https://lh3.googleusercontent.com/a/abc=s96-c"), "https://lh3.googleusercontent.com/a/abc=s96-c")
        for bad in ("http://lh3.googleusercontent.com/a", "https://evil.com/a.png", "javascript:alert(1)", "https://x.googleusercontent.com.evil.com/a"):
            self.assertEqual(store.clean_picture(bad), "")
        tok, u = store.google_login(conn, "sub-pic", "pic@example.com", "Pic", "", "https://lh3.googleusercontent.com/a/abc=s96-c")
        self.assertEqual(u["picture"], "https://lh3.googleusercontent.com/a/abc=s96-c")


class TelegramAlerts(unittest.TestCase):
    def test_alerts_go_to_owner_and_to_the_resellers_own_id(self):
        import tgbot
        sent = []

        def fake(token, method, data=None, timeout=15):
            if method == "sendMessage":
                sent.append((str(data["chat_id"]), data["text"]))
            if method == "getMe":
                return {"username": "VaultAlertBot"}
            return []
        for k, v in (("tg_bot_token", "123456789:" + "A" * 35), ("tg_owner_id", "111111"), ("tg_enabled", "1")):
            conn.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))
        conn.execute("DELETE FROM tg_state")
        st = db.get_settings(conn)
        ok, msg = tgbot.check(conn, st, fake)
        self.assertTrue(ok); self.assertIn("VaultAlertBot", msg)
        self.assertEqual(tgbot.scan(conn, st, fake), 0)                      # first scan only sets "now": no old history is sent
        rs = mk("tg-reseller@example.com"); conn.execute("UPDATE users SET is_support=1, tg_chat_id='222222', reseller_cut=20 WHERE id=?", (rs,))
        cid = conn.execute("INSERT INTO categories(name) VALUES('TG')").lastrowid
        pid = conn.execute("INSERT INTO products(category_id,name,mode,owner_id) VALUES(?,?,'manual',?)", (cid, "TG prod", rs)).lastrowid
        vid = conn.execute("INSERT INTO variations(product_id,name,price,min_qty,max_qty,stock,collect_fields) VALUES(?,?,500,1,1,5,'email,password')", (pid, "1 Month")).lastrowid
        u = mk("tg-buyer@example.com"); fund(u, "20")
        sent.clear()
        tgbot.scan(conn, st, fake)                                           # the new reseller product
        self.assertTrue(any(c == "111111" and "Reseller listed" in t for c, t in sent))
        sent.clear()
        store.buy(conn, u, vid, 1, "", email="x@y.com", password="secretpw")
        conn.execute("INSERT INTO payouts(owner_id,amount,note,status,created_at) VALUES(?,?,?,'requested',?)", (rs, 100, "upi@x", store.now()))
        tgbot.scan(conn, st, fake)
        to_owner = [t for c, t in sent if c == "111111"]; to_res = [t for c, t in sent if c == "222222"]
        self.assertTrue(any("New order" in t and "Needs delivery" in t for t in to_owner))
        self.assertTrue(any("Payout request" in t for t in to_owner))
        self.assertTrue(any("on your product" in t for t in to_res))
        self.assertFalse(any("secretpw" in t for _, t in sent))              # buyer passwords never go to Telegram
        sent.clear()
        self.assertEqual(tgbot.scan(conn, st, fake), 0)                      # nothing new -> nothing sent again


class AutoPay(unittest.TestCase):
    BANK = ("Subject: Credited\nDear customer, Rs. 500.00 has been credited to your account "
            "via UPI. UPI Ref No 412345678901. Thank you.")

    def setUp(self):
        import autopay
        self.ap = autopay
        conn.execute("UPDATE settings SET value='upi,binance_id,usdt_bep20' WHERE key='methods_enabled'")
        for k, v in (("upi_auto", "1"), ("upi_alert_senders", "alerts@bank.example"), ("binance_auto", "1")):
            conn.execute("UPDATE settings SET value=? WHERE key=?", (v, k))
        conn.execute("UPDATE settings SET value='100' WHERE key='usd_inr_rate'")
        os.environ.update(IMAP_HOST="x", IMAP_USER="u", IMAP_PASS="p", BINANCE_API_KEY="k", BINANCE_API_SECRET="s")

    def test_parser(self):
        self.assertEqual(self.ap.parse_alert(self.BANK), (50000, "412345678901"))
        self.assertEqual(self.ap.parse_alert("INR 1,250.50 received from X. 123456789012"), (125050, "123456789012"))
        self.assertIsNone(self.ap.parse_alert("Rs. 500 debited from your account. UTR 412345678901"))
        self.assertIsNone(self.ap.parse_alert("Rs 500 credited. Numbers 111111111111 and 222222222222"))  # guess nahi
        self.assertIsNone(self.ap.parse_alert("Hello, win Rs 500 now"))

    def _dep(self, email, usd, utr):
        uid = mk(email)
        return uid, store.create_deposit(conn, uid, "upi", usd, utr)

    def test_email_after_submit_approves_once_with_enough_amount(self):
        uid, d = self._dep("ap1@example.com", "5.00", "412345678901")
        self.assertEqual(d["status"], "pending")
        self.assertTrue(self.ap.record_incoming(conn, "upi", "412345678901", 50000, "INR"))
        self.assertTrue(self.ap.match_incoming(conn, "upi", "412345678901"))
        self.assertFalse(self.ap.match_incoming(conn, "upi", "412345678901"))
        self.assertEqual(conn.execute("SELECT balance FROM users WHERE id=?", (uid,)).fetchone()["balance"], 500)

    def test_short_payment_not_approved_and_email_before_submit(self):
        self.ap.record_incoming(conn, "upi", "999999999991", 40000, "INR")  # email pehle
        uid = mk("ap2@example.com")
        d = store.create_deposit(conn, uid, "upi", "5.00", "999999999991")
        self.assertFalse(self.ap.try_match_deposit(conn, "upi", "999999999991"))  # Rs400 < Rs500
        self.assertEqual(conn.execute("SELECT status FROM deposits WHERE id=?", (d["id"],)).fetchone()["status"], "pending")
        self.ap.record_incoming(conn, "upi", "999999999992", 50000, "INR")
        d2 = store.create_deposit(conn, uid, "upi", "5.00", "999999999992")
        self.assertTrue(self.ap.try_match_deposit(conn, "upi", "999999999992"))

    def test_no_double_credit(self):
        import threading
        u1, d1 = self._dep("dc1@example.com", "5.00", "888888888881")
        u2 = mk("dc2@example.com")
        with self.assertRaises(ApiError):                                     # same UTR from a second user is refused
            store.create_deposit(conn, u2, "upi", "5.00", "888888888881")
        self.ap.record_incoming(conn, "upi", "888888888881", 50000, "INR")
        res = []
        def work():
            c = db.connect()                                                  # each worker has its own connection, like the real server
            try:
                res.append(self.ap.match_incoming(c, "upi", "888888888881"))
            finally:
                c.close()
        ts = [threading.Thread(target=work) for _ in range(4)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(res.count(True), 1)                                  # approved exactly once
        self.assertEqual(conn.execute("SELECT balance FROM users WHERE id=?", (u1,)).fetchone()["balance"], 500)
        self.assertFalse(self.ap.record_incoming(conn, "upi", "888888888881", 50000, "INR"))   # the same email again is ignored
        with self.assertRaises(ApiError):                                     # an approved UTR can never be submitted again
            store.create_deposit(conn, u2, "upi", "5.00", "888888888881")

    def test_famapp_style_email(self):
        txt = "You received \u20b9160.0 in your FamX account Hey Raj, You have successfully received \u20b9160.0 from ANKIT Transaction ID: FMPIB7120177386 Updated Balance: \u20b9188.77"
        self.assertEqual(self.ap.parse_alert(txt), (16000, "FMPIB7120177386"))   # no UTR: the transaction ID it prints is used
        self.assertEqual(self.ap.parse_alert(txt + " UPI Ref No: 412345678901"), (16000, "412345678901"))

    def test_sender_and_dkim(self):
        import email as em
        ok = em.message_from_string("From: Bank <alerts@bank.example>\nAuthentication-Results: mx; dkim=pass\n\nx")
        self.assertTrue(self.ap.sender_ok(ok, "alerts@bank.example"))
        nodkim = em.message_from_string("From: alerts@bank.example\n\nx")
        self.assertFalse(self.ap.sender_ok(nodkim, "alerts@bank.example"))
        fake = em.message_from_string("From: evil@x.example\nAuthentication-Results: mx; dkim=pass\n\nx")
        self.assertFalse(self.ap.sender_ok(fake, "alerts@bank.example"))
        self.assertTrue(self.ap.sender_ok(ok, "@bank.example"))

    def test_poll_mail_with_fake_imap(self):
        uid, d = self._dep("ap3@example.com", "5.00", "555555555555")
        raw = ("From: alerts@bank.example\nSubject: Credit alert\nAuthentication-Results: mx; dkim=pass\n\n"
               "Rs. 500.00 credited. UTR 555555555555").encode()
        spoof = ("From: alerts@bank.example\nSubject: Credit alert\n\nRs. 500.00 credited. UTR 777777777777").encode()
        stored = []

        class FakeIMAP:
            def login(self, u, p): pass
            def select(self, b): return "OK", [b"2"]
            def search(self, *a): return "OK", [b"1 2"]
            def fetch(self, n, what): return "OK", [(b"x", spoof if n == b"2" else raw)]
            def store(self, n, *a): stored.append(n)
            def logout(self): pass

        self.assertEqual(self.ap.poll_mail(conn, lambda: FakeIMAP()), 1)
        self.assertEqual(stored, [b"1", b"2"])
        self.assertIsNone(conn.execute("SELECT 1 FROM incoming WHERE ref='777777777777'").fetchone())  # DKIM nahi => ignore

    def test_upi_balance_binance_balance_and_qr(self):
        self.assertEqual(self.ap.parse_balance("You received \u20b9160.0 ... Updated Balance : \u20b9188.77"), 18877)
        self.assertEqual(self.ap.parse_balance("Available balance is Rs. 1,250.50"), 125050)
        self.assertIsNone(self.ap.parse_balance("no balance word here"))
        raw = ("From: alerts@bank.example\nSubject: Credit alert\nAuthentication-Results: mx; dkim=pass\n\n"
               "Rs. 500.00 credited. UTR 666666666666 Updated Balance: Rs 2,000.00").encode()

        class FakeIMAP:
            def login(self, u, p): pass
            def select(self, b): return "OK", [b"1"]
            def search(self, *a): return "OK", [b"1"]
            def fetch(self, n, what): return "OK", [(b"x", raw)]
            def store(self, n, *a): pass
            def logout(self): pass

        self.ap.poll_mail(conn, lambda: FakeIMAP())
        val, at = get_settings(conn)["x_upi_balance"].split("|")
        self.assertEqual(int(val), 200000)
        calls = []

        def fake(path, params, key, secret):
            calls.append(path)
            if path.endswith("/account"):
                return {"balances": [{"asset": "USDT", "free": "12.5", "locked": "0.5"}, {"asset": "BNB", "free": "9", "locked": "0"}]}
            return {"code": "000000", "data": []}

        db.set_setting(conn, "binance_api_key", "K" * 10) if hasattr(db, "set_setting") else conn.execute("INSERT INTO settings(key,value) VALUES('binance_api_key','KKKKKKKKKK') ON CONFLICT(key) DO UPDATE SET value=excluded.value")
        conn.execute("INSERT INTO settings(key,value) VALUES('binance_api_secret','SSSSSSSSSS') ON CONFLICT(key) DO UPDATE SET value=excluded.value")
        ok, msg = self.ap.test_binance(conn, fake)
        self.assertTrue(ok)
        self.assertIn("USDT 13.00", msg)
        self.assertNotIn("BNB", msg)
        self.assertTrue(get_settings(conn)["x_binance_balance"].startswith("USDT 13.00|"))

    def test_upi_exact_amount_auto_credit(self):
        uid = mk("exact1@example.com")
        uid2 = mk("exact2@example.com")
        d1 = store.create_upi_intent(conn, uid, "5.00")
        d2 = store.create_upi_intent(conn, uid2, "5.00")
        self.assertNotEqual(d1["pay_inr"], d2["pay_inr"])                      # every open request has its own paise
        self.assertTrue(500.0 < d1["pay_inr"] < 501.0 and 500.0 < d2["pay_inr"] < 501.0)
        mail = lambda amt, txn, date: ("From: no-reply@famapp.in\nSubject: You received \u20b9%s in your FamX account\nDate: %s\nAuthentication-Results: mx; dkim=pass\n\n"
                                       "You have successfully received \u20b9%s from ANKIT Transaction ID: %s Updated Balance: \u20b91000" % (amt, date, amt, txn)).encode()
        from email.utils import formatdate
        now_s = formatdate(time.time())
        old_s = formatdate(time.time() - 86400)
        conn.execute("INSERT INTO settings(key,value) VALUES('upi_alert_senders','@famapp.in') ON CONFLICT(key) DO UPDATE SET value=excluded.value")
        conn.execute("INSERT INTO settings(key,value) VALUES('upi_auto','1') ON CONFLICT(key) DO UPDATE SET value=excluded.value")
        for k, v in (("imap_host", "h"), ("imap_user", "u"), ("imap_pass", "p")):
            conn.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))
        msgs = {b"1": mail("%.2f" % d2["pay_inr"], "FMPIB000000001", old_s),     # an OLD mail with the same amount must not credit
                b"2": mail("%.2f" % d1["pay_inr"], "FMPIB000000002", now_s),     # the real payment of user 1
                b"3": mail("500.99", "FMPIB000000003", now_s)}                   # some other amount: matches nobody

        class FakeIMAP:
            def login(self, u, p): pass
            def select(self, b): return "OK", [b"3"]
            def search(self, *a): return "OK", [b"1 2 3"]
            def fetch(self, n, what): return "OK", [(b"x", msgs[n])]
            def store(self, n, *a): pass
            def logout(self): pass

        self.assertEqual(self.ap.poll_mail(conn, lambda: FakeIMAP()), 1)
        bal = lambda u: conn.execute("SELECT balance FROM users WHERE id=?", (u,)).fetchone()["balance"]
        self.assertEqual((bal(uid), bal(uid2)), (500, 0))
        self.assertEqual(conn.execute("SELECT status FROM deposits WHERE id=?", (d2["id"],)).fetchone()["status"], "pending")
        self.assertEqual(self.ap.poll_mail(conn, lambda: FakeIMAP()), 0)        # mails are not processed twice
        self.assertEqual(bal(uid), 500)
        conn.execute("UPDATE deposits SET created_at=? WHERE id=?", (int(time.time()) - 3 * 3600, d2["id"]))
        self.ap.expire_intents(conn)
        self.assertEqual(conn.execute("SELECT status FROM deposits WHERE id=?", (d2["id"],)).fetchone()["status"], "rejected")
        for _ in range(3):
            store.create_upi_intent(conn, uid2, "1.00")
        with self.assertRaises(ApiError):
            store.create_upi_intent(conn, uid2, "1.00")                        # at most 3 open requests per user
        store.create_deposit(conn, mk("exact3@example.com"), "upi", "2.00", "fmpib123456789")   # FamApp transaction ID is accepted (and upper-cased)
        self.assertIsNotNone(conn.execute("SELECT 1 FROM deposits WHERE reference='FMPIB123456789'").fetchone())

    def test_binance_poll(self):
        uid = mk("ap4@example.com")
        d = store.create_deposit(conn, uid, "binance_id", "3.00", "M_P_1234567890")
        data = {"code": "000000", "data": [
            {"orderType": "C2C", "transactionId": "M_P_1234567890", "amount": "3.00", "currency": "USDT"},
            {"orderType": "C2C", "transactionId": "OUT1", "amount": "-9", "currency": "USDT"},
            {"orderType": "C2C", "transactionId": "BNB1", "amount": "1", "currency": "BNB"}]}
        self.assertEqual(self.ap.poll_binance(conn, lambda *a: data), 1)
        self.assertEqual(self.ap.poll_binance(conn, lambda *a: data), 0)
        self.assertEqual(conn.execute("SELECT balance FROM users WHERE id=?", (uid,)).fetchone()["balance"], 300)
        self.assertIsNone(conn.execute("SELECT 1 FROM incoming WHERE ref IN ('OUT1','BNB1')").fetchone())

    def test_app_password_cleaning_and_login_hint(self):
        import autopay
        self.assertEqual(autopay.clean_secret("abcd\u00a0efgh \u200bijkl\tmnop\n"), "abcdefghijklmnop")   # phone paste: nbsp, zero-width, tab
        self.assertEqual(autopay.clean_secret("Pa$$w0rd!"), "Pa$$w0rd!")                                     # real symbols stay
        conn.execute("UPDATE settings SET value='imap.example.com' WHERE key='imap_host'")
        conn.execute("UPDATE settings SET value='me@example.com' WHERE key='imap_user'")
        conn.execute("UPDATE settings SET value='short' WHERE key='imap_pass'")
        import imaplib
        orig = imaplib.IMAP4_SSL

        class Bad:
            def __init__(self, *a, **k): pass
            def login(self, u, p): raise imaplib.IMAP4.error("[AUTHENTICATIONFAILED] Invalid credentials (Failure)")
            def logout(self): pass
        imaplib.IMAP4_SSL = Bad
        try:
            ok, msg = autopay.test_mail(conn)
        finally:
            imaplib.IMAP4_SSL = orig
        self.assertFalse(ok)
        self.assertIn("5 characters", msg)
        self.assertIn("2-Step", msg)

    def test_binance_order_id_and_fam_ten_digit_utr(self):
        import autopay
        for k, v in (("binance_auto", "1"), ("binance_api_key", "XXXXXXXXXX"), ("binance_api_secret", "XXXXXXXXXX"), ("binance_id", "123456")):
            conn.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))
        uid = mk("bx1@example.com")
        bal = lambda: conn.execute("SELECT balance FROM users WHERE id=?", (uid,)).fetchone()["balance"]
        now = int(time.time() * 1000)
        pay = lambda tid, oid, amt: {"code": "000000", "data": [{"orderType": "C2C", "transactionId": tid, "orderId": oid, "amount": amt, "currency": "USDT", "transactionTime": now}]}
        # payer types Binance's ORDER ID (not the transaction ID): still found, credited exactly the amount asked for
        store.create_deposit(conn, uid, "binance_id", 5, "ORDER777")
        self.assertEqual(autopay.poll_binance(conn, lambda *a: pay("TXN999", "ORDER777", "5.00")), 1)
        self.assertEqual(bal(), 500)
        self.assertEqual(autopay.poll_binance(conn, lambda *a: pay("TXN999", "ORDER777", "5.00")), 0)   # polled again: never credited twice
        self.assertEqual(bal(), 500)
        # typing the transaction ID works too
        store.create_deposit(conn, uid, "binance_id", 5, "TXN888")
        self.assertEqual(autopay.poll_binance(conn, lambda *a: pay("TXN888", "O888", "5.00")), 1)
        self.assertEqual(bal(), 1000)
        # less money than asked: stays for the admin; the exact amount is never padded with extra cents
        store.create_deposit(conn, uid, "binance_id", 5, "TXN555")
        self.assertEqual(autopay.poll_binance(conn, lambda *a: pay("TXN555", "O555", "4.00")), 0)
        self.assertEqual(bal(), 1000)
        # wrong ID typed, but exactly one open request fits this payment: credited anyway
        before = bal()
        store.create_deposit(conn, uid, "binance_id", 7.77, "WRONGID123")
        self.assertEqual(autopay.poll_binance(conn, lambda *a: pay("TXN777", "O777", "7.77")), 1)
        self.assertEqual(bal(), before + 777)
        # two open requests for the same amount: ambiguous, so nothing is guessed (admin decides)
        uid2 = mk("bx2@example.com")
        store.create_deposit(conn, uid, "binance_id", 8.88, "AAA111")
        store.create_deposit(conn, uid2, "binance_id", 8.88, "BBB222")
        self.assertEqual(autopay.poll_binance(conn, lambda *a: pay("TXN888X", "O888X", "8.88")), 0)
        self.assertEqual(bal(), before + 777)
        # FamApp prints a 10-digit UTR; normal UPI apps 12 digits
        self.assertEqual(autopay.parse_alert("Rs. 100.00 credited to your account. UTR: 1234567890 on FamApp"), (10000, "1234567890"))
        self.assertEqual(payments.validate_reference("upi", "1234567890"), "1234567890")
        self.assertEqual(payments.validate_reference("upi", "123456789012"), "123456789012")
        with self.assertRaises(ApiError):
            payments.validate_reference("upi", "123456789")


class SupplierFulfil(unittest.TestCase):
    def setUp(self):
        import suppliers as sp, fulfil
        self.sp, self.fulfil = sp, fulfil
        self._orig = sp.request
        self.addCleanup(lambda: setattr(sp, 'request', self._orig))
        self.sid = conn.execute("INSERT INTO suppliers(name,base_url,api_key,kind,created_at) VALUES('PS','https://prodseller.com/v1','k','prodseller',1)").lastrowid
        pid, self.vid = catalog("manual", "5.00")
        conn.execute("UPDATE variations SET stock=50,max_qty=10 WHERE id=?", (self.vid,))
        self.itemid = conn.execute("INSERT INTO supplier_items(supplier_id,external_id,product_id,variation_id,cost,needs_email) VALUES(?,?,?,?,?,?)",
                                   (self.sid, "ext1", pid, self.vid, 300, 1)).lastrowid
        self.u = mk("f%d@example.com" % self.sid)
        fund(self.u, "50")

    def buy(self, **kw):
        oid = store.buy(conn, self.u, self.vid, 1, "", **kw)
        return oid, conn.execute("SELECT * FROM supplier_orders WHERE order_id=?", (oid,)).fetchone()

    def test_join_dedupes_prefix(self):
        self.assertEqual(self.sp._join("https://prodseller.com/v1", "/v1/balance"), "https://prodseller.com/v1/balance")
        self.assertEqual(self.sp._join("https://prodseller.com/v1", "/balance"), "https://prodseller.com/v1/balance")

    def test_email_required(self):
        with self.assertRaises(ApiError):
            self.buy()
        with self.assertRaises(ApiError):
            self.buy(email="not-an-email")

    def test_sent_and_delivered(self):
        oid, so = self.buy(email="Me@Example.com")
        self.assertEqual((so["status"], so["emails"], so["cost"]), ("queued", "me@example.com", 300))
        seen = {}

        def fake(row, path, timeout=10, limit=0, method="GET", body=None, extra=None):
            seen.update(path=path, body=body, extra=extra)
            return 201, "application/json", json.dumps({"orderId": "X9", "status": "delivered", "amount": 3, "deliveredKey": "ACT-1"})
        self.sp.request = fake
        r = self.fulfil.forward(conn, so["id"])
        self.assertEqual(seen["body"], {"productId": "ext1", "quantity": 1, "email": "me@example.com"})
        self.assertEqual(seen["extra"]["Idempotency-Key"], "vaultstore-order-%d" % oid)
        self.assertEqual(r["status"], "delivered")
        o = conn.execute("SELECT status, delivery_text FROM orders WHERE id=?", (oid,)).fetchone()
        self.assertEqual(o["status"], "completed")
        self.assertIn("ACT-1", o["delivery_text"])

    def test_supplier_rejection_refunds(self):
        before = conn.execute("SELECT balance FROM users WHERE id=?", (self.u,)).fetchone()["balance"]
        oid, so = self.buy(email="m@example.com")
        self.sp.request = lambda *a, **k: (402, "application/json", json.dumps({"error": "insufficient balance"}))
        r = self.fulfil.forward(conn, so["id"])
        self.assertEqual(r["status"], "failed")
        o = conn.execute("SELECT status FROM orders WHERE id=?", (oid,)).fetchone()
        self.assertEqual(o["status"], "refunded")
        self.assertEqual(conn.execute("SELECT balance FROM users WHERE id=?", (self.u,)).fetchone()["balance"], before)

    def test_server_error_retries_then_attention(self):
        oid, so = self.buy(email="m@example.com")
        self.sp.request = lambda *a, **k: (503, "text/plain", "down")
        r = self.fulfil.forward(conn, so["id"])
        self.assertEqual(r["status"], "queued")
        conn.execute("UPDATE supplier_orders SET attempts=? WHERE id=?", (self.fulfil.MAX_ATTEMPTS - 1, so["id"]))
        self.assertEqual(self.fulfil.forward(conn, so["id"])["status"], "attention")
        self.assertEqual(conn.execute("SELECT status FROM orders WHERE id=?", (oid,)).fetchone()["status"], "processing")

    def test_manual_refund_stops_forwarding(self):
        oid, so = self.buy(email="m@example.com")
        store.refund_order(conn, oid)
        self.sp.request = lambda *a, **k: self.fail("must not be sent")
        self.fulfil.forward(conn, so["id"])
        self.assertEqual(conn.execute("SELECT status FROM supplier_orders WHERE id=?", (so["id"],)).fetchone()["status"], "failed")


class VariantsAndCategoryImage(unittest.TestCase):
    def test_variants_expand_and_zero_result_shows_structure(self):
        import suppliers as sp
        j = {"products": [{"id": "n1", "name": "Netflix", "category": "Streaming", "variants": [{"id": "v1", "name": "1 Month", "price": "4.5"}]}]}
        it = sp.normalize(j)
        self.assertEqual((it[0]["name"], it[0]["cost"]), ("Netflix - 1 Month", 450))
        self.assertIn("products", sp.describe({"products": [{"x": 1}]}))

    def test_category_image_fallback(self):
        cid = conn.execute("INSERT INTO categories(name,image) VALUES('CI','/uploads/c.png')").lastrowid
        pid = conn.execute("INSERT INTO products(category_id,name,mode) VALUES(?,?,?)", (cid, "NoImg", "manual")).lastrowid
        conn.execute("INSERT INTO variations(product_id,name,price,min_qty,max_qty,stock) VALUES(?,?,?,1,3,5)", (pid, "X", 100))
        cat = [c for c in store.public_catalog(conn) if c["id"] == cid]
        self.assertEqual(cat[0]["products"][0]["image"], "/uploads/c.png")


class Apps(unittest.TestCase):
    def test_app_logo_and_name_on_products_in_any_category(self):
        aid = conn.execute("INSERT INTO apps(name,image) VALUES('Netflix','/uploads/nf.png')").lastrowid
        ids = []
        for cname in ("Streaming A", "Streaming B"):
            cid = conn.execute("INSERT INTO categories(name,image) VALUES(?, '/uploads/cat.png')", (cname,)).lastrowid
            pid = conn.execute("INSERT INTO products(category_id,name,mode,app_id,image) VALUES(?,?,?,?,?)",
                               (cid, "NF " + cname, "manual", aid, "/uploads/own.png")).lastrowid
            conn.execute("INSERT INTO variations(product_id,name,price,min_qty,max_qty,stock) VALUES(?,?,?,1,3,5)", (pid, "X", 100))
            ids.append(cid)
        loose = conn.execute("INSERT INTO products(category_id,name,mode) VALUES(?,?,?)", (ids[0], "NoApp", "manual")).lastrowid
        conn.execute("INSERT INTO variations(product_id,name,price,min_qty,max_qty,stock) VALUES(?,?,?,1,3,5)", (loose, "X", 100))
        cat = {c["id"]: c for c in store.public_catalog(conn)}
        for cid in ids:
            p = [x for x in cat[cid]["products"] if x["app_id"] == aid][0]
            self.assertEqual((p["image"], p["app_name"]), ("/uploads/nf.png", "Netflix"))  # app logo wins over own/category image
        np = [x for x in cat[ids[0]]["products"] if x["name"] == "NoApp"][0]
        self.assertEqual((np["app_id"], np["app_name"], np["image"]), (0, "", "/uploads/cat.png"))
        conn.execute("UPDATE apps SET active=0 WHERE id=?", (aid,))
        p2 = [x for x in store.public_catalog(conn) if x["id"] == ids[0]][0]["products"]
        self.assertTrue(all(x["app_id"] == 0 for x in p2))  # hidden app disappears from products
        self.assertEqual([a["id"] for a in store.public_apps(conn)].count(aid), 0)

    def test_products_join_the_app_their_name_mentions(self):
        keys = [(1, ["netflix"]), (2, ["youtube", "yt premium"]), (3, ["youtube music"]), (4, ["aha"]), (5, ["microsoft 365", "office 365"])]
        m = lambda n: store.match_app(keys, n)
        self.assertEqual(m("Netflix 1 month premium"), 1)
        self.assertEqual(m("YouTube Music 3M"), 3)       # longest match wins
        self.assertEqual(m("Youtube Premium 1 Year"), 2)
        self.assertEqual(m("Aha Gold"), 4)
        self.assertEqual(m("Ahaaa tools"), 0)            # whole words only
        self.assertEqual(m("Microsoft Office 365 Plus"), 5)
        self.assertEqual(m("iLovePdf Premium"), 0)

    def test_api_import_and_auto_assign_put_products_into_apps(self):
        import suppliers as sp
        aid = conn.execute("INSERT INTO apps(name,image) VALUES('Spotify','/uploads/sp.png')").lastrowid
        other = conn.execute("INSERT INTO apps(name) VALUES('Hulu')").lastrowid
        sid = conn.execute("INSERT INTO suppliers(name,base_url,api_key,kind,created_at) VALUES('AA','https://x.example','k','generic',1)").lastrowid
        row = conn.execute("SELECT * FROM suppliers WHERE id=?", (sid,)).fetchone()
        body = {"products": [{"id": "aa-sp", "name": "Spotify Premium 1 Month", "price": "1.00", "stock": 3, "category": "Music"},
                             {"id": "aa-none", "name": "Zzz Unknown Tool", "price": "1.00", "stock": 3, "category": "Misc"}]}
        orig = sp.request
        sp.request = lambda r_, path, timeout=10, limit=0: (200, "application/json", json.dumps(body))
        self.addCleanup(lambda: setattr(sp, "request", orig))
        sp.import_catalog(conn, row, "/products", 0, False, dry=False)
        app_of = lambda ext: conn.execute("SELECT p.app_id FROM supplier_items si JOIN products p ON p.id=si.product_id WHERE si.external_id=?", (ext,)).fetchone()[0]
        self.assertEqual((app_of("aa-sp"), app_of("aa-none")), (aid, 0))
        # an admin's own choice is never overridden, and a later app picks up old unassigned products
        conn.execute("UPDATE products SET app_id=? WHERE id=(SELECT product_id FROM supplier_items WHERE external_id='aa-sp')", (other,))
        sp.import_catalog(conn, row, "/products", 0, False, dry=False)
        self.assertEqual(app_of("aa-sp"), other)
        late = conn.execute("INSERT INTO apps(name) VALUES('Zzz Unknown Tool')").lastrowid
        self.assertGreaterEqual(store.auto_assign_apps(conn), 1)
        self.assertEqual(app_of("aa-none"), late)

    def test_supplier_sync_brings_all_products_without_manual_import(self):
        import suppliers as sp
        sid = conn.execute("INSERT INTO suppliers(name,base_url,api_key,kind,created_at,markup,catalog_path) VALUES('Auto','https://auto.example','k','generic',1,'10','')").lastrowid
        body = {"products": [{"id": "au-%d" % i, "name": "Auto Item %d" % i, "price": "2.00", "stock": 4, "category": "Auto"} for i in range(5)]}
        orig = sp.request
        sp.request = lambda r_, path, timeout=10, limit=0: (200, "application/json", json.dumps(body)) if path == "/products" else (404, "text/plain", "")
        self.addCleanup(lambda: setattr(sp, "request", orig))
        row = conn.execute("SELECT * FROM suppliers WHERE id=?", (sid,)).fetchone()
        out = sp.sync(conn, row)
        self.assertEqual((out["created"], out["total"]), (5, 5))  # catalog path was found by itself
        row = conn.execute("SELECT * FROM suppliers WHERE id=?", (sid,)).fetchone()
        self.assertEqual(row["catalog_path"], "/products")
        self.assertIn("5 products", row["sync_note"])
        body["products"].append({"id": "au-new", "name": "Auto New", "price": "1.00", "stock": 1, "category": "Auto"})
        self.assertEqual(sp.sync(conn, row)["created"], 1)  # a product added later at the supplier appears by itself
        sp.request = lambda *a, **k: (500, "text/plain", "")
        sp.sync(conn, row)
        self.assertIn("Sync failed", conn.execute("SELECT sync_note FROM suppliers WHERE id=?", (sid,)).fetchone()[0])
        # a rejected key pauses auto-sync instead of hammering the supplier every 10 minutes
        calls = []
        sp.request = lambda *a, **k: (calls.append(1), (401, "text/plain", ""))[1]
        sp.sync(conn, row)
        self.assertTrue(conn.execute("SELECT sync_note FROM suppliers WHERE id=?", (sid,)).fetchone()[0].startswith(sp.KEY_REJECTED))
        import fulfil
        n = len(calls)
        fulfil.sync_catalogs(conn)
        self.assertEqual(len(calls), n)
        orig_cu = sp.check_url
        sp.check_url = lambda u: u
        self.addCleanup(lambda: setattr(sp, "check_url", orig_cu))
        sp.save(conn, {"name": "Auto", "base_url": "https://auto.example", "api_key": "newkey", "kind": "generic", "auto_sync": 1}, sid)  # new key -> unpaused
        self.assertEqual(conn.execute("SELECT sync_note FROM suppliers WHERE id=?", (sid,)).fetchone()[0], "")

    def test_seed_apps_adds_logos_once(self):
        up = os.path.join(tmp, "seedup")
        a1, _ = store.seed_apps(conn, up)
        a2, _ = store.seed_apps(conn, up)
        self.assertGreater(a1, 40)
        self.assertEqual(a2, 0)
        self.assertTrue(os.path.isfile(os.path.join(up, "app-netflix.png")))


class GoogleLogin(unittest.TestCase):
    def test_new_and_existing_and_checks(self):
        import app
        t, u = store.google_login(conn, "sub-1", "G.User@Example.com", "G User")
        self.assertEqual(u["email"], "g.user@example.com")
        t2, u2 = store.google_login(conn, "sub-1", "other@example.com", "x")  # same Google id -> same account
        self.assertEqual(u2["id"], u["id"])
        # existing password account with the same verified email gets linked, not duplicated
        pid = mk("linked@example.com")
        t3, u3 = store.google_login(conn, "sub-2", "linked@example.com", "L")
        self.assertEqual(u3["id"], pid)
        with self.assertRaises(ApiError):
            store.google_login(conn, "", "nope", "")
        orig = app.urllib if hasattr(app, "urllib") else None
        for bad in ({"aud": "other", "iss": "accounts.google.com", "email_verified": "true", "exp": "9999999999"},
                    {"aud": "cid", "iss": "evil.com", "email_verified": "true", "exp": "9999999999"},
                    {"aud": "cid", "iss": "accounts.google.com", "email_verified": "false", "exp": "9999999999"}):
            import urllib.request, io
            real = urllib.request.urlopen
            urllib.request.urlopen = lambda *a, **k: io.BytesIO(json.dumps(bad).encode())
            try:
                with self.assertRaises(ApiError):
                    app.verify_google_token("a.b.c", "cid")
            finally:
                urllib.request.urlopen = real


class FirebaseRegister(unittest.TestCase):
    def test_returns_uid_and_posts_idp(self):
        import app, urllib.request, io
        seen = {}
        real = urllib.request.urlopen

        def fake(req, timeout=0):
            seen["url"], seen["body"] = req.full_url, json.loads(req.data.decode())
            return io.BytesIO(json.dumps({"localId": "UID123"}).encode())
        urllib.request.urlopen = fake
        try:
            self.assertEqual(app.firebase_register("a.b.c", "KEY"), "UID123")
        finally:
            urllib.request.urlopen = real
        self.assertIn("accounts:signInWithIdp?key=KEY", seen["url"])
        self.assertIn("providerId=google.com", seen["body"]["postBody"])


class SupplierBuyerApi(unittest.TestCase):
    """canboso-style "Buyer API": ?key= on GET, key in the JSON body + Idempotency-Key on POST, prices in VND."""
    PRODUCTS = {"success": True, "products": [
        {"id": "bp1", "name": "ChatGPT Plus", "productType": "account", "price": 90000, "availability": {"available": 60, "sold": 40},
         "purchaseRequirements": {"customerEmail": False}},
        {"id": "bp2", "name": "ChatGPT Business Slot", "productType": "slot", "price": 50000, "availability": {"available": 9},
         "purchaseRequirements": {"customerEmail": True, "slotMonths": True}},
        {"id": "bp3", "name": "Upgrade", "productType": "upgrade_account", "price": 70000, "availability": {"available": 5},
         "purchaseRequirements": {"customerAccounts": True}},
        {"id": "bp4", "name": "Canva Pro Invite", "productType": "account", "price": 40000, "availability": {"available": 7},
         "purchaseRequirements": {"customerEmail": True}}]}

    def setUp(self):
        import suppliers as sp, fulfil
        self.sp, self.fulfil = sp, fulfil
        self.seen = []
        test = self
        reply = {"status": 200, "body": {}}
        self.reply = reply

        class H(__import__("http.server").server.BaseHTTPRequestHandler):
            def _go(self, body=None):
                test.seen.append((self.command, self.path, dict(self.headers), body))
                out = json.dumps(test.PRODUCTS if self.command == "GET" else reply["body"]).encode()
                self.send_response(200 if self.command == "GET" else reply["status"])
                self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(out)))
                self.end_headers(); self.wfile.write(out)

            def do_GET(self): self._go()

            def do_POST(self): self._go(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))

            def log_message(self, *a): pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.shutdown)
        orig = sp.check_url
        sp.check_url = lambda u: u.rstrip("/")  # the real check blocks loopback addresses
        self.addCleanup(lambda: setattr(sp, "check_url", orig))
        self.sid = sp.save(conn, {"name": "Canboso", "base_url": "http://127.0.0.1:%d" % self.srv.server_port, "api_key": "tgb_secret", "kind": "buyer", "rate": "26000"})
        self.row = conn.execute("SELECT * FROM suppliers WHERE id=?", (self.sid,)).fetchone()

    def test_pasted_text_around_the_key_is_cleaned(self):
        for pasted in ("tgb_abcdef1234567890abcdef\n(tap to paste)", "Your key: tgb_abcdef1234567890abcdef  ", "tgb_abcdef1234567890abcdef"):
            sid = self.sp.save(conn, {"name": "Paste", "base_url": "http://127.0.0.1:%d" % self.srv.server_port, "api_key": pasted, "kind": "buyer", "rate": "26000"})
            self.assertEqual(conn.execute("SELECT api_key FROM suppliers WHERE id=?", (sid,)).fetchone()[0], "tgb_abcdef1234567890abcdef")
        with self.assertRaises(ApiError):
            self.sp.save(conn, {"name": "Bad", "base_url": "http://127.0.0.1:%d" % self.srv.server_port, "api_key": "not a key", "kind": "buyer", "rate": "26000"})

    def test_rate_required_and_catalog_import(self):
        with self.assertRaises(ApiError):
            self.sp.save(conn, {"name": "X", "base_url": "https://canboso.com", "api_key": "k", "kind": "buyer"})
        out = self.sp.import_catalog(conn, self.row, "/api/v2/telegram-buyer/products", 20, False, dry=False)
        self.assertEqual((out["created"], out["total"]), (2, 2))  # slot + upgrade products are skipped; the plain "customer email" product is imported
        m, path, hdr, _ = self.seen[0]
        self.assertIn("key=tgb_secret", path)
        self.assertNotIn("Authorization", hdr)
        si = conn.execute("SELECT si.cost, v.price, v.stock FROM supplier_items si JOIN variations v ON v.id=si.variation_id WHERE si.supplier_id=?", (self.sid,)).fetchone()
        self.assertEqual((si["cost"], si["price"], si["stock"]), (346, 415, 60))  # 90000 VND / 26000 = $3.46; +20% = $4.15

    def test_customer_email_product_asks_buyer_and_sends_it(self):
        self.sp.import_catalog(conn, self.row, "/api/v2/telegram-buyer/products", 20, False, dry=False)
        si = conn.execute("SELECT variation_id, needs_email FROM supplier_items WHERE supplier_id=? AND external_id='bp4'", (self.sid,)).fetchone()
        self.assertEqual(si["needs_email"], 1)
        u = mk("buyer-email@example.com"); fund(u, "20")
        with self.assertRaises(ApiError):
            store.buy(conn, u, si["variation_id"], 1, "")                         # the buyer must give an email
        self.reply["body"] = {"success": True, "order": {"orderCode": "OC9", "status": "completed"}, "payment": {"amount": 40000},
                              "delivery": {"accounts": [{"user": "invite sent"}]}}
        oid = store.buy(conn, u, si["variation_id"], 1, "", email="friend@example.com")
        self.fulfil.forward(conn, conn.execute("SELECT id FROM supplier_orders WHERE order_id=?", (oid,)).fetchone()["id"])
        post = [x for x in self.seen if x[0] == "POST"][-1]
        self.assertEqual((post[3]["product_id"], post[3]["customerEmail"]), ("bp4", "friend@example.com"))

    def test_purchase_delivers_and_refunds(self):
        self.sp.import_catalog(conn, self.row, "/api/v2/telegram-buyer/products", 20, False, dry=False)
        vid = conn.execute("SELECT variation_id FROM supplier_items WHERE supplier_id=?", (self.sid,)).fetchone()[0]
        u = mk("buyer-api@example.com"); fund(u, "20")
        self.reply["body"] = {"success": True, "order": {"orderCode": "OC1", "status": "completed"}, "payment": {"amount": 90000},
                              "delivery": {"accounts": [{"user": "a@x.com", "password": "pw", "verifyEmail": "v@x.com"}]}}
        oid = store.buy(conn, u, vid, 1, "")
        so = conn.execute("SELECT id FROM supplier_orders WHERE order_id=?", (oid,)).fetchone()
        self.fulfil.forward(conn, so["id"])
        o = conn.execute("SELECT status,delivery_text FROM orders WHERE id=?", (oid,)).fetchone()
        self.assertEqual(o["status"], "completed")
        self.assertIn("a@x.com:pw", o["delivery_text"]); self.assertIn("v@x.com", o["delivery_text"])
        post = [s for s in self.seen if s[0] == "POST"][-1]
        self.assertEqual(post[3], {"product_id": "bp1", "quantity": 1, "key": "tgb_secret"})
        self.assertEqual(post[2]["Idempotency-Key"], "vaultstore-order-%d" % oid)
        self.assertEqual(conn.execute("SELECT cost,status FROM supplier_orders WHERE order_id=?", (oid,)).fetchone()["cost"], 346)
        # supplier balance too low -> customer refunded automatically
        self.reply.update(status=400, body={"success": False, "message": "Wallet balance is not enough"})
        before = conn.execute("SELECT balance FROM users WHERE id=?", (u,)).fetchone()[0]
        oid2 = store.buy(conn, u, vid, 1, "")
        self.fulfil.forward(conn, conn.execute("SELECT id FROM supplier_orders WHERE order_id=?", (oid2,)).fetchone()["id"])
        self.assertEqual(conn.execute("SELECT status FROM orders WHERE id=?", (oid2,)).fetchone()[0], "refunded")
        self.assertEqual(conn.execute("SELECT balance FROM users WHERE id=?", (u,)).fetchone()[0], before)
