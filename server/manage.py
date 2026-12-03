"""Admin tools.

  python3 server/manage.py create-admin you@example.com      (prompts for the password; it is not shown on screen)
  python3 server/manage.py set-password you@example.com
  python3 server/manage.py delete-user you@example.com       (account + uski orders/wallet/sessions hata deta hai)
  python3 server/manage.py seed-apps                         (60+ OTT/music/AI/VPN apps + logos into the Apps list)
  python3 server/manage.py seed-apps --categories [--show]   (old way: one hidden category per app)
  python3 server/manage.py seed-demo                         (sirf layout dekhne ke liye DEMO products)
  python3 server/manage.py migrate-sqlite /path/store.db     (purana SQLite data -> Postgres/Supabase; DATABASE_URL set ho)
  python3 server/manage.py backup-json /path/backup.json     (poora backup, SQLite ya Postgres dono se)
  python3 server/manage.py restore-json /path/backup.json    (restore into an empty database)
"""
import getpass
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import db
import store
from db import connect, ApiError


def ask_password():
    p1 = getpass.getpass("Password (at least 8 characters): ")
    if p1 != getpass.getpass("Confirm password: "):
        sys.exit("The passwords do not match")
    return p1


SKIP_TABLES = ("sessions", "password_resets")  # logins dobara karne honge


def _load(dst, data):
    """data = {table: [row-dict]} ko khaali database mein daalo (ids ke saath). SQLite aur Postgres dono par."""
    if dst.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
        sys.exit("Database mein pehle se users hain. Ye kaam sirf khaali database mein hota hai.")
    counts = {}
    with db.tx(dst):
        for tname in db._tables():
            if tname in SKIP_TABLES or tname not in data:
                continue
            rows = data[tname]
            counts[tname] = len(rows)
            for r in rows:
                cols = list(r.keys())
                sql = "INSERT INTO %s(%s) VALUES(%s)" % (tname, ",".join(cols), ",".join("?" * len(cols)))
                if tname == "settings":
                    sql += " ON CONFLICT(key) DO UPDATE SET value=excluded.value"
                dst.execute(sql, tuple(r[c] for c in cols))
        if db.USE_PG:
            for tname in sorted(db._id_tables()):
                dst.execute("SELECT setval(pg_get_serial_sequence('%s','id'), COALESCE((SELECT MAX(id) FROM %s),1), "
                            "(SELECT MAX(id) FROM %s) IS NOT NULL)" % (tname, tname, tname))
        for tname, n in counts.items():
            got = dst.execute("SELECT COUNT(*) FROM %s" % tname).fetchone()[0]
            if got != n:
                raise SystemExit("Row count mismatch (%s: %d -> %d). Some rows were not copied." % (tname, n, got))
        bad = dst.execute("SELECT COUNT(*) FROM users u WHERE u.balance <> COALESCE((SELECT SUM(delta) FROM ledger l WHERE l.user_id=u.id),0)").fetchone()[0]
    print("Loaded:", ", ".join("%s=%d" % kv for kv in counts.items() if kv[1]))
    if bad:
        print("WARNING: %d users have a balance that does not match their ledger total." % bad)


def migrate_sqlite(src_path):
    """SQLite ka poora data khaali Postgres database mein copy karo."""
    import sqlite3
    if not db.USE_PG:
        sys.exit("Set DATABASE_URL first (postgresql://...)")
    if not os.path.isfile(src_path):
        sys.exit("SQLite file not found: %s" % src_path)
    src = sqlite3.connect("file:%s?mode=ro" % src_path, uri=True)
    src.row_factory = sqlite3.Row
    data = {tn: [dict(zip(r.keys(), tuple(r))) for r in src.execute("SELECT * FROM %s" % tn).fetchall()]
            for tn in db._tables() if tn not in SKIP_TABLES}
    _load(connect(), data)


def _enc(v):
    return {"$hex": bytes(v).hex()} if isinstance(v, (bytes, bytearray)) else v


def _dec(v):
    return bytes.fromhex(v["$hex"]) if isinstance(v, dict) and "$hex" in v else v


def backup_json(path):
    """Poora database ek JSON file mein (SQLite ya Postgres, dono se). File mein password hashes aur inventory hai: private rakho."""
    import json
    conn = connect()
    data = {}
    for tn in db._tables():
        if tn in SKIP_TABLES:
            continue
        data[tn] = [{k: _enc(r[k]) for k in r.keys()} for r in conn.execute("SELECT * FROM %s" % tn).fetchall()]
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"version": 1, "tables": data}, f)
    os.chmod(path, 0o600)
    print("Backup ready:", path, "(%d tables)" % len(data))


def restore_json(path):
    import json
    with open(path) as f:
        doc = json.load(f)
    if doc.get("version") != 1:
        sys.exit("This backup file is not recognised")
    data = {tn: [{k: _dec(v) for k, v in r.items()} for r in rows] for tn, rows in doc["tables"].items()}
    _load(connect(), data)


def main():
    if len(sys.argv) > 2 and sys.argv[1] in ("migrate-sqlite", "backup-json", "restore-json"):
        db.init()
        {"migrate-sqlite": migrate_sqlite, "backup-json": backup_json, "restore-json": restore_json}[sys.argv[1]](sys.argv[2])
        return
    db.init()
    conn = connect()
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        if cmd == "create-admin" and len(sys.argv) == 3:
            store.create_user(conn, sys.argv[2], ask_password(), "Admin", is_admin=1)
            print("Admin created:", sys.argv[2])
        elif cmd == "set-password" and len(sys.argv) == 3:
            import secrets
            u = conn.execute("SELECT id FROM users WHERE email=?", (sys.argv[2].lower(),)).fetchone()
            if not u:
                sys.exit("User not found")
            pw = ask_password()
            salt = secrets.token_bytes(16)
            conn.execute("UPDATE users SET pass_hash=?, pass_salt=?, is_admin=is_admin WHERE id=?", (store._hash(pw, salt), salt, u["id"]))
            conn.execute("DELETE FROM sessions WHERE user_id=?", (u["id"],))
            print("Password updated")
        elif cmd == "delete-user" and len(sys.argv) == 3:
            u = conn.execute("SELECT id FROM users WHERE email=?", (sys.argv[2].lower(),)).fetchone()
            if not u:
                sys.exit("User not found")
            uid = u["id"]
            conn.execute("DELETE FROM supplier_orders WHERE order_id IN (SELECT id FROM orders WHERE user_id=?)", (uid,))
            conn.execute("UPDATE inventory SET order_id=NULL WHERE order_id IN (SELECT id FROM orders WHERE user_id=?)", (uid,))
            for t in ("coupon_uses", "ledger", "crypto_intents", "deposits", "orders", "sessions", "password_resets"):
                conn.execute("DELETE FROM %s WHERE user_id=?" % t, (uid,))
            conn.execute("UPDATE users SET referred_by=NULL WHERE referred_by=?", (uid,))
            conn.execute("DELETE FROM users WHERE id=?", (uid,))
            print("User deleted:", sys.argv[2])
        elif cmd == "diag":
            import time
            import store
            print("database:", "Postgres (remote)" if os.environ.get("DATABASE_URL") else "SQLite (this machine)", flush=True)
            for label, sql in (("categories", "SELECT COUNT(*) FROM categories"), ("apps", "SELECT COUNT(*) FROM apps"), ("products", "SELECT COUNT(*) FROM products"),
                               ("active products", "SELECT COUNT(*) FROM products WHERE active=1"), ("variations", "SELECT COUNT(*) FROM variations"),
                               ("supplier items", "SELECT COUNT(*) FROM supplier_items")):
                t = time.time()
                n = conn.execute(sql).fetchone()[0]
                print("%-16s %6d   (%.2fs)" % (label, n, time.time() - t), flush=True)
            for label, sql in (("products rows", "SELECT id,category_id,name,description,image,glyph,color,mode,app_id,pinned FROM products WHERE active=1"),
                               ("variations rows", "SELECT id,product_id,name,price,stock,min_qty,max_qty FROM variations WHERE active=1"),
                               ("inventory groups", "SELECT variation_id, COUNT(*) n FROM inventory WHERE status='available' GROUP BY variation_id"),
                               ("apps rows", "SELECT * FROM apps WHERE active=1")):
                t = time.time()
                rows = conn.execute(sql).fetchall()
                print("query %-17s %5d rows  %.2fs" % (label, len(rows), time.time() - t), flush=True)
            t = time.time()
            cat = store.public_catalog(conn)
            print("public_catalog: %d categories, %d products, %.2fs" % (len(cat), sum(len(c["products"]) for c in cat), time.time() - t), flush=True)
        elif cmd == "sync-suppliers":
            import time, json
            import suppliers
            for sup in conn.execute("SELECT * FROM suppliers WHERE active=1").fetchall():
                print("== %s (%s, %s)" % (sup["name"], sup["kind"], sup["base_url"]), flush=True)
                path = sup["catalog_path"] or suppliers.BUYER_CATALOG
                t = time.time()
                try:
                    st, ct, body = suppliers.request(sup, path, timeout=240, limit=25_000_000)
                except Exception as e:
                    print("download failed after %.1fs: %s" % (time.time() - t, getattr(e, "msg", e)))
                    continue
                print("download: HTTP %s, %d KB, %.1fs" % (st, len(body) // 1024, time.time() - t), flush=True)
                try:
                    j = json.loads(body)
                except ValueError:
                    print("not JSON; starts with:", body[:200].replace(sup["api_key"] or "~", "[hidden]"))
                    continue
                prods = j.get("products") if isinstance(j, dict) else j
                if isinstance(prods, list) and prods and isinstance(prods[0], dict):
                    first = {k: (v if not isinstance(v, str) else v[:60]) for k, v in prods[0].items() if k != "description"}
                    print("products in response:", len(prods), "| first product:", json.dumps(first, ensure_ascii=False)[:900])
                items = suppliers.normalize(j, False, None if str(j.get("walletCurrency", "")).upper() == "USD" else (sup["rate"] or None), sup["kind"] == "buyer") if isinstance(j, dict) else []
                print("recognised by the store:", len(items), flush=True)
                t = time.time()
                suppliers.sync(conn, sup)
                print("sync took %.1fs ->" % (time.time() - t), conn.execute("SELECT sync_note FROM suppliers WHERE id=?", (sup["id"],)).fetchone()[0])
        elif cmd == "seed-apps" and "--categories" not in sys.argv:
            added, updated = store.seed_apps(conn, db.UPLOAD_DIR)
            print("Apps added: %d, logos filled in on existing: %d. Assign products to an app in Admin > Catalog." % (added, updated))
        elif cmd == "seed-apps":
            import json, shutil
            root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "web", "assets", "apps")
            apps = json.load(open(os.path.join(root, "apps.json"), encoding="utf-8"))
            os.makedirs(db.UPLOAD_DIR, exist_ok=True)
            show = 1 if "--show" in sys.argv else 0
            added = updated = 0
            have = {r["name"].lower(): r for r in conn.execute("SELECT id,name,image FROM categories")}
            pos = (conn.execute("SELECT COALESCE(MAX(position),0) AS p FROM categories").fetchone()["p"] or 0) + 1
            for a in apps:
                fn = "app-%s.png" % a["slug"]
                shutil.copyfile(os.path.join(root, a["slug"] + ".png"), os.path.join(db.UPLOAD_DIR, fn))
                url = "/uploads/" + fn
                row = have.get(a["name"].lower())
                if row:
                    if not row["image"]:
                        conn.execute("UPDATE categories SET image=? WHERE id=?", (url, row["id"])); updated += 1
                else:
                    conn.execute("INSERT INTO categories(name,emoji,position,active,image) VALUES(?,?,?,?,?)", (a["name"], a["emoji"], pos, show, url))
                    pos += 1; added += 1
            print("Categories added: %d, icons set on existing: %d (%s)" % (added, updated, "visible" if show else "hidden - enable each in Admin > Catalog when you add products"))
        elif cmd == "seed-demo":
            seed_demo(conn)
            print("Demo data added. Hide or remove it in the admin panel before launch.")
        else:
            print(__doc__)
    except ApiError as e:
        sys.exit(e.msg)


def seed_demo(conn):
    if conn.execute("SELECT 1 FROM categories LIMIT 1").fetchone():
        sys.exit("Catalog mein pehle se data hai")
    rows = [
        ("Streaming", "🎬", [("Demo Video Plan", "play", "#7c3aed", "auto", [("1 Month", "4.80"), ("1 Year", "39.00")])]),
        ("Music", "🎧", [("Demo Music Plan", "music", "#ec4899", "auto", [("3 Month", "9.60")])]),
        ("AI Tools", "🤖", [("Demo AI Plan", "spark", "#0d9488", "manual", [("1 Month", "12.00")])]),
    ]
    for pos, (cn, em, prods) in enumerate(rows):
        cid = conn.execute("INSERT INTO categories(name,emoji,position) VALUES(?,?,?)", (cn, em, pos)).lastrowid
        for pn, glyph, color, mode, vars_ in prods:
            pid = conn.execute("INSERT INTO products(category_id,name,description,glyph,color,mode) VALUES(?,?,?,?,?,?)",
                               (cid, pn, "Demo description. Add activation steps here.", glyph, color, mode)).lastrowid
            for vn, price in vars_:
                conn.execute("INSERT INTO variations(product_id,name,price,min_qty,max_qty,stock) VALUES(?,?,?,?,?,?)",
                             (pid, vn, db.to_cents(price), 1, 3, 5 if mode == "manual" else 0))


if __name__ == "__main__":
    main()
