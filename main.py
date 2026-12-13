import os, hmac, secrets, sqlite3, time, threading
from functools import wraps
from flask import (Flask, request, redirect, url_for, session, render_template, flash, jsonify, abort)
from werkzeug.middleware.proxy_fix import ProxyFix
import requests

import userbot

APP = Flask(__name__)
APP.wsgi_app = ProxyFix(APP.wsgi_app, x_for=1, x_proto=1, x_host=1)
APP.secret_key = os.environ.get("SECRET_KEY", secrets.token_hex(32))
APP.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "1") == "1",
    PERMANENT_SESSION_LIFETIME=60 * 60 * 12,
)
DB_PATH = os.environ.get("DATABASE_PATH", "/tmp/ayat.db")
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
MAIN_GROUP_ID = os.environ.get("MAIN_GROUP_ID", "")
STORE_GROUP_ID = os.environ.get("STORE_GROUP_ID", "")
STORE_BOT_USERNAME = os.environ.get("STORE_BOT_USERNAME", "")
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "")
BRAND_NAME = os.environ.get("BRAND_NAME", "AYAT")
BRAND_FOOTER = os.environ.get("BRAND_FOOTER", "Powered by AYAT")
AUTO_DELETE_SECONDS = int(os.environ.get("AUTO_DELETE_SECONDS", "0") or 0)
STARTED_AT = int(time.time())
OWN_BOT_ID = int(BOT_TOKEN.split(":")[0]) if BOT_TOKEN.split(":")[0].isdigit() else 0

# ------------------------------------------------------------------ storage

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        c.execute("""CREATE TABLE IF NOT EXISTS activity
          (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at INTEGER, event TEXT, detail TEXT)""")
        c.execute("""CREATE TABLE IF NOT EXISTS relays
          (id INTEGER PRIMARY KEY AUTOINCREMENT, store_message_id INTEGER, main_chat_id TEXT,
           main_reply_to INTEGER, created_at INTEGER)""")
        c.execute("""CREATE TABLE IF NOT EXISTS results
          (store_msg_id INTEGER PRIMARY KEY, main_chat_id TEXT, main_msg_id INTEGER, created_at INTEGER)""")

def setting(key, default=""):
    with db() as c:
        row = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default

def save_setting(key, value):
    with db() as c:
        c.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  (key, value))

def log(event, detail=""):
    with db() as c:
        c.execute("INSERT INTO activity(created_at,event,detail) VALUES(?,?,?)",
                  (int(time.time()), event, str(detail)[:500]))
        c.execute("DELETE FROM activity WHERE id NOT IN (SELECT id FROM activity ORDER BY id DESC LIMIT 500)")

# ----------------------------------------------------------------- telegram

_RESOLVED = {}

def _norm_ref(v):
    v = (v or "").strip()
    for prefix in ("https://t.me/", "http://t.me/", "t.me/"):
        if v.startswith(prefix):
            v = v[len(prefix):]
    v = v.split("/")[0].split("?")[0]
    if v and not v.lstrip("-").isdigit() and not v.startswith("@"):
        v = "@" + v
    return v

def gid(key, env_default=""):
    """Group id setting; accepts a numeric id, @username or t.me link (resolved via getChat)."""
    ref = _norm_ref(setting(key, env_default))
    if not ref or ref.lstrip("-").isdigit():
        return ref
    if ref in _RESOLVED:
        return _RESOLVED[ref]
    r = tg("getChat", {"chat_id": ref})
    if r.get("ok"):
        _RESOLVED[ref] = str(r["result"]["id"])
        return _RESOLVED[ref]
    return ""

def tg(method, payload=None, files=None):
    if not BOT_TOKEN:
        return {"ok": False, "description": "BOT_TOKEN is not configured"}
    try:
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/{method}"
        if files:
            r = requests.post(url, data=payload or {}, files=files, timeout=60)
        else:
            r = requests.post(url, json=payload or {}, timeout=20)
        return r.json()
    except Exception as e:
        return {"ok": False, "description": str(e)}

def _footer(text):
    brand = setting("brand_footer", BRAND_FOOTER)
    suffix = f"\n\n— {brand}" if brand else ""
    return (text[: 4096 - len(suffix)] + suffix) if text else suffix.strip()

def _schedule_delete(chat_id, message_id):
    try:
        seconds = int(setting("auto_delete_seconds", str(AUTO_DELETE_SECONDS)) or 0)
    except ValueError:
        seconds = 0
    if seconds > 0:
        t = threading.Timer(seconds, lambda: tg("deleteMessage", {"chat_id": chat_id, "message_id": message_id}))
        t.daemon = True
        t.start()

def relay_to_store(msg):
    """Main Group -> Store Group."""
    main_id = gid("main_group_id", MAIN_GROUP_ID)
    store_id = gid("store_group_id", STORE_GROUP_ID)
    chat_id = str((msg.get("chat") or {}).get("id", ""))
    text = msg.get("text") or ""
    if not (main_id and store_id and chat_id == main_id and text and not text.startswith("/")):
        return
    result = tg("sendMessage", {"chat_id": store_id, "text": text})
    if result.get("ok"):
        store_msg_id = result["result"]["message_id"]
        with db() as c:
            c.execute("INSERT INTO relays(store_message_id,main_chat_id,main_reply_to,created_at) VALUES(?,?,?,?)",
                      (store_msg_id, chat_id, msg.get("message_id"), int(time.time())))
        log("relay_sent", f"main {chat_id} -> store #{store_msg_id}: {text[:80]}")
        _schedule_delete(store_id, store_msg_id)
    else:
        log("relay_error", result.get("description", "unknown"))

def _find_relay(reply_to_store_id):
    with db() as c:
        if reply_to_store_id:
            row = c.execute("SELECT * FROM relays WHERE store_message_id=?", (reply_to_store_id,)).fetchone()
            if row:
                return row
        return c.execute("SELECT * FROM relays ORDER BY id DESC LIMIT 1").fetchone()

def return_result(data):
    """Store Group -> Main Group (text, photo or document)."""
    relay = _find_relay(data.get("reply_to"))
    if not relay:
        log("result_skipped", "no pending request to attach this result to")
        return
    chat_id = relay["main_chat_id"]
    reply = {"reply_to_message_id": relay["main_reply_to"], "allow_sending_without_reply": True} if relay["main_reply_to"] else {}
    media = data.get("media") or {}
    kind = media.get("kind")
    text = data.get("text", "")
    if kind in ("photo", "document") and media.get("bytes"):
        method, field = ("sendPhoto", "photo") if kind == "photo" else ("sendDocument", "document")
        payload = {"chat_id": chat_id, "caption": _footer(text)[:1024]}
        payload.update({k: str(v) for k, v in reply.items()})
        sent = tg(method, payload, files={field: (media.get("name") or "file", media["bytes"])})
    elif kind == "too_big":
        sent = tg("sendMessage", {"chat_id": chat_id, "text": _footer(text or "(file too large to relay)"), **reply})
    elif text:
        sent = tg("sendMessage", {"chat_id": chat_id, "text": _footer(text), **reply})
    else:
        return
    if sent.get("ok"):
        with db() as c:
            c.execute("INSERT OR REPLACE INTO results(store_msg_id,main_chat_id,main_msg_id,created_at) VALUES(?,?,?,?)",
                      (data.get("msg_id"), chat_id, sent["result"]["message_id"], int(time.time())))
        log("result_returned", f"store #{data.get('msg_id')} -> main {chat_id}")
    else:
        log("result_error", sent.get("description", "unknown"))

def edit_result(data):
    """The store bot edited a message we already returned: mirror the edit."""
    with db() as c:
        row = c.execute("SELECT * FROM results WHERE store_msg_id=?", (data.get("msg_id"),)).fetchone()
    if not row or not data.get("text"):
        return
    res = tg("editMessageText", {"chat_id": row["main_chat_id"], "message_id": row["main_msg_id"], "text": _footer(data["text"])})
    if not res.get("ok") and "not modified" not in str(res.get("description", "")):
        # Photo/document messages carry captions instead of text
        res = tg("editMessageCaption", {"chat_id": row["main_chat_id"], "message_id": row["main_msg_id"],
                                        "caption": _footer(data["text"])[:1024]})
    if res.get("ok"):
        log("result_edited", f"store #{data.get('msg_id')} edit mirrored")

def _store_id_int():
    value = gid("store_group_id", STORE_GROUP_ID)
    try:
        return int(value)
    except ValueError:
        return None

def _store_bot():
    return setting("store_bot_username", STORE_BOT_USERNAME)

# ------------------------------------------------------------------- security

_FAILS = {}
MAX_FAILS, LOCK_SECONDS = 5, 15 * 60

def _locked(ip):
    rec = _FAILS.get(ip)
    return bool(rec and rec["until"] > time.time())

def _fail(ip):
    rec = _FAILS.setdefault(ip, {"n": 0, "until": 0})
    rec["n"] += 1
    if rec["n"] >= MAX_FAILS:
        rec["until"] = time.time() + LOCK_SECONDS
        rec["n"] = 0

def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return session["csrf"]

APP.jinja_env.globals["csrf_token"] = csrf_token

def admin_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not session.get("admin"):
            if request.path.startswith("/api/") or request.method == "POST":
                return jsonify({"ok": False, "error": "login required"}), 401
            return redirect(url_for("login"))
        if request.method == "POST":
            sent = request.form.get("csrf") or request.headers.get("X-CSRF-Token", "")
            if not hmac.compare_digest(sent, session.get("csrf", "")):
                abort(400)
        return fn(*args, **kwargs)
    return wrapped

# --------------------------------------------------------------------- routes

@APP.route("/health")
def health():
    return {"status": "ok", "app": "AYAT"}

@APP.route("/", methods=["GET", "POST"])
def login():
    if session.get("admin"):
        return redirect(url_for("dashboard"))
    ip = request.remote_addr or "?"
    if request.method == "POST":
        if _locked(ip):
            flash("Too many attempts. Try again in a few minutes.", "error")
            return render_template("login.html", brand=BRAND_NAME), 429
        username = os.environ.get("ADMIN_USERNAME", "admin")
        password = os.environ.get("ADMIN_PASSWORD", "")
        u, p = request.form.get("username", ""), request.form.get("password", "")
        ok_user = hmac.compare_digest(u.encode(), username.encode())
        ok_pass = hmac.compare_digest(p.encode(), password.encode())
        if password and ok_user and ok_pass:
            _FAILS.pop(ip, None)
            session.clear()
            session.permanent = True
            session["admin"] = True
            csrf_token()
            log("login", f"admin signed in from {ip}")
            return redirect(url_for("dashboard"))
        _fail(ip)
        time.sleep(0.6)
        flash("Login failed. Check your username and password.", "error")
    return render_template("login.html", brand=BRAND_NAME)

_CACHE = {}

def _cached(key, ttl, fn):
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    val = fn()
    _CACHE[key] = (time.time(), val)
    return val

def _bot_info():
    if not BOT_TOKEN:
        return {"ok": False, "error": "BOT_TOKEN is not set"}
    r = tg("getMe")
    if r.get("ok"):
        return {"ok": True, "username": r["result"].get("username", "")}
    return {"ok": False, "error": r.get("description", "unknown")}

def _webhook_info():
    if not BOT_TOKEN:
        return {"ok": False, "url": "", "error": "BOT_TOKEN is not set"}
    r = tg("getWebhookInfo")
    if not r.get("ok"):
        return {"ok": False, "url": "", "error": r.get("description", "unknown")}
    res = r["result"]
    return {"ok": bool(res.get("url")), "url": res.get("url", ""), "pending": res.get("pending_update_count", 0),
            "error": res.get("last_error_message", "")}

def status_payload():
    now = int(time.time())
    with db() as c:
        events = [dict(r) for r in c.execute("SELECT created_at,event,detail FROM activity ORDER BY id DESC LIMIT 40")]
        one = lambda q, *a: c.execute(q, a).fetchone()[0]
        stats = {
            "relays": one("SELECT COUNT(*) FROM activity WHERE event='relay_sent'"),
            "results": one("SELECT COUNT(*) FROM activity WHERE event='result_returned'"),
            "errors": one("SELECT COUNT(*) FROM activity WHERE event LIKE '%error%'"),
            "today": one("SELECT COUNT(*) FROM activity WHERE event='relay_sent' AND created_at>?", now - 86400),
        }
    main_id = gid("main_group_id", MAIN_GROUP_ID)
    store_id = gid("store_group_id", STORE_GROUP_ID)
    return {
        "now": now, "uptime": now - STARTED_AT, "stats": stats, "events": events,
        "bot": _cached("bot", 30, _bot_info),
        "webhook": _cached("hook", 15, _webhook_info),
        "userbot": dict(userbot.STATE, configured=userbot.configured()),
        "groups": {"main": bool(main_id), "store": bool(store_id)},
    }

@APP.route("/dashboard")
@admin_required
def dashboard():
    return render_template("dashboard.html", brand=BRAND_NAME, initial=status_payload(),
        main_id=setting("main_group_id", MAIN_GROUP_ID), store_id=setting("store_group_id", STORE_GROUP_ID),
        store_bot=_store_bot(), auto_delete=setting("auto_delete_seconds", str(AUTO_DELETE_SECONDS)),
        footer=setting("brand_footer", BRAND_FOOTER))

@APP.route("/api/status")
@admin_required
def api_status():
    return jsonify(status_payload())

@APP.route("/settings", methods=["POST"])
@admin_required
def settings():
    for key in ("main_group_id", "store_group_id", "store_bot_username", "brand_footer", "auto_delete_seconds"):
        value = request.form.get(key, "").strip()
        if key == "auto_delete_seconds":
            try:
                value = str(max(0, min(86400, int(value or "0"))))
            except ValueError:
                value = "0"
        save_setting(key, value)
    log("settings_saved", "settings updated from the admin panel")
    flash("Settings saved.", "success")
    return redirect(url_for("dashboard"))

@APP.route("/admin/webhook", methods=["POST"])
@admin_required
def admin_webhook():
    url = request.url_root.rstrip("/").replace("http://", "https://") + "/telegram/webhook"
    payload = {"url": url, "allowed_updates": ["message", "edited_message"], "drop_pending_updates": False}
    if WEBHOOK_SECRET:
        payload["secret_token"] = WEBHOOK_SECRET
    r = tg("setWebhook", payload)
    _CACHE.pop("hook", None)
    log("webhook_set" if r.get("ok") else "webhook_error", r.get("description", url))
    return jsonify({"ok": bool(r.get("ok")), "message": r.get("description", "Webhook set"), "url": url})

@APP.route("/admin/test", methods=["POST"])
@admin_required
def admin_test():
    main_id = gid("main_group_id", MAIN_GROUP_ID)
    if not main_id:
        return jsonify({"ok": False, "message": "Main Group ID is not set"})
    r = tg("sendMessage", {"chat_id": main_id, "text": f"✅ {BRAND_NAME} test message — the bot can post here."})
    log("test_sent" if r.get("ok") else "test_error", r.get("description", "test message sent"))
    return jsonify({"ok": bool(r.get("ok")), "message": r.get("description", "Test message sent")})

@APP.route("/admin/resolve", methods=["POST"])
@admin_required
def admin_resolve():
    q = (request.form.get("q") or "").strip()
    for prefix in ("https://t.me/", "http://t.me/", "t.me/"):
        if q.startswith(prefix):
            q = q[len(prefix):]
    q = q.split("/")[0].split("?")[0]
    if q and not q.startswith("@") and not q.lstrip("-").isdigit():
        q = "@" + q
    if not q:
        return jsonify({"ok": False, "message": "Enter a public @username or t.me link"})
    r = tg("getChat", {"chat_id": q})
    if r.get("ok"):
        chat = r["result"]
        return jsonify({"ok": True, "id": str(chat["id"]), "title": chat.get("title") or chat.get("username") or "",
                        "type": chat.get("type", "")})
    return jsonify({"ok": False, "message": r.get("description", "not found")})

@APP.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))

@APP.route("/telegram/webhook", methods=["POST"])
def telegram_webhook():
    if WEBHOOK_SECRET and request.headers.get("X-Telegram-Bot-Api-Secret-Token") != WEBHOOK_SECRET:
        return "forbidden", 403
    update = request.get_json(silent=True) or {}
    msg = update.get("message") or update.get("edited_message")
    if not msg:
        return {"ok": True}
    from_user = msg.get("from") or {}
    if from_user.get("is_bot"):
        return {"ok": True}
    chat_id = str((msg.get("chat") or {}).get("id", ""))
    store_id = gid("store_group_id", STORE_GROUP_ID)
    main_id = gid("main_group_id", MAIN_GROUP_ID)
    if chat_id == main_id and "message" in update:
        relay_to_store(msg)
    elif chat_id == store_id and userbot.STATE["status"] != "online":
        # Fallback when the userbot is not running: only human messages reach the Bot API.
        text = msg.get("text") or msg.get("caption") or ""
        if text:
            return_result({"text": text, "msg_id": msg.get("message_id"),
                           "reply_to": (msg.get("reply_to_message") or {}).get("message_id")})
    return {"ok": True}

def startup():
    init_db()
    userbot.start(on_message=return_result, on_edit=edit_result, get_store_id=_store_id_int,
                  get_store_bot=_store_bot, own_bot_id=OWN_BOT_ID)

startup()

if __name__ == "__main__":
    APP.run(host="0.0.0.0", port=int(os.environ.get("PORT", "10000")))
