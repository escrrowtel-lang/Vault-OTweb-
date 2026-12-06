"""AI promo video generator (admin only) - Agnes AI video API.

Verified against the official docs (wiki.agnes-ai.com/en/docs/agnes-video-25.md and ...-25-flash.md):
  - Base URL   https://apihub.agnes-ai.com
  - Auth       Authorization: Bearer <key>
  - Create     POST /v1/videos   {model, prompt, mode(text|keyframe|reference), seconds "4".."12", size, aspect_ratio, images[], seed, n:1}
  - Poll       GET  /agnesapi?video_id=<video_id>&model_name=<model>   -> status queued|in_progress|completed|failed, progress 0-100, url, error.message
  - Models     agnes-video-2.5 (720P/1080P/1K/2K), agnes-video-2.5-flash (720P only, max 5 reference images)
  - aspect     21:9 16:9 4:3 1:1 3:4 9:16   (4:5 does NOT exist in the API)
The old agnes-video-v2.0 was retired on 2026-09-25 and is not used.

The API key lives only in the settings table (or the AGNES_API_KEY environment variable). It is never sent to the browser
and never written to a log or an error message.
"""
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import db
import store
from db import ApiError, get_settings, tx

BASE = "https://apihub.agnes-ai.com"
MODELS = {
    "agnes-video-2.5": {"label": "Agnes Video 2.5 (best quality)", "sizes": ["720P", "1080P", "1K", "2K"], "max_images": 8},
    "agnes-video-2.5-flash": {"label": "Agnes Video 2.5 Flash (fast, 720P only)", "sizes": ["720P"], "max_images": 5},
}
ASPECTS = [("9:16", "9:16 Reels / Shorts / Stories"), ("1:1", "1:1 Square post"), ("3:4", "3:4 Portrait (closest to 4:5)"), ("16:9", "16:9 Landscape")]
SECONDS = [str(i) for i in range(4, 13)]
ACTIVE = ("queued", "in_progress")
VIDEO_DIR = os.environ.get("VAULT_VIDEOS", os.path.join(os.path.dirname(db.UPLOAD_DIR), "videos"))
MAX_CACHE = 300 * 1024 * 1024
KEY_ENV = "AGNES_API_KEY"
DEFAULT_SITE = "https://vaultott.isroot.in/"


# ------------------------------------------------------------------ provider
def api_key(settings):
    return (settings.get("agnes_api_key") or "").strip() or os.environ.get(KEY_ENV, "").strip()


def _call(key, method, path, body=None, timeout=30):
    """-> (http status, parsed json or {}). The key only ever goes into the Authorization header."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Authorization", "Bearer " + key)
    req.add_header("Accept", "application/json")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            code, raw = resp.status, resp.read(2_000_000)
    except urllib.error.HTTPError as e:
        code, raw = e.code, e.read(200_000)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ApiError(502, "Could not reach the Agnes AI API (%s)" % type(e).__name__)
    try:
        out = json.loads(raw.decode("utf-8", "replace") or "{}")
    except ValueError:
        out = {}
    return code, out if isinstance(out, dict) else {}


def _msg(out):
    """Provider error text, shortened. The key can never be in it (we never echo requests)."""
    e = out.get("error")
    m = e.get("message") if isinstance(e, dict) else (e if isinstance(e, str) else out.get("message") or out.get("detail") or "")
    return str(m or "")[:200]


def _fail_text(code, out):
    m = _msg(out)
    if code in (401, 403):
        return "The API key was rejected (HTTP %d). Check the key, or that it has access to the video models." % code
    if code == 402:
        return "Agnes AI says there is not enough balance / quota (HTTP 402)."
    if code == 503:
        return "Agnes AI's video queue is full right now (HTTP 503). This is on their side: wait a few minutes and press Generate again."
    if code == 429:
        return "Agnes AI rate limit reached (HTTP 429). Wait a minute and try again."
    return "Agnes AI error HTTP %d%s" % (code, (": " + m) if m else "")


def test_connection(conn):
    """The docs have no key-check endpoint. So send a request that is invalid on purpose: it is rejected before any task or billing
    exists. A bad key answers 401/403, a good key reaches validation and answers 400."""
    s = get_settings(conn)
    key = api_key(s)
    if not key:
        return False, "No API key saved yet."
    try:
        code, out = _call(key, "POST", "/v1/videos", {"model": "agnes-video-2.5-flash", "prompt": "connection test", "mode": "text", "size": "INVALID"}, 20)
    except ApiError as e:
        return _note(conn, False, e.msg)
    if code in (400, 422):
        return _note(conn, True, "Connected. The API key is accepted.")
    if code in (200, 201, 202):
        return _note(conn, True, "Connected. The API key is accepted.")
    if code == 402:
        return _note(conn, True, "Key accepted, but the account has no balance / quota left.")
    return _note(conn, False, _fail_text(code, out))


def _note(conn, ok, msg):
    with tx(conn):
        conn.execute("INSERT INTO settings(key,value) VALUES('x_aivideo_status',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     ("%d|%d|%s" % (1 if ok else 0, int(time.time()), msg),))
    return ok, msg


def status_note(settings):
    v = settings.get("x_aivideo_status") or ""
    p = v.split("|", 2)
    if len(p) != 3:
        return None
    try:
        return {"ok": p[0] == "1", "at": int(p[1]), "message": p[2]}
    except ValueError:
        return None


# ------------------------------------------------------------------ prompt + brand assets
def _site(url, settings):
    url = (url or settings.get("site_url") or DEFAULT_SITE).strip()
    if not re.match(r"^https?://[A-Za-z0-9.-]+(:\d+)?(/\S*)?$", url):
        raise ApiError(400, "Website URL must look like https://example.com/")
    return url.rstrip("/") + "/"


def _asset(base, path):
    """Public https URL of one of our own pictures (Agnes downloads it, so it has to be reachable from the internet)."""
    path = (path or "").strip()
    if not path.startswith("/") or ".." in path or not re.search(r"\.(png|jpe?g|webp)$", path, re.I):
        return ""
    return base.rstrip("/") + path


def brand_assets(conn):
    """Apps (with their logo pictures) the admin can feature in a video."""
    out = []
    for a in conn.execute("SELECT id,name,image FROM apps WHERE active=1 AND image<>'' ORDER BY pinned DESC,position,id").fetchall():
        if _asset("https://x", a["image"]):
            out.append({"id": a["id"], "name": a["name"], "image": a["image"]})
    return out


def _price_line(conn, app_id):
    r = conn.execute("SELECT MIN(v.price) p FROM variations v JOIN products p ON p.id=v.product_id WHERE p.app_id=? AND p.active=1 AND v.active=1", (app_id,)).fetchone()
    return (r["p"] or 0) / 100 if r and r["p"] else None


def build_prompt(conn, settings, base, brief, app_ids, use_hero, max_images):
    """Brand brief + real catalog data + the admin's own idea -> one English prompt, and the list of reference pictures."""
    imgs, lines = [], []
    logo = _asset(base, "/assets/logo.png")
    imgs.append(logo)
    lines.append("<Picture 1> is the Vault Store logo: show it clearly and unchanged at the start and the end.")
    apps = {a["id"]: a for a in conn.execute("SELECT id,name,image FROM apps WHERE active=1").fetchall()}
    feat = []
    for aid in app_ids[: max(0, max_images - 1 - (1 if use_hero else 0))]:
        a = apps.get(aid)
        url = _asset(base, a["image"]) if a else ""
        if not url:
            continue
        imgs.append(url)
        price = _price_line(conn, aid)
        feat.append("<Picture %d> = %s%s" % (len(imgs), a["name"], (", plans from $%.2f" % price) if price is not None else ""))
    if feat:
        lines.append("Real products sold in the store (use these exact app logos as tiles): " + "; ".join(feat) + ".")
    if use_hero and len(imgs) < max_images:
        imgs.append(_asset(base, "/assets/hero.jpg"))
        lines.append("<Picture %d> is a picture of the website hero; use it as a screen/backdrop shot." % len(imgs))
    host = urllib.parse.urlparse(base).netloc
    text = ("Premium promotional video for %s, a digital subscription store (OTT, music and software subscriptions at low prices). "
            "Brand look: dark navy and black backgrounds, electric blue glow and accents, silver typography and metallic highlights; sleek, modern, cinematic motion graphics. "
            "%s Ending call to action text: \"%s\". Do not invent products, prices or logos beyond the ones given. Creative direction: %s"
            % (settings.get("store_name") or "Vault Store", " ".join(lines), host, brief))
    return text[:3800], imgs


# ------------------------------------------------------------------ jobs
def create(conn, user_id, body):
    s = get_settings(conn)
    if s.get("aivideo_enabled") != "1":
        raise ApiError(400, "The AI Video Generator is switched off. Enable it first.")
    key = api_key(s)
    if not key:
        raise ApiError(400, "Save your Agnes AI API key first.")
    brief = re.sub(r"\s+", " ", str(body.get("prompt") or "")).strip()
    if len(brief) < 5 or len(brief) > 1500:
        raise ApiError(400, "Write a video prompt (5 to 1500 characters).")
    model = str(body.get("model") or "agnes-video-2.5-flash")
    if model not in MODELS:
        raise ApiError(400, "Unknown model")
    size = str(body.get("size") or "720P")
    if size not in MODELS[model]["sizes"]:
        raise ApiError(400, "%s supports only: %s" % (model, ", ".join(MODELS[model]["sizes"])))
    aspect = str(body.get("aspect_ratio") or "9:16")
    if aspect not in dict(ASPECTS):
        raise ApiError(400, "Unsupported aspect ratio")
    seconds = str(body.get("seconds") or "8")
    if seconds not in SECONDS:
        raise ApiError(400, "Duration must be 4 to 12 seconds")
    base = _site(body.get("site_url"), s)
    ids = []
    for x in (body.get("app_ids") or [])[:12]:
        try:
            ids.append(int(x))
        except (TypeError, ValueError):
            pass
    if conn.execute("SELECT COUNT(*) n FROM ai_videos WHERE status IN ('queued','in_progress') AND created_at>?", (int(time.time()) - 3600,)).fetchone()["n"] >= 3:
        raise ApiError(429, "3 videos are already being generated. Wait for one to finish.")
    full, imgs = build_prompt(conn, s, base, brief, ids, bool(body.get("use_hero")), MODELS[model]["max_images"])
    req = {"model": model, "prompt": full, "mode": "reference", "seconds": seconds, "size": size, "aspect_ratio": aspect, "images": imgs, "n": 1}
    code, out = _call(key, "POST", "/v1/videos", req, 45)
    if code >= 400 and out is not None and "images" in _msg(out).lower():
        # the pictures could not be fetched (private site, wrong URL): fall back to a text-only video rather than failing
        req.update(mode="text")
        req.pop("images")
        req["prompt"] = full.replace("<Picture 1>", "the Vault Store logo")
        code, out = _call(key, "POST", "/v1/videos", req, 45)
    if code >= 400:
        raise ApiError(502 if code >= 500 else 400, _fail_text(code, out))
    vid = str(out.get("video_id") or out.get("id") or "")
    if not vid:
        raise ApiError(502, "Agnes AI did not return a video_id")
    with tx(conn):
        cur = conn.execute("INSERT INTO ai_videos(user_id,prompt,full_prompt,site_url,model,mode,seconds,size,aspect_ratio,status,progress,remote_id,created_at) "
                           "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (user_id, brief, full, base, model, req["mode"], seconds, size, aspect, "queued", 0, vid[:120], int(time.time())))
        store.audit(conn, user_id, "aivideo_create", "%s %ss %s" % (model, seconds, aspect))
    return cur.lastrowid


def refresh(conn, row):
    """Ask Agnes about one unfinished video (at most once every 2 seconds per video) and save what it says."""
    if row["status"] not in ACTIVE:
        return row
    now = int(time.time())
    if now - row["polled_at"] < 2:
        return row
    key = api_key(get_settings(conn))
    status, progress, url, err = row["status"], row["progress"], row["url"], row["error"]
    if now - row["created_at"] > 3600:
        status, err = "failed", "Timed out after 1 hour"
    elif key:
        try:
            code, out = _call(key, "GET", "/agnesapi?video_id=%s&model_name=%s" % (urllib.parse.quote(row["remote_id"]), urllib.parse.quote(row["model"])), None, 25)
        except ApiError:
            code, out = 0, {}
        if isinstance(out.get("video"), dict):
            out = out["video"]
        if code == 200:
            st = str(out.get("status") or "").lower()
            if st == "completed" and out.get("url"):
                status, progress, url = "completed", 100, str(out["url"])[:2000]
            elif st == "failed":
                status, err = "failed", (_msg(out) or "Generation failed")
            elif st in ("queued", "in_progress"):
                status = st
                try:
                    progress = max(0, min(99, int(float(out.get("progress") or 0))))
                except (TypeError, ValueError):
                    pass
        elif code in (401, 403, 404):
            status, err = "failed", _fail_text(code, out)
    with tx(conn):
        conn.execute("UPDATE ai_videos SET status=?,progress=?,url=?,error=?,polled_at=?,completed_at=? WHERE id=?",
                     (status, progress, url, (err or "")[:300], now, now if status in ("completed", "failed") else 0, row["id"]))
    if status == "completed" and not row["local_file"]:
        threading.Thread(target=_cache, args=(row["id"], url), daemon=True).start()
    return conn.execute("SELECT * FROM ai_videos WHERE id=?", (row["id"],)).fetchone()


def _cache(vid, url):
    """Keep our own copy of the finished video (provider links may expire). Best effort, size capped, https only."""
    if not url.startswith("https://"):
        return
    conn = None
    try:
        os.makedirs(VIDEO_DIR, exist_ok=True)
        name = "v%d.mp4" % vid
        path = os.path.join(VIDEO_DIR, name)
        total = 0
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "VaultStore"}), timeout=60) as r, open(path + ".part", "wb") as f:
            while True:
                chunk = r.read(262144)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_CACHE:
                    raise OSError("too large")
                f.write(chunk)
        os.replace(path + ".part", path)
        conn = db.connect()
        with tx(conn):
            conn.execute("UPDATE ai_videos SET local_file=? WHERE id=?", (name, vid))
    except Exception as e:  # noqa
        sys.stderr.write("aivideo cache failed for %d: %s\n" % (vid, type(e).__name__))
        try:
            os.remove(os.path.join(VIDEO_DIR, "v%d.mp4.part" % vid))
        except OSError:
            pass
    finally:
        if conn:
            conn.close()


def public(row):
    """What the browser may see (never the key; the remote id is harmless but not needed)."""
    d = {k: row[k] for k in ("id", "prompt", "site_url", "model", "mode", "seconds", "size", "aspect_ratio", "status", "progress", "error", "created_at", "completed_at")}
    d["ready"] = row["status"] == "completed"
    d["has_file"] = bool(row["local_file"])
    d["url"] = row["url"] if row["status"] == "completed" and not row["local_file"] else ""
    return d


def delete(conn, user_id, vid):
    row = conn.execute("SELECT * FROM ai_videos WHERE id=?", (vid,)).fetchone()
    if not row:
        raise ApiError(404, "Video not found")
    with tx(conn):
        conn.execute("DELETE FROM ai_videos WHERE id=?", (vid,))
        store.audit(conn, user_id, "aivideo_delete", str(vid))
    if row["local_file"]:
        try:
            os.remove(os.path.join(VIDEO_DIR, os.path.basename(row["local_file"])))
        except OSError:
            pass
