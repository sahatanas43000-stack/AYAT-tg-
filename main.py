import os, hmac, hashlib, secrets, sqlite3, time
from functools import wraps
from flask import Flask, request, redirect, url_for, session, render_template, flash
import requests

APP = Flask(__name__)
APP.secret_key = os.environ.get("SECRET_KEY", secrets.token_hex(32))
DB_PATH = os.environ.get("DATABASE_PATH", "/tmp/ayat.db")
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
MAIN_GROUP_ID = os.environ.get("MAIN_GROUP_ID", "")
STORE_GROUP_ID = os.environ.get("STORE_GROUP_ID", "")
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "")
BRAND_NAME = os.environ.get("BRAND_NAME", "AYAT")
BRAND_FOOTER = os.environ.get("BRAND_FOOTER", "Powered by AYAT")
AUTO_DELETE_SECONDS = int(os.environ.get("AUTO_DELETE_SECONDS", "0"))

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS settings
          (key TEXT PRIMARY KEY, value TEXT NOT NULL)""")
        c.execute("""CREATE TABLE IF NOT EXISTS activity
          (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at INTEGER, event TEXT, detail TEXT)""")
        c.execute("""CREATE TABLE IF NOT EXISTS relays
          (id INTEGER PRIMARY KEY AUTOINCREMENT, store_message_id INTEGER, main_chat_id TEXT,
           main_reply_to INTEGER, created_at INTEGER)""")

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

def tg(method, payload):
    if not BOT_TOKEN:
        return {"ok": False, "description": "BOT_TOKEN is not configured"}
    try:
        r = requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/{method}", json=payload, timeout=20)
        return r.json()
    except Exception as e:
        return {"ok": False, "description": str(e)}

def admin_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not session.get("admin"):
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapped

@APP.route("/health")
def health():
    return {"status": "ok", "app": "AYAT"}

@APP.route("/", methods=["GET", "POST"])
def login():
    if session.get("admin"):
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        username = os.environ.get("ADMIN_USERNAME", "admin")
        password = os.environ.get("ADMIN_PASSWORD", "")
        supplied_user = request.form.get("username", "")
        supplied_pass = request.form.get("password", "")
        if password and hmac.compare_digest(supplied_user, username) and hmac.compare_digest(supplied_pass, password):
            session["admin"] = True
            return redirect(url_for("dashboard"))
        flash("Login failed. Check your username and password.", "error")
    return render_template("login.html", brand=BRAND_NAME)

@APP.route("/dashboard")
@admin_required
def dashboard():
    with db() as c:
        events = c.execute("SELECT * FROM activity ORDER BY id DESC LIMIT 12").fetchall()
        total = c.execute("SELECT COUNT(*) n FROM activity").fetchone()["n"]
    return render_template("dashboard.html", brand=BRAND_NAME, events=events, total=total,
        main_id=setting("main_group_id", MAIN_GROUP_ID), store_id=setting("store_group_id", STORE_GROUP_ID),
        auto_delete=setting("auto_delete_seconds", str(AUTO_DELETE_SECONDS)),
        footer=setting("brand_footer", BRAND_FOOTER))

@APP.route("/settings", methods=["POST"])
@admin_required
def settings():
    for key in ("main_group_id", "store_group_id", "brand_footer", "auto_delete_seconds"):
        value = request.form.get(key, "").strip()
        if key == "auto_delete_seconds":
            try:
                value = str(max(0, min(86400, int(value or "0"))))
            except ValueError:
                value = "0"
        save_setting(key, value)
    flash("Settings saved.", "success")
    return redirect(url_for("dashboard"))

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
    chat_id = str((msg.get("chat") or {}).get("id", ""))
    text = msg.get("text") or msg.get("caption") or ""
    from_user = msg.get("from") or {}
    # Ignore bot-originated updates; Telegram Bot API generally does not deliver bot-to-bot messages.
    if from_user.get("is_bot"):
        return {"ok": True}
    main_id = setting("main_group_id", MAIN_GROUP_ID)
    store_id = setting("store_group_id", STORE_GROUP_ID)
    if chat_id == main_id and text and not text.startswith("/"):
        result = tg("sendMessage", {"chat_id": store_id, "text": text})
        if result.get("ok"):
            store_msg_id = result["result"]["message_id"]
            with db() as c:
                c.execute("INSERT INTO relays(store_message_id,main_chat_id,main_reply_to,created_at) VALUES(?,?,?,?)",
                          (store_msg_id, chat_id, msg.get("message_id"), int(time.time())))
            log("relay_sent", f"main {chat_id} -> store {store_msg_id}")
        else:
            log("relay_error", result.get("description", "unknown"))
    elif chat_id == store_id and text:
        # Only messages actually delivered to this bot can be processed here.
        # For arbitrary third-party bot replies, use a separately authorized MTProto user session.
        with db() as c:
            relay = c.execute("SELECT * FROM relays ORDER BY id DESC LIMIT 1").fetchone()
        if relay:
            brand = setting("brand_footer", BRAND_FOOTER)
            out = f"{text}\n\n— {brand}" if brand else text
            sent = tg("sendMessage", {"chat_id": relay["main_chat_id"], "text": out})
            if sent.get("ok"):
                log("result_returned", f"store -> main {relay['main_chat_id']}")
            else:
                log("result_error", sent.get("description", "unknown"))
    return {"ok": True}

def startup():
    init_db()

startup()

if __name__ == "__main__":
    APP.run(host="0.0.0.0", port=int(os.environ.get("PORT", "10000")))
