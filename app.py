import os, sqlite3, base64, json, secrets, re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from email.message import EmailMessage
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, session, flash, g, jsonify
import requests
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
except ImportError:
    pass
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

try:
    import psycopg
except ImportError:
    psycopg = None


class HybridRow(dict):
    """Row compatible with the app's existing SQLite-style name and index access."""
    def __init__(self, columns, values):
        super().__init__(zip(columns, values))
        self._values = tuple(values)

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)


def hybrid_row_factory(cursor):
    if cursor.description is None:
        return None

    columns = [col.name for col in cursor.description]

    def make_row(values):
        return HybridRow(columns, values)

    return make_row


class PGConnectionAdapter:
    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, params=None):
        # The application was written around SQLite's ? placeholders. PostgreSQL uses %s.
        sql = sql.replace("?", "%s")
        return self._conn.execute(sql, params or ())

    def commit(self):
        return self._conn.commit()

    def rollback(self):
        return self._conn.rollback()

    def close(self):
        return self._conn.close()


def pg_connect():
    if not psycopg:
        raise RuntimeError("psycopg is required when DATABASE_URL is configured.")
    return PGConnectionAdapter(psycopg.connect(os.environ["DATABASE_URL"], row_factory=hybrid_row_factory))


def using_postgres():
    return bool(os.environ.get("DATABASE_URL", "").strip())

APP_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_DIR = os.path.join(APP_DIR, "static", "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)
ALLOWED_IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "gif"}
DB_PATH = os.path.join(APP_DIR, "swahilibridge.db")
# Kenya-only activation fee. Payment remains simulated in this demo build.
ACTIVATION_FEE_KES = 500
ENGLISH_SPEAKING_COUNTRIES = [
    "Antigua and Barbuda", "Australia", "Bahamas", "Barbados", "Belize",
    "Botswana", "Burundi", "Cameroon", "Canada", "Dominica", "Eswatini",
    "Fiji", "Gambia", "Ghana", "Grenada", "Guyana", "India", "Ireland",
    "Jamaica", "Kenya", "Lesotho", "Liberia", "Malawi", "Malta", "Mauritius",
    "Namibia", "Nauru", "New Zealand", "Nigeria", "Pakistan", "Papua New Guinea",
    "Philippines", "Rwanda", "Saint Kitts and Nevis", "Saint Lucia",
    "Saint Vincent and the Grenadines", "Seychelles", "Sierra Leone",
    "Singapore", "Solomon Islands", "South Africa", "South Sudan", "Sudan",
    "Tanzania", "Trinidad and Tobago", "Uganda", "United Kingdom",
    "United States", "Vanuatu", "Zambia", "Zimbabwe"
]

def get_activation_fee_kes():
    """Read the admin-configured activation fee, defaulting to KSh 500."""
    try:
        row = db().execute("SELECT setting_value FROM app_settings WHERE setting_key='activation_fee_kes'").fetchone()
        value = int(float(row["setting_value"])) if row else ACTIVATION_FEE_KES
        return value if 1 <= value <= 100000 else ACTIVATION_FEE_KES
    except Exception:
        return ACTIVATION_FEE_KES


def activation_fee_details(country="Kenya", discount=0):
    base_amount = get_activation_fee_kes()
    discount_amount = int(round(base_amount * 0.40)) if discount else 0
    amount = max(0, base_amount - discount_amount)
    return {"code": "KES", "symbol": "KSh", "rate_from_kes": 1.0,
            "amount": amount, "base_amount_kes": base_amount, "standard_amount_kes": base_amount,
            "discount_kes": discount_amount, "discount_percent": 40 if discount else 0}

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "change-this-secret-before-hosting")

def db():
    if "db" not in g:
        if using_postgres():
            g.db = pg_connect()
        else:
            g.db = sqlite3.connect(DB_PATH)
            g.db.row_factory = sqlite3.Row
            g.db.execute("PRAGMA foreign_keys = ON")
    return g.db

@app.teardown_appcontext
def close_db(error=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()

def send_email(to_email, subject, body):
    """Send transactional email through the Brevo HTTPS API (never SMTP)."""
    api_key = os.environ.get("BREVO_API_KEY", "").strip()
    sender = os.environ.get("BREVO_SENDER_EMAIL", "").strip()
    sender_name = os.environ.get("BREVO_SENDER_NAME", "JamboClass").strip() or "JamboClass"
    reply_to = os.environ.get("BREVO_REPLY_TO_EMAIL", "").strip()
    if not all((api_key, sender, to_email)):
        missing = [name for name, value in (("BREVO_API_KEY", api_key), ("BREVO_SENDER_EMAIL", sender), ("recipient email", to_email)) if not value]
        app.logger.error("Brevo email not sent; missing configuration: %s", ", ".join(missing))
        return False, "Email is not configured completely. Check BREVO_API_KEY and BREVO_SENDER_EMAIL in Render."
    payload = {
        "sender": {"name": sender_name, "email": sender},
        "to": [{"email": to_email}],
        "subject": subject,
        "textContent": body,
    }
    if reply_to:
        payload["replyTo"] = {"email": reply_to}
    try:
        response = requests.post(
            "https://api.brevo.com/v3/smtp/email",
            headers={"accept": "application/json", "api-key": api_key, "content-type": "application/json"},
            json=payload, timeout=25
        )
        if response.ok:
            app.logger.info("Brevo API email sent successfully to %s", to_email)
            return True, "Email sent."
        app.logger.error("Brevo API email failed with HTTP %s", response.status_code)
        return False, f"Email failed to send (HTTP {response.status_code}). Check Brevo API key and verified sender."
    except requests.RequestException as exc:
        app.logger.exception("Brevo API request failed (%s)", type(exc).__name__)
        return False, "Email service could not be reached. Check Render networking and Brevo configuration."

def init_db():
    if using_postgres():
        conn = pg_connect()
        conn.execute("""
        CREATE TABLE IF NOT EXISTS app_settings (setting_key TEXT PRIMARY KEY, setting_value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS users (
          id SERIAL PRIMARY KEY, username TEXT UNIQUE NOT NULL, email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, role TEXT NOT NULL,
          full_name TEXT NOT NULL, phone TEXT DEFAULT '', country TEXT DEFAULT '', bio TEXT DEFAULT '', hourly_rate DOUBLE PRECISION DEFAULT 0,
          is_active INTEGER DEFAULT 0, is_approved INTEGER DEFAULT 0, payment_status TEXT DEFAULT 'unpaid', mpesa_reference TEXT DEFAULT '', created_at TEXT NOT NULL,
          timezone TEXT DEFAULT 'Africa/Nairobi', learning_level TEXT DEFAULT '', teaching_language TEXT DEFAULT 'English', lesson_format TEXT DEFAULT 'Online (Zoom/Google Meet)',
          hours_per_day DOUBLE PRECISION DEFAULT 1, days_per_week TEXT DEFAULT '', preferred_schedule TEXT DEFAULT '', start_date TEXT DEFAULT '', special_requirements TEXT DEFAULT '',
          profile_photo TEXT DEFAULT '', admin_notes TEXT DEFAULT '', profile_confirmed INTEGER DEFAULT 0, profile_draft INTEGER DEFAULT 1, referral_code TEXT DEFAULT '', referred_by INTEGER,
          promo_discount INTEGER NOT NULL DEFAULT 0, last_login_signature TEXT DEFAULT '', last_login_at TEXT DEFAULT '', admin_security_question TEXT DEFAULT '', admin_security_answer_hash TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS applications (
          id SERIAL PRIMARY KEY, tutor_id INTEGER NOT NULL REFERENCES users(id), client_id INTEGER NOT NULL REFERENCES users(id), message TEXT DEFAULT '', status TEXT DEFAULT 'pending',
          created_at TEXT NOT NULL, experience TEXT DEFAULT '', approach TEXT DEFAULT '', availability TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS sessions (
          id SERIAL PRIMARY KEY, tutor_id INTEGER NOT NULL REFERENCES users(id), client_id INTEGER NOT NULL REFERENCES users(id), application_id INTEGER REFERENCES applications(id),
          status TEXT DEFAULT 'proposed', start_date TEXT, end_date TEXT, agreed_hours DOUBLE PRECISION DEFAULT 0, amount_due DOUBLE PRECISION DEFAULT 0, tutor_paid INTEGER DEFAULT 0,
          refund_amount DOUBLE PRECISION DEFAULT 0, cancellation_reason TEXT DEFAULT '', created_at TEXT NOT NULL, room_name TEXT DEFAULT '', actual_start TEXT DEFAULT '', actual_end TEXT DEFAULT '',
          tracked_minutes INTEGER DEFAULT 0, session_code TEXT DEFAULT '', invitations_sent INTEGER DEFAULT 0, email_sent_at TEXT DEFAULT '', tutor_last_seen TEXT DEFAULT '', client_last_seen TEXT DEFAULT '', room_started_at TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS withdrawals (
          id SERIAL PRIMARY KEY, tutor_id INTEGER NOT NULL REFERENCES users(id), amount DOUBLE PRECISION NOT NULL, hours_claimed DOUBLE PRECISION NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'pending',
          payment_details TEXT DEFAULT '', admin_note TEXT DEFAULT '', created_at TEXT DEFAULT '', processed_at TEXT DEFAULT '', cashout_code_hash TEXT DEFAULT '', cashout_code_expires TEXT DEFAULT '',
          verified_at TEXT DEFAULT '', kes_amount DOUBLE PRECISION DEFAULT 0, exchange_rate DOUBLE PRECISION DEFAULT 130, cooldown_until TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS tutor_balance_adjustments (
          id SERIAL PRIMARY KEY, tutor_id INTEGER NOT NULL REFERENCES users(id), amount DOUBLE PRECISION NOT NULL, note TEXT DEFAULT '', admin_username TEXT DEFAULT '', created_at TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS lesson_earning_records (
          id SERIAL PRIMARY KEY, tutor_id INTEGER NOT NULL REFERENCES users(id), client_id INTEGER NOT NULL REFERENCES users(id), lesson_date TEXT NOT NULL, duration_minutes INTEGER NOT NULL DEFAULT 0,
          hours_taught DOUBLE PRECISION NOT NULL DEFAULT 0, hourly_rate DOUBLE PRECISION NOT NULL DEFAULT 0, amount DOUBLE PRECISION NOT NULL DEFAULT 0, note TEXT DEFAULT '', created_by TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS password_resets (
          id SERIAL PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), token_hash TEXT NOT NULL, expires_at TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS messages (
          id SERIAL PRIMARY KEY, sender_id INTEGER NOT NULL REFERENCES users(id), recipient_id INTEGER NOT NULL REFERENCES users(id), session_id INTEGER REFERENCES sessions(id), body TEXT NOT NULL, created_at TEXT NOT NULL, read_at TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS payments (
          id SERIAL PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), amount DOUBLE PRECISION NOT NULL, payment_type TEXT NOT NULL, status TEXT DEFAULT 'pending', reference TEXT DEFAULT '', notes TEXT DEFAULT '',
          payment_method TEXT DEFAULT '', created_at TEXT NOT NULL, currency TEXT DEFAULT 'KES', base_amount_kes DOUBLE PRECISION DEFAULT 500, exchange_rate DOUBLE PRECISION DEFAULT 1, mpesa_transaction_code TEXT DEFAULT ''
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_users_referral_code ON users(referral_code) WHERE referral_code <> '';
        """)
    else:
            conn = sqlite3.connect(DB_PATH)
            conn.execute("PRAGMA foreign_keys = ON")
            conn.executescript("""
            CREATE TABLE IF NOT EXISTS users (
              id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL,
              email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, role TEXT NOT NULL,
              full_name TEXT NOT NULL, phone TEXT DEFAULT '', country TEXT DEFAULT '',
              bio TEXT DEFAULT '', hourly_rate REAL DEFAULT 0, is_active INTEGER DEFAULT 0,
              is_approved INTEGER DEFAULT 0, payment_status TEXT DEFAULT 'unpaid',
              mpesa_reference TEXT DEFAULT '', created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS applications (
              id INTEGER PRIMARY KEY AUTOINCREMENT, tutor_id INTEGER NOT NULL,
              client_id INTEGER NOT NULL, message TEXT DEFAULT '', status TEXT DEFAULT 'pending',
              created_at TEXT NOT NULL, FOREIGN KEY(tutor_id) REFERENCES users(id),
              FOREIGN KEY(client_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS sessions (
              id INTEGER PRIMARY KEY AUTOINCREMENT, tutor_id INTEGER NOT NULL,
              client_id INTEGER NOT NULL, application_id INTEGER,
              status TEXT DEFAULT 'proposed', start_date TEXT, end_date TEXT,
              agreed_hours REAL DEFAULT 0, amount_due REAL DEFAULT 0,
              tutor_paid INTEGER DEFAULT 0, refund_amount REAL DEFAULT 0,
              cancellation_reason TEXT DEFAULT '', created_at TEXT NOT NULL,
              room_name TEXT DEFAULT '', actual_start TEXT DEFAULT '', actual_end TEXT DEFAULT '', tracked_minutes INTEGER DEFAULT 0,
              session_code TEXT DEFAULT '', invitations_sent INTEGER DEFAULT 0, email_sent_at TEXT DEFAULT '',
              tutor_last_seen TEXT DEFAULT '', client_last_seen TEXT DEFAULT '', room_started_at TEXT DEFAULT '',
              FOREIGN KEY(tutor_id) REFERENCES users(id), FOREIGN KEY(client_id) REFERENCES users(id),
              FOREIGN KEY(application_id) REFERENCES applications(id)
            );
            CREATE TABLE IF NOT EXISTS withdrawals (
              id INTEGER PRIMARY KEY AUTOINCREMENT, tutor_id INTEGER NOT NULL, amount REAL NOT NULL,
              hours_claimed REAL NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'pending',
              payment_details TEXT DEFAULT '', admin_note TEXT DEFAULT '', created_at TEXT NOT NULL, processed_at TEXT DEFAULT '',
              FOREIGN KEY(tutor_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS tutor_balance_adjustments (
              id INTEGER PRIMARY KEY AUTOINCREMENT, tutor_id INTEGER NOT NULL,
              amount REAL NOT NULL, note TEXT DEFAULT '', admin_username TEXT DEFAULT '',
              created_at TEXT NOT NULL, FOREIGN KEY(tutor_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS lesson_earning_records (
              id INTEGER PRIMARY KEY AUTOINCREMENT, tutor_id INTEGER NOT NULL, client_id INTEGER NOT NULL,
              lesson_date TEXT NOT NULL, duration_minutes INTEGER NOT NULL DEFAULT 0,
              hours_taught REAL NOT NULL DEFAULT 0, hourly_rate REAL NOT NULL DEFAULT 0,
              amount REAL NOT NULL DEFAULT 0, note TEXT DEFAULT '', created_by TEXT DEFAULT '',
              created_at TEXT NOT NULL, updated_at TEXT DEFAULT '',
              FOREIGN KEY(tutor_id) REFERENCES users(id), FOREIGN KEY(client_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS password_resets (
              id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, token_hash TEXT NOT NULL,
              expires_at TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0,
              FOREIGN KEY(user_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS messages (
              id INTEGER PRIMARY KEY AUTOINCREMENT, sender_id INTEGER NOT NULL,
              recipient_id INTEGER NOT NULL, session_id INTEGER, body TEXT NOT NULL,
              created_at TEXT NOT NULL, FOREIGN KEY(sender_id) REFERENCES users(id),
              FOREIGN KEY(recipient_id) REFERENCES users(id), FOREIGN KEY(session_id) REFERENCES sessions(id)
            );
            CREATE TABLE IF NOT EXISTS payments (
              id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, amount REAL NOT NULL,
              payment_type TEXT NOT NULL, status TEXT DEFAULT 'pending', reference TEXT DEFAULT '',
              notes TEXT DEFAULT '', payment_method TEXT DEFAULT '', created_at TEXT NOT NULL,
              currency TEXT DEFAULT 'KES', base_amount_kes REAL DEFAULT 500, exchange_rate REAL DEFAULT 1,
              FOREIGN KEY(user_id) REFERENCES users(id)
            );
            """)
            # Inbox upgrades: unread tracking is added without deleting existing messages.
            message_cols = [row[1] for row in conn.execute("PRAGMA table_info(messages)").fetchall()]
            if "read_at" not in message_cols:
                conn.execute("ALTER TABLE messages ADD COLUMN read_at TEXT DEFAULT ''")
            # Add managed client profile fields without removing existing accounts.
            user_cols = [row[1] for row in conn.execute("PRAGMA table_info(users)").fetchall()]
            extra_user_cols = {
                "timezone": "TEXT DEFAULT 'Africa/Nairobi'", "learning_level": "TEXT DEFAULT ''",
                "teaching_language": "TEXT DEFAULT 'English'", "lesson_format": "TEXT DEFAULT 'Online (Zoom/Google Meet)'",
                "hours_per_day": "REAL DEFAULT 1", "days_per_week": "TEXT DEFAULT ''",
                "preferred_schedule": "TEXT DEFAULT ''", "start_date": "TEXT DEFAULT ''",
                "special_requirements": "TEXT DEFAULT ''", "profile_photo": "TEXT DEFAULT ''",
                "admin_notes": "TEXT DEFAULT ''", "profile_confirmed": "INTEGER DEFAULT 0",
                "profile_draft": "INTEGER DEFAULT 1", "referral_code": "TEXT DEFAULT ''",
                "referred_by": "INTEGER", "promo_discount": "INTEGER NOT NULL DEFAULT 0"
            }
            for col, definition in extra_user_cols.items():
                if col not in user_cols:
                    conn.execute(f"ALTER TABLE users ADD COLUMN {col} {definition}")
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_referral_code ON users(referral_code) WHERE referral_code != ''")
            # Give existing accounts a shareable referral code without changing their login data.
            existing_referrers = conn.execute("SELECT id,username,referral_code FROM users").fetchall()
            for ref_user in existing_referrers:
                if not ref_user[2]:
                    stem = ''.join(ch for ch in (ref_user[1] or "MEMBER").upper() if ch.isalnum())[:6] or "MEMBER"
                    code = f"{stem}-{secrets.token_hex(3).upper()}"
                    while conn.execute("SELECT 1 FROM users WHERE referral_code=?", (code,)).fetchone():
                        code = f"{stem}-{secrets.token_hex(3).upper()}"
                    conn.execute("UPDATE users SET referral_code=? WHERE id=?", (code, ref_user[0]))
            app_cols = [row[1] for row in conn.execute("PRAGMA table_info(applications)").fetchall()]
            for col in ("experience", "approach", "availability"):
                if col not in app_cols:
                    conn.execute(f"ALTER TABLE applications ADD COLUMN {col} TEXT DEFAULT ''")
            session_cols = [row[1] for row in conn.execute("PRAGMA table_info(sessions)").fetchall()]
            for col, definition in {"room_name":"TEXT DEFAULT ''", "actual_start":"TEXT DEFAULT ''", "actual_end":"TEXT DEFAULT ''", "tracked_minutes":"INTEGER DEFAULT 0", "session_code":"TEXT DEFAULT ''", "invitations_sent":"INTEGER DEFAULT 0", "email_sent_at":"TEXT DEFAULT ''", "tutor_last_seen":"TEXT DEFAULT ''", "client_last_seen":"TEXT DEFAULT ''", "room_started_at":"TEXT DEFAULT ''"}.items():
                if col not in session_cols: conn.execute(f"ALTER TABLE sessions ADD COLUMN {col} {definition}")
            # Backward-compatible withdrawals migration. Older project databases may have
            # a withdrawals table from an earlier release with fewer columns; add any
            # fields used by the earnings page/admin workflow without deleting records.
            withdrawal_cols = [row[1] for row in conn.execute("PRAGMA table_info(withdrawals)").fetchall()]
            withdrawal_migrations = {
                "tutor_id": "INTEGER",
                "amount": "REAL NOT NULL DEFAULT 0",
                "hours_claimed": "REAL NOT NULL DEFAULT 0",
                "status": "TEXT NOT NULL DEFAULT 'pending'",
                "payment_details": "TEXT DEFAULT ''",
                "admin_note": "TEXT DEFAULT ''",
                "created_at": "TEXT DEFAULT ''",
                "processed_at": "TEXT DEFAULT ''",
            }
            for col, definition in withdrawal_migrations.items():
                if col not in withdrawal_cols:
                    conn.execute(f"ALTER TABLE withdrawals ADD COLUMN {col} {definition}")
            # Withdrawal verification and currency estimate fields; safe for existing databases.
            withdrawal_cols = [row[1] for row in conn.execute("PRAGMA table_info(withdrawals)").fetchall()]
            for col, definition in {
                "cashout_code_hash": "TEXT DEFAULT ''",
                "cashout_code_expires": "TEXT DEFAULT ''",
                "verified_at": "TEXT DEFAULT ''",
                "kes_amount": "REAL DEFAULT 0",
                "exchange_rate": "REAL DEFAULT 130",
                "cooldown_until": "TEXT DEFAULT ''"
            }.items():
                if col not in withdrawal_cols:
                    conn.execute(f"ALTER TABLE withdrawals ADD COLUMN {col} {definition}")
            # Migrate common legacy amount field names into the canonical amount column.
            legacy_amount_cols = [c for c in ("amount_usd", "requested_amount", "amount_requested") if c in withdrawal_cols]
            if "amount" not in withdrawal_cols and legacy_amount_cols:
                conn.execute(f"UPDATE withdrawals SET amount=COALESCE({legacy_amount_cols[0]},0)")
            # A few early builds used payout_phone instead of payment_details.
            if "payout_phone" in withdrawal_cols:
                conn.execute("UPDATE withdrawals SET payment_details=COALESCE(NULLIF(payment_details,''),payout_phone,'')")
            # Ensure the balance-credit table exists even when upgrading an older DB.
            conn.execute("CREATE TABLE IF NOT EXISTS tutor_balance_adjustments (id INTEGER PRIMARY KEY AUTOINCREMENT, tutor_id INTEGER NOT NULL, amount REAL NOT NULL, note TEXT DEFAULT '', admin_username TEXT DEFAULT '', created_at TEXT DEFAULT '', FOREIGN KEY(tutor_id) REFERENCES users(id))")
            # Login security metadata; added without deleting existing accounts.
            user_cols = [row[1] for row in conn.execute("PRAGMA table_info(users)").fetchall()]
            for col, definition in {"last_login_signature": "TEXT DEFAULT ''", "last_login_at": "TEXT DEFAULT ''"}.items():
                if col not in user_cols: conn.execute(f"ALTER TABLE users ADD COLUMN {col} {definition}")
            # Backward-compatible migration for databases created by an earlier version.
            payment_cols = [row[1] for row in conn.execute("PRAGMA table_info(payments)").fetchall()]
            if "payment_method" not in payment_cols:
                conn.execute("ALTER TABLE payments ADD COLUMN payment_method TEXT DEFAULT ''")
            if "currency" not in payment_cols:
                conn.execute("ALTER TABLE payments ADD COLUMN currency TEXT DEFAULT 'KES'")
            if "base_amount_kes" not in payment_cols:
                conn.execute("ALTER TABLE payments ADD COLUMN base_amount_kes REAL DEFAULT 500")
            if "exchange_rate" not in payment_cols:
                conn.execute("ALTER TABLE payments ADD COLUMN exchange_rate REAL DEFAULT 1")
            if "mpesa_transaction_code" not in payment_cols:
                conn.execute("ALTER TABLE payments ADD COLUMN mpesa_transaction_code TEXT DEFAULT ''")
            # Kenya-only migration: existing member profiles and demo activation records
            # are normalized to Kenya/KES without deleting accounts or payment history.
            conn.execute("UPDATE users SET country='Kenya' WHERE country IS NULL OR country=''")
            conn.execute("UPDATE payments SET amount=COALESCE(base_amount_kes,500), currency='KES', exchange_rate=1 WHERE currency IS NULL OR currency!='KES'")
            # Admin recovery settings are added without deleting existing accounts.
            user_cols = [row[1] for row in conn.execute("PRAGMA table_info(users)").fetchall()]
            for col, definition in {"admin_security_question": "TEXT DEFAULT ''", "admin_security_answer_hash": "TEXT DEFAULT ''"}.items():
                if col not in user_cols:
                    conn.execute(f"ALTER TABLE users ADD COLUMN {col} {definition}")
            conn.execute("CREATE TABLE IF NOT EXISTS app_settings (setting_key TEXT PRIMARY KEY, setting_value TEXT NOT NULL)")

    # Optional one-time recovery: set ADMIN_RESET_ON_START=true in .env.
    # The database marker ensures this only runs once, even if the flag remains set.
    reset_flag = os.environ.get("ADMIN_RESET_ON_START", "false").strip().lower() == "true"
    reset_done = conn.execute("SELECT setting_value FROM app_settings WHERE setting_key='admin_password_reset_done'").fetchone()
    configured_admin_password = os.environ.get("ADMIN_PASSWORD", "").strip()
    if reset_flag and not reset_done and configured_admin_password and not configured_admin_password.startswith("replace-with-"):
        existing_admin = conn.execute("SELECT id FROM users WHERE role='admin' ORDER BY id LIMIT 1").fetchone()
        if existing_admin:
            conn.execute("UPDATE users SET username='admin', email=CASE WHEN email LIKE '%@jamboclass.local' THEN 'admin@jamboclass.local' ELSE email END, password_hash=? WHERE id=?",
                          (generate_password_hash(configured_admin_password), existing_admin[0]))
        conn.execute("INSERT INTO app_settings(setting_key,setting_value) VALUES('admin_password_reset_done','yes') ON CONFLICT(setting_key) DO UPDATE SET setting_value=EXCLUDED.setting_value")

    # Create the admin on first run, or synchronize its password from Render.
    # This updates only the existing admin password hash; it does not delete users or payments.
    row = conn.execute("SELECT id FROM users WHERE role='admin' LIMIT 1").fetchone()
    admin_password = os.environ.get("ADMIN_PASSWORD")

    if not row:
        if not admin_password:
            conn.close()
            raise RuntimeError("ADMIN_PASSWORD must be configured before creating the admin account.")
        conn.execute(
            """INSERT INTO users
               (username, email, password_hash, role, full_name,
                is_approved, payment_status, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "admin",
                "admin@jamboclass.local",
                generate_password_hash(admin_password),
                "admin",
                "Site Administrator",
                1,
                "paid",
                datetime.now().isoformat(timespec="minutes"),
            ),
        )
    elif admin_password:
        conn.execute(
            "UPDATE users SET password_hash=? WHERE id=?",
            (generate_password_hash(admin_password), row[0]),
        )

    conn.commit()
    conn.close()

    conn.commit()
    conn.close()

def current_user():
    """Return a member account. Admin authentication uses its own session key."""
    uid = session.get("user_id")
    if not uid:
        return None
    user = db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    # Never allow an admin account to masquerade as a normal member session.
    return user if user and user["role"] != "admin" else None

def current_admin():
    """Return the administrator only when the separate admin session is valid."""
    admin_id = session.get("admin_id")
    if not admin_id:
        return None
    admin = db().execute("SELECT * FROM users WHERE id=? AND role='admin'", (admin_id,)).fetchone()
    if not admin:
        session.pop("admin_id", None)
    return admin

@app.context_processor
def inject_user():
    active_user = current_admin() or current_user()
    unread_count = 0
    if active_user:
        try:
            unread_count = db().execute("SELECT COUNT(*) FROM messages WHERE recipient_id=? AND COALESCE(read_at,'')=''", (active_user["id"],)).fetchone()[0]
        except Exception:
            # The first request can happen before the inbox migration is committed.
            unread_count = 0
    return {"me": active_user, "now_year": datetime.now().year, "inbox_unread_count": unread_count}

def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not current_user():
            flash("Please log in to continue.", "error")
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapper

def roles(*allowed):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = current_user()
            if not user:
                flash("Please log in to continue.", "error")
                return redirect(url_for("login"))
            if user["role"] not in allowed:
                flash("You do not have permission to view that page.", "error")
                return redirect(url_for("dashboard"))
            return fn(*args, **kwargs)
        return wrapper
    return decorator

def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not current_admin():
            flash("Administrator sign-in is required.", "error")
            return redirect(url_for("admin_login"))
        return fn(*args, **kwargs)
    return wrapper

def member_or_admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not current_user() and not current_admin():
            flash("Please sign in to continue.", "error")
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapper

def payment_gate(user):
    # Require the configured activation payment for signed-in tutors and clients.
    # Admin-managed client profiles may already be marked paid by the admin workflow.
    return bool(user and user["role"] in ("tutor", "client") and user["payment_status"] != "paid")

@app.before_request
def require_activation_payment_before_member_navigation():
    """Keep unpaid members on the payment interface until activation is recorded."""
    user_id = session.get("user_id")
    if not user_id:
        return None
    endpoint = request.endpoint or ""
    allowed_endpoints = {"activation_payment", "logout", "static"}
    if endpoint in allowed_endpoints:
        return None
    # Never apply the member gate to the separate administrator session.
    try:
        user = db().execute("SELECT role,payment_status FROM users WHERE id=?", (user_id,)).fetchone()
    except Exception:
        app.logger.exception("Unable to check member activation status")
        return None
    # Members may register, log in, and use their dashboards before paying.
    # Payment is required only when they try to browse available learners or apply.
    if user and user["role"] in ("tutor", "client") and user["payment_status"] != "paid" and endpoint in {"browse_clients", "apply"}:
        return redirect(url_for("activation_payment"))
    return None

def normalize_mpesa_phone(value):
    digits = "".join(ch for ch in (value or "") if ch.isdigit())
    if digits.startswith("0") and len(digits) == 10:
        digits = "254" + digits[1:]
    elif digits.startswith("7") and len(digits) == 9:
        digits = "254" + digits
    if len(digits) != 12 or not digits.startswith("254"):
        return None
    return digits

def initiate_mpesa_stk(phone, amount, account_reference):
    """Initiate Daraja STK Push. Credentials and public HTTPS callback URL must be configured."""
    consumer_key = os.environ.get("MPESA_CONSUMER_KEY", "").strip()
    consumer_secret = os.environ.get("MPESA_CONSUMER_SECRET", "").strip()
    shortcode = os.environ.get("MPESA_SHORTCODE", "").strip()
    passkey = os.environ.get("MPESA_PASSKEY", "").strip()
    callback_url = os.environ.get("MPESA_CALLBACK_URL", "").strip()
    if not callback_url:
        public_url = os.environ.get("RENDER_EXTERNAL_URL", "https://swahili-connect.onrender.com").strip().rstrip("/")
        callback_url = public_url + "/payments/mpesa/callback"
    if not all((consumer_key, consumer_secret, shortcode, passkey, callback_url)):
        missing = [name for name, value in (("MPESA_CONSUMER_KEY", consumer_key), ("MPESA_CONSUMER_SECRET", consumer_secret),
                   ("MPESA_SHORTCODE", shortcode), ("MPESA_PASSKEY", passkey), ("MPESA_CALLBACK_URL", callback_url)) if not value]
        app.logger.error("M-Pesa STK is not configured; missing: %s", ", ".join(missing))
        return False, "M-Pesa STK Push is not configured in Render. Check the Daraja environment variables and callback URL."
    if not callback_url.startswith("https://"):
        return False, "The M-Pesa callback URL must be a public HTTPS URL."
    env = os.environ.get("MPESA_ENV", "sandbox").lower()
    base_url = "https://api.safaricom.co.ke" if env == "production" else "https://sandbox.safaricom.co.ke"
    try:
        # Request a Daraja OAuth token using HTTP Basic Auth.
        # Strip accidental whitespace from credentials without logging their values.
        auth = requests.get(
            base_url + "/oauth/v1/generate",
            params={"grant_type": "client_credentials"},
            auth=(consumer_key.strip(), consumer_secret.strip()),
            timeout=20
        )
        # Safe diagnostics: response body only; never log credentials or access tokens.
        app.logger.warning("Daraja OAuth HTTP status: %s", auth.status_code)
        auth.raise_for_status()
        token = auth.json().get("access_token")
        if not token:
            return False, "Safaricom did not return an access token. Check Daraja credentials."
        timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
        password = base64.b64encode((shortcode + passkey + timestamp).encode()).decode()
        payload = {
            "BusinessShortCode": shortcode, "Password": password, "Timestamp": timestamp,
            "TransactionType": "CustomerPayBillOnline", "Amount": int(amount),
            "PartyA": phone, "PartyB": shortcode, "PhoneNumber": phone,
            "CallBackURL": callback_url, "AccountReference": account_reference[:12],
            "TransactionDesc": "JamboClass activation"
        }
        response = requests.post(base_url + "/mpesa/stkpush/v1/processrequest",
                                 json=payload, headers={"Authorization": "Bearer " + token}, timeout=25)
        data = response.json()
        if response.ok and data.get("CheckoutRequestID"):
            return data, ""
        return False, data.get("errorMessage") or data.get("ResponseDescription") or "STK Push request was rejected. Check Daraja settings."
    except (requests.RequestException, ValueError) as exc:
        app.logger.exception("M-Pesa STK request failed")
        return False, "Could not contact Safaricom. Check internet connection and Daraja settings."

@app.route("/")
def home():
    tutors = db().execute("""SELECT id,username,full_name,country,bio,hourly_rate FROM users
      WHERE role='client' AND is_approved=1 AND is_active=1 AND profile_confirmed=1 AND profile_draft=0 ORDER BY full_name""").fetchall()
    return render_template("home.html", tutors=tutors)

@app.route("/register", methods=["GET","POST"])
def register():
    if request.method == "POST":
        # Public registration is Kenya-only and always creates a tutor/job-applicant account.
        # Learner/client profiles are created by the administrator, not through public signup.
        role = "tutor"
        country = "Kenya"
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        full_name = request.form.get("full_name", "").strip()
        if len(username) < 3 or len(password) < 8 or not email or not full_name:
            flash("Enter your name, email, username (3+ characters), and password (8+ characters).", "error")
            return render_template("register.html")
        try:
            own_code = ''.join(ch for ch in username.upper() if ch.isalnum())[:6] or "MEMBER"
            own_code = f"{own_code}-{secrets.token_hex(3).upper()}"
            while db().execute("SELECT 1 FROM users WHERE referral_code=?", (own_code,)).fetchone():
                own_code = f"{own_code.split('-')[0]}-{secrets.token_hex(3).upper()}"
            db().execute("""INSERT INTO users(username,email,password_hash,role,full_name,phone,country,bio,is_approved,is_active,payment_status,created_at,referral_code,referred_by,promo_discount)
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
              (username,email,generate_password_hash(password),role,full_name,
               request.form.get("phone", "").strip(),country,request.form.get("bio", "").strip(),
               1, 1 if role == "tutor" else 0, "unpaid", datetime.now().isoformat(timespec="minutes"),
               own_code, None, 0))
            db().commit()
            created = db().execute("SELECT full_name,email FROM users WHERE username=?", (username,)).fetchone()
            send_email(created["email"], "Welcome to JamboClass", f"Hello {created['full_name']},\n\nYour JamboClass account has been created successfully. Keep your password private. If you did not create this account, use the password reset page and contact the administrator.\n\nJamboClass")
            flash("Tutor/job applicant account created successfully. Log in to continue. A welcome email was attempted.", "success")
            return redirect(url_for("login"))
        except Exception:
            flash("That username, email, or referral code is already registered. Please try again.", "error")
    return render_template("register.html")

@app.route("/login", methods=["GET","POST"])
def login():
    if request.method == "POST":
        identity = request.form.get("identity","").strip()
        user = db().execute("SELECT * FROM users WHERE username=? OR email=?", (identity,identity.lower())).fetchone()
        if user and check_password_hash(user["password_hash"], request.form.get("password","")):
            if user["role"] == "admin":
                flash("Use the separate administrator sign-in page.", "error")
                return redirect(url_for("admin_login"))
            signature = (request.headers.get("User-Agent", "unknown")[:180]) + "|" + (request.remote_addr or "unknown")
            # Hash the fingerprint so raw device/IP details are not stored.
            import hashlib
            signature = hashlib.sha256(signature.encode("utf-8")).hexdigest()
            previous = user["last_login_signature"] if "last_login_signature" in user.keys() else ""
            if previous and previous != signature:
                token = secrets.token_urlsafe(32)
                token_hash = hashlib.sha256(token.encode()).hexdigest()
                expires = (datetime.now() + timedelta(hours=1)).isoformat(timespec="minutes")
                db().execute("INSERT INTO password_resets(user_id,token_hash,expires_at,used) VALUES(?,?,?,0)", (user["id"], token_hash, expires))
                reset_link = url_for("reset_password", token=token, _external=True)
                send_email(user["email"], "JamboClass security alert: new sign-in", f"Hello {user['full_name']},\n\nYour account was signed into from a browser/device or network we have not seen before. If this was you, no action is needed. If this was NOT you, reset your password immediately using this one-time link (valid for 1 hour):\n{reset_link}\n\nIf you cannot access your account, contact the administrator.")
            db().execute("UPDATE users SET last_login_signature=?,last_login_at=? WHERE id=?", (signature, datetime.now().isoformat(timespec="minutes"), user["id"]))
            db().commit()
            session.clear(); session["user_id"] = user["id"]
            flash("Welcome back!", "success")
            return redirect(url_for("dashboard"))
        flash("Incorrect username/email or password.", "error")
    return render_template("login.html")

@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        user = db().execute("SELECT * FROM users WHERE email=? AND role!='admin'", (email,)).fetchone()
        # Always show the same response to avoid revealing registered emails.
        if user:
            import hashlib
            token = secrets.token_urlsafe(32)
            token_hash = hashlib.sha256(token.encode()).hexdigest()
            expires = (datetime.now() + timedelta(hours=1)).isoformat(timespec="minutes")
            db().execute("INSERT INTO password_resets(user_id,token_hash,expires_at,used) VALUES(?,?,?,0)", (user["id"], token_hash, expires))
            db().commit()
            link = url_for("reset_password", token=token, _external=True)
            send_email(user["email"], "Reset your JamboClass password", f"Hello {user['full_name']},\n\nUse this one-time link to reset your password within 1 hour: {link}\n\nIf you did not request this, ignore this email.")
        flash("If that email belongs to an account, a password-reset link has been sent.", "success")
        return redirect(url_for("login"))
    return render_template("forgot_password.html")

@app.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    import hashlib
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    reset = db().execute("SELECT * FROM password_resets WHERE token_hash=? AND used=0", (token_hash,)).fetchone()
    if not reset or reset["expires_at"] < datetime.now().isoformat(timespec="minutes"):
        flash("That password-reset link is invalid or has expired. Request a new one.", "error")
        return redirect(url_for("forgot_password"))
    if request.method == "POST":
        password = request.form.get("password", "")
        if len(password) < 8:
            flash("Use a password with at least 8 characters.", "error")
        elif password != request.form.get("confirm_password", ""):
            flash("The passwords do not match.", "error")
        else:
            db().execute("UPDATE users SET password_hash=?,last_login_signature='',last_login_at='' WHERE id=?", (generate_password_hash(password), reset["user_id"]))
            db().execute("UPDATE password_resets SET used=1 WHERE user_id=?", (reset["user_id"],))
            db().commit()
            flash("Password reset successfully. Please sign in.", "success")
            return redirect(url_for("login"))
    return render_template("reset_password.html")

@app.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("home"))

@app.route("/dashboard")
@login_required
def dashboard():
    user = current_user()
    if user["role"] == "admin": return redirect(url_for("admin_login"))
    if user["role"] == "client": return redirect(url_for("client_dashboard"))
    return redirect(url_for("tutor_dashboard"))

@app.route("/activation-payment", methods=["GET","POST"])
@login_required
@roles("tutor", "client")
def activation_payment():
    user = current_user()
    if user["payment_status"] == "paid":
        return redirect(url_for("client_dashboard" if user["role"] == "client" else "tutor_dashboard"))

    # Real collections are currently enabled for Safaricom M-Pesa STK Push.
    allowed_methods = ("Safaricom M-Pesa",)
    entered_code = (request.form.get("promo_code") or session.get("activation_promo_code") or "").strip().upper()
    promo_valid = False
    promo_message = ""
    referrer = None
    if entered_code:
        referrer = db().execute("SELECT id,username FROM users WHERE UPPER(referral_code)=? AND id!=?", (entered_code, user["id"])).fetchone()
        promo_valid = bool(referrer)

    if request.method == "POST":
        action = request.form.get("action", "send_stk")
        if action == "check_promo":
            if promo_valid:
                session["activation_promo_code"] = entered_code
                promo_message = "Valid promo code. Your activation fee is now discounted by 40%."
            else:
                session.pop("activation_promo_code", None)
                entered_code = ""
                promo_message = f"Invalid promo code. You can continue with the standard KSh {get_activation_fee_kes():,.0f} activation fee."
            fee = activation_fee_details("Kenya", 1 if promo_valid else 0)
            return render_template("activation_payment.html", user=user, fee=fee, demo_mode=False,
                                   allowed_methods=allowed_methods, promo_code=entered_code,
                                   promo_valid=promo_valid, promo_message=promo_message, latest_payment=None)

        submitted_code = (request.form.get("promo_code") or "").strip().upper()
        referrer = None
        if submitted_code:
            referrer = db().execute("SELECT id,username FROM users WHERE UPPER(referral_code)=? AND id!=?", (submitted_code, user["id"])).fetchone()
        promo_valid = bool(referrer)
        fee = activation_fee_details("Kenya", 1 if promo_valid else 0)
        phone_raw = request.form.get("phone", "").strip()
        phone = normalize_mpesa_phone(phone_raw)
        payment_method = request.form.get("payment_method", "").strip()
        if os.environ.get("MPESA_BYPASS", "false").strip().lower() == "true":
            now = datetime.now().isoformat(timespec="seconds")
            payment_type = "client_activation" if user["role"] == "client" else "activation"
            conn = db()
            cur = conn.execute(
                "INSERT INTO payments(user_id,amount,payment_type,status,reference,notes,payment_method,created_at,currency,base_amount_kes,exchange_rate) VALUES(?,?,?,'paid',?,?,?,?,?,?,?) RETURNING id",
                (user["id"], fee["amount"], payment_type, "BYPASS-" + secrets.token_hex(8).upper(),
                 json.dumps({"mode": "mpesa_bypass", "notice": "Development/test bypass; no real M-Pesa charge was made."}),
                 "M-Pesa bypass", now, "KES", fee["base_amount_kes"], 1.0)
            )
            cur.fetchone()
            conn.execute("UPDATE users SET phone=?,payment_status='paid',mpesa_reference=? WHERE id=?", (phone or phone_raw, "BYPASS", user["id"]))
            conn.commit()
            session.pop("activation_promo_code", None)
            flash("Development M-Pesa bypass enabled. Your activation is marked paid for testing; no real M-Pesa charge was made.", "success")
            return redirect(url_for("dashboard"))
        if payment_method != "Safaricom M-Pesa":
            flash("Choose Safaricom M-Pesa for STK Push. Airtel Money integration is not enabled yet.", "error")
        elif not phone:
            flash("Enter a valid Kenyan M-Pesa number, such as 0712345678 or 254712345678.", "error")
        else:
            # Create a pending record first. Never mark activation paid until the verified provider callback arrives.
            payment_type = "client_activation" if user["role"] == "client" else "activation"
            now = datetime.now().isoformat(timespec="seconds")
            conn = db()
            conn.execute("UPDATE users SET phone=? WHERE id=?", (phone, user["id"]))
            if promo_valid:
                conn.execute("UPDATE users SET referred_by=?,promo_discount=? WHERE id=?", (referrer["id"], fee["discount_kes"], user["id"]))
            else:
                conn.execute("UPDATE users SET referred_by=NULL,promo_discount=0 WHERE id=?", (user["id"],))
            notes = json.dumps({
                "mode": "safaricom_daraja_stk_push", "phone": phone,
                "base_amount_kes": fee["base_amount_kes"],
                "discount_kes": fee.get("discount_kes", 0),
                "promo_code_used": submitted_code if promo_valid else "",
                "referrer_id": referrer["id"] if referrer else None,
                "currency": "KES", "exchange_rate_from_kes": 1.0,
                "notice": "Awaiting Safaricom payment callback; not yet confirmed paid."
            })
            cur = conn.execute("""INSERT INTO payments
                (user_id,amount,payment_type,status,reference,notes,payment_method,created_at,currency,base_amount_kes,exchange_rate)
                VALUES(?,?,?,'pending',?,?,?,?,?,?,?) RETURNING id""",
                (user["id"], fee["amount"], payment_type, "INIT-" + secrets.token_hex(12), notes,
                 payment_method, now, "KES", fee["base_amount_kes"], 1.0))
            payment_id = cur.fetchone()[0]
            conn.commit()
            response, error = initiate_mpesa_stk(phone, fee["amount"], f"SC{payment_id}")
            if not response:
                conn.execute("UPDATE payments SET status='failed',notes=? WHERE id=?",
                             (json.dumps({**json.loads(notes), "error": error, "notice": "STK initiation failed; no payment was confirmed."}), payment_id))
                conn.commit()
                flash(error, "error")
            else:
                checkout_id = response.get("CheckoutRequestID", "")
                merchant_id = response.get("MerchantRequestID", "")
                conn.execute("UPDATE payments SET reference=?,notes=? WHERE id=?",
                             (checkout_id, json.dumps({**json.loads(notes), "merchant_request_id": merchant_id,
                              "checkout_request_id": checkout_id, "provider_response": response.get("ResponseDescription", "STK request accepted"),
                              "notice": "STK prompt requested; waiting for Safaricom callback."}), payment_id))
                conn.commit()
                session.pop("activation_promo_code", None)
                flash(f"M-Pesa STK Push sent to {phone_raw}. Enter your M-Pesa PIN on your phone. Access will unlock only after Safaricom confirms payment.", "success")
                return redirect(url_for("activation_payment"))

    fee = activation_fee_details("Kenya", 1 if promo_valid else 0)
    latest_payment = db().execute("SELECT status,reference,created_at,notes FROM payments WHERE user_id=? AND payment_type IN ('activation','client_activation') ORDER BY id DESC LIMIT 1", (user["id"],)).fetchone()
    return render_template("activation_payment.html", user=user, fee=fee, demo_mode=False,
                           allowed_methods=allowed_methods, promo_code=entered_code if promo_valid else "",
                           promo_valid=promo_valid, promo_message=promo_message, latest_payment=latest_payment)

@app.route("/payments/activation-status")
@login_required
@roles("tutor", "client")
def activation_payment_status():
    """Poll the latest activation payment. A timeout is not proof of failure:
    callbacks can be delayed, so leave it pending and allow late verified callbacks.
    """
    user = current_user()
    if user["payment_status"] == "paid":
        return jsonify({"status": "paid", "redirect_url": url_for("client_dashboard" if user["role"] == "client" else "tutor_dashboard")})
    payment = db().execute(
        """SELECT id,status,created_at FROM payments
           WHERE user_id=? AND payment_type IN ('activation','client_activation')
           ORDER BY id DESC LIMIT 1""", (user["id"],)
    ).fetchone()
    if not payment:
        return jsonify({"status": "none", "message": "No payment attempt found."})
    status = (payment["status"] or "pending").lower()
    if status == "paid":
        db().execute("UPDATE users SET payment_status='paid' WHERE id=?", (user["id"],))
        db().commit()
        return jsonify({"status": "paid", "redirect_url": url_for("client_dashboard" if user["role"] == "client" else "tutor_dashboard")})
    if status in ("failed", "rejected"):
        return jsonify({"status": "failed", "message": "M-Pesa reported that this request failed or was cancelled. If money was deducted, do not pay again; submit the receipt for review."})
    return jsonify({"status": "pending", "message": "Still waiting for Safaricom confirmation. A delayed callback can still unlock your account automatically."})


@app.route("/payments/mpesa/callback", methods=["POST"])
def mpesa_callback():
    """Public Daraja callback. Only successful provider callbacks mark an activation paid."""
    payload = request.get_json(silent=True) or {}
    callback = (payload.get("Body") or {}).get("stkCallback") or {}
    checkout_id = callback.get("CheckoutRequestID")
    result_code = callback.get("ResultCode")
    if not checkout_id:
        app.logger.warning("M-Pesa callback missing CheckoutRequestID")
        return jsonify({"ResultCode": 0, "ResultDesc": "Callback received"}), 200
    payment = db().execute("SELECT * FROM payments WHERE reference=? AND payment_type IN ('activation','client_activation') ORDER BY id DESC LIMIT 1", (checkout_id,)).fetchone()
    if not payment:
        app.logger.warning("No pending payment for CheckoutRequestID %s", checkout_id)
        return jsonify({"ResultCode": 0, "ResultDesc": "Callback received"}), 200
    if payment["status"] == "paid":
        return jsonify({"ResultCode": 0, "ResultDesc": "Payment already processed"}), 200
    if str(result_code) == "0":
        metadata = (callback.get("CallbackMetadata") or {}).get("Item") or []
        items = {item.get("Name"): item.get("Value") for item in metadata if item.get("Name")}
        receipt = str(items.get("MpesaReceiptNumber", ""))
        amount = items.get("Amount")
        callback_phone = str(items.get("PhoneNumber", ""))
        try:
            payment_notes = json.loads(payment["notes"] or "{}")
        except (TypeError, ValueError):
            payment_notes = {}
        expected_phone = normalize_mpesa_phone(payment_notes.get("phone", ""))
        received_phone = normalize_mpesa_phone(callback_phone)
        # Validate the provider callback against the exact expected amount and normalized payer number.
        if amount is None or float(amount) != float(payment["amount"]) or not expected_phone or received_phone != expected_phone:
            db().execute("UPDATE payments SET status='failed',notes=? WHERE id=?",
                         ("Callback did not match expected amount or phone; requires manual review.", payment["id"]))
            db().commit()
            app.logger.error("M-Pesa callback validation mismatch for payment %s", payment["id"])
            return jsonify({"ResultCode": 0, "ResultDesc": "Callback received for review"}), 200
        # A receipt code may confirm only one payment. Duplicate callbacks for this
        # same payment are harmless; reuse on a different payment is rejected for review.
        used_receipt = db().execute(
            "SELECT id,user_id FROM payments WHERE mpesa_transaction_code=? AND id<>? AND status='paid' LIMIT 1",
            (receipt, payment["id"])
        ).fetchone() if receipt else None
        if not receipt or used_receipt:
            payment_notes.update({"notice": "Successful callback could not be safely matched to a unique receipt; admin review required."})
            db().execute("UPDATE payments SET notes=? WHERE id=?", (json.dumps(payment_notes), payment["id"]))
            db().commit()
            app.logger.error("M-Pesa receipt missing or reused for payment %s", payment["id"])
            return jsonify({"ResultCode": 0, "ResultDesc": "Callback received for review"}), 200
        conn = db()
        payment_notes.update({"receipt": receipt, "result": callback.get("ResultDesc", "Success"), "notice": "Safaricom callback confirmed successful payment."})
        conn.execute("UPDATE payments SET status='paid',notes=?,mpesa_transaction_code=? WHERE id=?",
                      (json.dumps(payment_notes), receipt, payment["id"]))
        conn.execute("UPDATE users SET payment_status='paid',mpesa_reference=? WHERE id=?", (receipt, payment["user_id"]))
        conn.commit()
    else:
        try:
            failed_notes = json.loads(payment["notes"] or "{}")
        except (TypeError, ValueError):
            failed_notes = {}
        failed_notes.update({"provider_result": callback.get("ResultDesc", "Payment failed"), "notice": "Safaricom reported that payment failed or was cancelled."})
        db().execute("UPDATE payments SET status='failed',notes=? WHERE id=?", (json.dumps(failed_notes), payment["id"]))
        db().commit()
    return jsonify({"ResultCode": 0, "ResultDesc": "Callback processed"}), 200

@app.route("/tutor")
@login_required
@roles("tutor")
def tutor_dashboard():
    user = current_user()
    apps = db().execute("""SELECT a.*,u.full_name AS client_name,u.username AS client_username
      FROM applications a JOIN users u ON u.id=a.client_id WHERE a.tutor_id=? ORDER BY a.id DESC""",(user["id"],)).fetchall()
    sessions = db().execute("""SELECT s.*,u.full_name AS client_name,u.username AS client_username
      FROM sessions s JOIN users u ON u.id=s.client_id WHERE s.tutor_id=? ORDER BY s.id DESC""",(user["id"],)).fetchall()
    return render_template("tutor_dashboard.html", user=user, applications=apps, sessions=sessions)

@app.route("/client")
@login_required
@roles("client")
def client_dashboard():
    user = current_user()
    applications = db().execute("""SELECT a.*,u.full_name AS tutor_name,u.username AS tutor_username,u.country
      FROM applications a JOIN users u ON u.id=a.tutor_id WHERE a.client_id=? ORDER BY a.id DESC""",(user["id"],)).fetchall()
    sessions = db().execute("""SELECT s.*,u.full_name AS tutor_name,u.username AS tutor_username
      FROM sessions s JOIN users u ON u.id=s.tutor_id WHERE s.client_id=? ORDER BY s.id DESC""",(user["id"],)).fetchall()
    return render_template("client_dashboard.html", user=user, applications=applications, sessions=sessions)

@app.route("/browse")
@login_required
@roles("tutor")
def browse_clients():
    user=current_user()
    busy = db().execute("SELECT id FROM sessions WHERE tutor_id=? AND status='active' AND date(end_date)>=date('now')",(user["id"],)).fetchone()
    # Applications are private to each tutor: hide only clients this tutor has
    # already applied to, never clients applied to by other tutors.
    applied_rows = db().execute(
        "SELECT client_id, status FROM applications WHERE tutor_id=?", (user["id"],)
    ).fetchall()
    applied_client_ids = {row["client_id"] for row in applied_rows}
    application_status_by_client = {row["client_id"]: row["status"] for row in applied_rows}
    clients = db().execute("""SELECT * FROM users
        WHERE role='client' AND is_approved=1 AND is_active=1
          AND profile_confirmed=1 AND profile_draft=0
          AND id NOT IN (SELECT client_id FROM applications WHERE tutor_id=?)
        ORDER BY RANDOM()""", (user["id"],)).fetchall()
    return render_template("browse.html", clients=clients, busy=bool(busy), user=user,
                           applied_client_ids=applied_client_ids,
                           application_status_by_client=application_status_by_client)

@app.route("/apply/<int:client_id>", methods=["POST"])
@login_required
@roles("tutor")
def apply(client_id):
    user=current_user()
    active = db().execute("SELECT id FROM sessions WHERE tutor_id=? AND status='active' AND date(end_date)>=date('now')",(user["id"],)).fetchone()
    existing_application = db().execute("SELECT id FROM applications WHERE tutor_id=? AND client_id=?", (user["id"], client_id)).fetchone()
    pending = db().execute("SELECT id FROM applications WHERE tutor_id=? AND status IN ('pending','forwarded','accepted')",(user["id"],)).fetchone()
    client = db().execute("SELECT id FROM users WHERE id=? AND role='client' AND is_approved=1 AND is_active=1 AND profile_confirmed=1 AND profile_draft=0",(client_id,)).fetchone()
    if existing_application:
        flash("You have already applied to this client. Check My Applications for the status.", "info")
    elif active or pending:
        flash("You already have an active tuition period or an application awaiting a decision.", "error")
    elif not client:
        flash("That client is not currently available.", "error")
    else:
        db().execute("INSERT INTO applications(tutor_id,client_id,message,status,created_at,experience,approach,availability) VALUES(?,?,?,?,?,?,?,?)",
          (user["id"],client_id,request.form.get("message","").strip(),"pending",datetime.now().isoformat(timespec="minutes"),
           request.form.get("experience","").strip(),request.form.get("approach","").strip(),request.form.get("availability","").strip()))
        db().commit(); flash("Application submitted successfully! Thank you. We will email you with the session start date and time once the arrangement has been confirmed.", "success")
    return redirect(url_for("tutor_dashboard") + "#my-applications")

@app.route("/application/<int:app_id>/cancel", methods=["POST"])
@login_required
@roles("tutor")
def cancel_application(app_id):
    user = current_user()
    application = db().execute(
        "SELECT id, status FROM applications WHERE id=? AND tutor_id=?",
        (app_id, user["id"])
    ).fetchone()
    if not application:
        flash("Application not found, or it has already been removed.", "error")
    elif application["status"] not in ("pending", "forwarded"):
        flash("This application can no longer be cancelled because the admin has already processed it.", "error")
    else:
        # Delete only this tutor's unprocessed request. Other tutors' applications
        # for the same client are not affected.
        db().execute("DELETE FROM applications WHERE id=? AND tutor_id=?", (app_id, user["id"]))
        db().commit()
        flash("Application cancelled and removed from the coordination queue.", "success")
    return redirect(url_for("tutor_dashboard") + "#my-applications")

@app.route("/admin/applications/active-ids")
@admin_required
def admin_application_active_ids():
    ids = [row["id"] for row in db().execute("SELECT id FROM applications ORDER BY id DESC").fetchall()]
    response = jsonify({"ids": ids})
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response

@app.route("/admin/activate", methods=["GET", "POST"])
def admin_activate():
    """One-time admin activation using the password configured in the local .env file."""
    if current_admin():
        admin = current_admin()
        if not (admin["admin_security_question"] or "").strip():
            return redirect(url_for("admin_security_question"))
        return redirect(url_for("admin_dashboard"))
    configured_password = os.environ.get("ADMIN_PASSWORD", "").strip()
    error = ""
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        supplied_password = request.form.get("password", "")
        if username != "admin":
            error = "Use the setup username: admin."
        elif not configured_password or configured_password.startswith("replace-with-"):
            error = "Admin activation is not configured. Set a real ADMIN_PASSWORD in your .env file, then restart JamboClass."
        elif not secrets.compare_digest(supplied_password, configured_password):
            error = "The setup password does not match ADMIN_PASSWORD in your .env file."
        else:
            conn = db()
            existing = conn.execute("SELECT id FROM users WHERE role='admin' ORDER BY id LIMIT 1").fetchone()
            password_hash = generate_password_hash(configured_password)
            now = datetime.now().isoformat(timespec="minutes")
            if existing:
                admin_id = existing["id"]
                conn.execute("UPDATE users SET username='admin', email='admin@jamboclass.local', password_hash=?, admin_security_question='', admin_security_answer_hash='' WHERE id=?", (password_hash, admin_id))
            else:
                conn.execute("INSERT INTO users(username,email,password_hash,role,full_name,is_approved,payment_status,created_at,admin_security_question,admin_security_answer_hash) VALUES(?,?,?,?,?,?,?,?,?,?)",
                             ("admin", "admin@jamboclass.local", password_hash, "admin", "Site Administrator", 1, "paid", now, "", ""))
                admin_id = conn.execute("SELECT id FROM users WHERE role='admin' AND username='admin'").fetchone()["id"]
            conn.commit()
            session.clear()
            session["admin_id"] = admin_id
            flash("Administrator activated. Set your security question to enter the control room.", "success")
            return redirect(url_for("admin_security_question"))
    return render_template("admin_activate.html", error=error)



@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    # If already signed in as admin, go straight to the control room.
    if current_admin():
        return redirect(url_for("admin_dashboard"))
    if request.method == "POST":
        identity = request.form.get("identity", "").strip()
        password = request.form.get("password", "")
        admin = db().execute(
            "SELECT * FROM users WHERE role='admin' AND (username=? OR email=?)",
            (identity, identity.lower())
        ).fetchone()
        if admin and check_password_hash(admin["password_hash"], password):
            session.clear()
            session["admin_id"] = admin["id"]
            flash("Administrator sign-in successful.", "success")
            return redirect(url_for("admin_dashboard"))
        flash("Invalid administrator username/email or password.", "error")
    return render_template("admin_login.html")

@app.route("/admin/forgot-password", methods=["GET", "POST"])
def admin_forgot_password():
    question = ""
    identity = ""
    if request.method == "POST":
        identity = request.form.get("identity", "").strip()
        # The first submit only loads the saved question; it must not try to validate an answer yet.
        if not request.form.get("lookup"):
            answer = request.form.get("answer", "").strip().casefold()
            new_password = request.form.get("new_password", "")
            confirm = request.form.get("confirm_password", "")
            admin = db().execute("SELECT * FROM users WHERE role='admin' AND (username=? OR email=?)", (identity, identity.lower())).fetchone()
            if not admin:
                flash("Administrator account was not found. Check the username or email.", "error")
            elif not (admin["admin_security_question"] or "").strip() or not (admin["admin_security_answer_hash"] or "").strip():
                flash("A security question has not been configured yet. Sign in using your administrator setup credentials, then set one in Admin Security Settings.", "error")
            elif not check_password_hash(admin["admin_security_answer_hash"], answer):
                flash("The security answer is incorrect.", "error")
            elif len(new_password) < 10:
                flash("Choose a new password with at least 10 characters.", "error")
            elif new_password != confirm:
                flash("The new passwords do not match.", "error")
            else:
                db().execute("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(new_password), admin["id"]))
                db().commit()
                flash("Administrator password reset successfully. You can now sign in.", "success")
                return redirect(url_for("admin_login"))
    if request.method == "GET":
        identity = request.args.get("identity", "").strip()
    if identity:
        row = db().execute("SELECT admin_security_question FROM users WHERE role='admin' AND (username=? OR email=?)", (identity, identity.lower())).fetchone()
        if row: question = row["admin_security_question"] or ""
    return render_template("admin_forgot_password.html", question=question, identity=identity)

@app.route("/admin/security-question", methods=["GET", "POST"])
@admin_required
def admin_security_question():
    admin = current_admin()
    if request.method == "POST":
        current = request.form.get("current_password", "")
        question = request.form.get("question", "").strip()
        answer = request.form.get("answer", "").strip().casefold()
        if not check_password_hash(admin["password_hash"], current):
            flash("Enter your current administrator password to save recovery settings.", "error")
        elif len(question) < 8 or len(answer) < 2:
            flash("Enter a clear security question (at least 8 characters) and an answer.", "error")
        else:
            db().execute("UPDATE users SET admin_security_question=?, admin_security_answer_hash=? WHERE id=?",
                         (question, generate_password_hash(answer), admin["id"]))
            db().commit()
            flash("Admin security question saved. Keep the answer memorable and private.", "success")
            return redirect(url_for("admin_dashboard"))
    return render_template("admin_security_question.html", admin=admin)

@app.route("/admin/change-password", methods=["GET", "POST"])
@admin_required
def admin_change_password():
    admin = current_admin()
    if request.method == "POST":
        current = request.form.get("current_password", "")
        new = request.form.get("new_password", "")
        confirm = request.form.get("confirm_password", "")
        if not check_password_hash(admin["password_hash"], current):
            flash("Current password is incorrect.", "error")
        elif len(new) < 8:
            flash("New password must be at least 8 characters.", "error")
        elif new != confirm:
            flash("New passwords do not match.", "error")
        else:
            db().execute("UPDATE users SET password_hash=? WHERE id=?",
                         (generate_password_hash(new), admin["id"]))
            db().commit()
            flash("Administrator password changed successfully.", "success")
            return redirect(url_for("admin_dashboard"))
    return render_template("admin_change_password.html")

@app.route("/admin/logout")
def admin_logout():
    session.pop("admin_id", None)
    flash("Administrator signed out.", "success")
    return redirect(url_for("admin_login"))

def get_withdrawal_window_settings():
    """Read the admin-configurable withdrawal schedule, with safe defaults."""
    defaults = {"withdrawal_days": "1,4", "withdrawal_start": "14:00", "withdrawal_end": "22:00", "withdrawal_enabled": "1"}
    rows = db().execute("SELECT setting_key, setting_value FROM app_settings WHERE setting_key IN ('withdrawal_days','withdrawal_start','withdrawal_end','withdrawal_enabled')").fetchall()
    values = dict(defaults)
    values.update({row[0]: row[1] for row in rows})
    try:
        days = sorted({int(x) for x in values["withdrawal_days"].split(",") if x.strip() and 0 <= int(x) <= 6})
    except (ValueError, TypeError):
        days = [1, 4]
    def valid_time(value, fallback):
        try:
            datetime.strptime(value, "%H:%M")
            return value
        except (ValueError, TypeError):
            return fallback
    start = valid_time(values.get("withdrawal_start"), "14:00")
    end = valid_time(values.get("withdrawal_end"), "22:00")
    enabled = values.get("withdrawal_enabled", "1") == "1"
    return {"days": days, "start": start, "end": end, "enabled": enabled}

@app.route("/admin/withdrawal-window", methods=["POST"])
@admin_required
def admin_update_withdrawal_window():
    selected_days = request.form.getlist("days")
    try:
        days = sorted({int(day) for day in selected_days if 0 <= int(day) <= 6})
    except (TypeError, ValueError):
        days = []
    start = (request.form.get("start_time") or "").strip()
    end = (request.form.get("end_time") or "").strip()
    try:
        start_dt = datetime.strptime(start, "%H:%M")
        end_dt = datetime.strptime(end, "%H:%M")
        if start_dt >= end_dt:
            raise ValueError
    except ValueError:
        flash("Choose valid opening and closing times. The closing time must be later than the opening time on the same day.", "error")
        return redirect(url_for("admin_dashboard") + "#withdrawal-window")
    enabled = "1" if request.form.get("enabled") == "1" else "0"
    values = {"withdrawal_days": ",".join(map(str, days)), "withdrawal_start": start, "withdrawal_end": end, "withdrawal_enabled": enabled}
    for key, value in values.items():
        db().execute("INSERT INTO app_settings(setting_key,setting_value) VALUES(?,?) ON CONFLICT(setting_key) DO UPDATE SET setting_value=EXCLUDED.setting_value", (key, value))
    db().commit()
    flash("Withdrawal window settings saved. " + ("Withdrawals are enabled on the selected schedule." if enabled == "1" else "Withdrawals are currently paused."), "success")
    return redirect(url_for("admin_dashboard") + "#withdrawal-window")

@app.route("/admin/activation-fee", methods=["POST"])
@admin_required
def admin_update_activation_fee():
    raw_value = (request.form.get("activation_fee_kes") or "").strip()
    try:
        amount = int(raw_value)
        if amount < 1 or amount > 100000:
            raise ValueError()
    except ValueError:
        flash("Enter a whole-number activation fee between KSh 1 and KSh 100,000.", "error")
        return redirect(url_for("admin_dashboard") + "#activation-fee")
    db().execute("INSERT INTO app_settings(setting_key,setting_value) VALUES('activation_fee_kes',?) ON CONFLICT(setting_key) DO UPDATE SET setting_value=EXCLUDED.setting_value", (str(amount),))
    db().commit()
    flash(f"Activation fee updated to KSh {amount:,}. Valid promo codes now receive a 40% discount.", "success")
    return redirect(url_for("admin_dashboard") + "#activation-fee")


@app.route("/payment-receipt", methods=["GET", "POST"])
@login_required
@roles("tutor", "client")
def submit_payment_receipt():
    """Capture a user-pasted M-Pesa confirmation SMS; admin must still verify it."""
    user = current_user()
    if request.method == "POST":
        receipt_text = (request.form.get("receipt_text") or "").strip()
        match = re.search(r"\b([A-Z0-9]{10})\s+Confirmed\b", receipt_text, re.IGNORECASE)
        if not receipt_text or not match:
            flash("We could not find a 10-character M-Pesa transaction code followed by 'Confirmed'. Paste the full confirmation SMS.", "error")
        else:
            extracted_code = match.group(1).upper()
            conn = db()
            # A receipt code must not be attached to multiple payment records.
            code_owner = conn.execute(
                "SELECT id,user_id,status FROM payments WHERE UPPER(COALESCE(mpesa_transaction_code,''))=? LIMIT 1",
                (extracted_code,)
            ).fetchone()
            if code_owner and (not (code_owner["user_id"] == user["id"] and code_owner["status"] == "paid")):
                flash("That M-Pesa transaction code is already recorded against another payment or is awaiting verification. Contact the administrator if you believe this is an error.", "error")
                return redirect(url_for("submit_payment_receipt"))
            existing = conn.execute(
                """SELECT id,notes FROM payments
                   WHERE user_id=? AND payment_type IN ('activation','client_activation','manual_activation_receipt')
                   ORDER BY id DESC LIMIT 1""", (user["id"],)
            ).fetchone()
            if existing:
                try:
                    notes_data = json.loads(existing["notes"] or "{}")
                    if not isinstance(notes_data, dict):
                        notes_data = {}
                except (ValueError, TypeError):
                    notes_data = {}
                notes_data["user_submitted_receipt_sms"] = receipt_text
                notes_data["receipt_code_submitted_at"] = datetime.now().isoformat(timespec="seconds")
                conn.execute("UPDATE payments SET mpesa_transaction_code=?, notes=? WHERE id=?",
                             (extracted_code, json.dumps(notes_data), existing["id"]))
            else:
                now = datetime.now().isoformat(timespec="seconds")
                fee = activation_fee_details("Kenya", False)
                conn.execute(
                    """INSERT INTO payments
                    (user_id,amount,payment_type,status,reference,notes,payment_method,created_at,currency,base_amount_kes,exchange_rate,mpesa_transaction_code)
                    VALUES(?,?,?,'pending',?,?,?,?,?,?,?,?)""",
                    (user["id"], fee["amount"], "manual_activation_receipt", extracted_code,
                     json.dumps({"user_submitted_receipt_sms": receipt_text,
                                 "notice": "Receipt supplied by user; awaiting admin verification."}),
                     "M-Pesa receipt SMS", now, "KES", fee["base_amount_kes"], 1.0, extracted_code)
                )
            conn.commit()
            if code_owner and code_owner["user_id"] == user["id"] and code_owner["status"] == "paid":
                conn.execute("UPDATE users SET payment_status='paid' WHERE id=?", (user["id"],))
                conn.commit()
                flash("This transaction code already belongs to your confirmed payment. Your account is unlocked.", "success")
                return redirect(url_for("dashboard"))
            flash(f"M-Pesa transaction code {extracted_code} saved for admin review. A pasted SMS cannot independently prove payment; your account unlocks automatically when Safaricom's callback confirms payment.", "success")
            return redirect(url_for("submit_payment_receipt"))
    latest = db().execute(
        """SELECT mpesa_transaction_code,status,created_at FROM payments
           WHERE user_id=? AND payment_type IN ('activation','client_activation','manual_activation_receipt')
           ORDER BY id DESC LIMIT 1""", (user["id"],)
    ).fetchone()
    return render_template("payment_receipt.html", user=user, latest_payment=latest)


@app.route("/admin")
@admin_required
def admin_dashboard():
    users = db().execute("""SELECT u.*,
      (SELECT COUNT(*) FROM applications a WHERE a.client_id=u.id) AS applications_received
      FROM users u WHERE u.role!='admin' ORDER BY u.created_at DESC""").fetchall()
    applications = db().execute("""SELECT a.*,t.full_name AS tutor_name,t.username AS tutor_username,
      c.full_name AS client_name,c.username AS client_username FROM applications a
      JOIN users t ON t.id=a.tutor_id JOIN users c ON c.id=a.client_id ORDER BY a.id DESC""").fetchall()
    payments = db().execute("""SELECT p.*,u.username,u.full_name FROM payments p JOIN users u ON u.id=p.user_id ORDER BY p.id DESC""").fetchall()
    sessions = db().execute("""SELECT s.*,t.full_name AS tutor_name,c.full_name AS client_name FROM sessions s
      JOIN users t ON t.id=s.tutor_id JOIN users c ON c.id=s.client_id ORDER BY s.id DESC""").fetchall()
    tutors = db().execute("SELECT id,full_name,username FROM users WHERE role='tutor' ORDER BY full_name").fetchall()
    client_count = db().execute("SELECT COUNT(*) FROM users WHERE role='client'").fetchone()[0]
    tutor_count = db().execute("SELECT COUNT(*) FROM users WHERE role='tutor'").fetchone()[0]
    active_client_count = db().execute("SELECT COUNT(*) FROM users WHERE role='client' AND is_active=1 AND is_approved=1 AND profile_confirmed=1 AND profile_draft=0").fetchone()[0]
    # Normalize status matching and make verified pending requests a first-class admin queue.
    withdrawals=db().execute("""SELECT w.*,u.full_name AS tutor_name,u.username AS tutor_username
        FROM withdrawals w JOIN users u ON u.id=w.tutor_id
        ORDER BY CASE WHEN LOWER(TRIM(COALESCE(w.status,'')))='pending' AND COALESCE(w.verified_at,'')!='' THEN 0
                      WHEN LOWER(TRIM(COALESCE(w.status,'')))='awaiting_verification' THEN 1
                      ELSE 2 END, w.id DESC""").fetchall()
    pending_withdrawals=db().execute("""SELECT w.*,u.full_name AS tutor_name,u.username AS tutor_username
        FROM withdrawals w JOIN users u ON u.id=w.tutor_id
        WHERE LOWER(TRIM(COALESCE(w.status,'')))='pending' AND COALESCE(w.verified_at,'')!=''
        ORDER BY w.id ASC""").fetchall()
    return render_template("admin_dashboard.html", users=users, applications=applications, payments=payments, sessions=sessions, tutors=tutors, withdrawals=withdrawals, pending_withdrawals=pending_withdrawals, withdrawal_window_settings=get_withdrawal_window_settings(), activation_fee_kes=get_activation_fee_kes(), english_speaking_countries=ENGLISH_SPEAKING_COUNTRIES, client_count=client_count, tutor_count=tutor_count, active_client_count=active_client_count)

@app.route("/admin/email-tutors", methods=["POST"])
@admin_required
def admin_email_tutors():
    subject = request.form.get("subject", "").strip()
    body = request.form.get("body", "").strip()
    selected = request.form.getlist("tutor_ids")
    if not subject or not body or not selected:
        flash("Choose at least one tutor and enter an email subject and message.", "error")
        return redirect(url_for("admin_dashboard") + "#email-tutors")
    sent = failed = 0
    for tutor in db().execute("SELECT id,email,full_name FROM users WHERE role='tutor'").fetchall():
        if str(tutor["id"]) not in selected: continue
        ok, _ = send_email(tutor["email"], subject, f"Hello {tutor['full_name']},\n\n{body}\n\nJamboClass Admin")
        sent += int(ok); failed += int(not ok)
    flash(f"Bulk email result: {sent} sent, {failed} failed. Check Brevo configuration/logs for failures.", "success" if failed == 0 else "error")
    return redirect(url_for("admin_dashboard") + "#email-tutors")

@app.route("/admin/client/create", methods=["POST"])
@admin_required
def admin_create_client():
    full_name=request.form.get("full_name","").strip()
    username=request.form.get("username","").strip()
    email=request.form.get("email","").strip().lower()
    password=request.form.get("password","")
    phone=request.form.get("phone","").strip()
    bio=request.form.get("bio","").strip()
    try:
        rate=float(request.form.get("hourly_rate","0") or 0)
        hours=float(request.form.get("hours_per_day","1") or 1)
        if rate < 0 or hours < 0: raise ValueError()
    except ValueError:
        flash("Hourly rate and hours per day must be valid non-negative numbers.","error")
        return redirect(url_for("admin_dashboard")+"#create-client")
    photo_name=""
    photo=request.files.get("profile_photo")
    if photo and photo.filename:
        ext=photo.filename.rsplit(".",1)[-1].lower() if "." in photo.filename else ""
        if ext not in ALLOWED_IMAGE_EXTENSIONS:
            flash("Profile photo must be PNG, JPG, JPEG, WEBP or GIF.","error")
            return redirect(url_for("admin_dashboard")+"#create-client")
        photo_name=secure_filename(f"client_{username}_{int(datetime.now().timestamp())}.{ext}")
        photo.save(os.path.join(UPLOAD_DIR,photo_name))
    if not full_name or len(username)<3 or not email or len(password)<8:
        flash("Enter a full name, valid email, username (3+ characters), and password (8+ characters).","error")
        return redirect(url_for("admin_dashboard")+"#create-client")
    try:
        db().execute("""INSERT INTO users
        (username,email,password_hash,role,full_name,phone,country,bio,hourly_rate,is_approved,is_active,payment_status,created_at,
        timezone,learning_level,teaching_language,lesson_format,hours_per_day,days_per_week,preferred_schedule,start_date,
        special_requirements,profile_photo,admin_notes,profile_confirmed,profile_draft)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (username,email,generate_password_hash(password),"client",full_name,phone,request.form.get("country","Kenya").strip(),bio,rate,1,0,"paid",
        datetime.now().isoformat(timespec="minutes"),request.form.get("timezone","Africa/Nairobi").strip(),
        request.form.get("learning_level","").strip(),request.form.get("teaching_language","English").strip(),
        request.form.get("lesson_format","Online (Zoom/Google Meet)").strip(),hours,
        request.form.get("days_per_week","").strip(),request.form.get("preferred_schedule","").strip(),
        request.form.get("start_date","").strip(),request.form.get("special_requirements","").strip(),
        photo_name,request.form.get("admin_notes","").strip(),0,1))
        db().commit()
        flash("Client profile saved as a hidden draft. Confirm the details, untick Keep as draft, save, then use Make active when ready.","success")
    except Exception:
        flash("That username or email is already registered.","error")
    return redirect(url_for("admin_dashboard")+"#clients")

@app.route("/admin/client/<int:client_id>/assign", methods=["POST"])
@admin_required
def admin_assign_tutor(client_id):
    client = db().execute("SELECT * FROM users WHERE id=? AND role='client'", (client_id,)).fetchone()
    tutor_id = request.form.get("tutor_id", type=int)
    tutor = db().execute("SELECT * FROM users WHERE id=? AND role='tutor'", (tutor_id,)).fetchone()
    if not client or not tutor:
        flash("Choose a valid client and tutor.", "error")
    else:
        existing = db().execute("SELECT id FROM sessions WHERE client_id=? AND status IN ('proposed','active')", (client_id,)).fetchone()
        if existing:
            flash("This client already has a proposed or active tutor allocation.", "error")
        else:
            db().execute("INSERT INTO sessions(tutor_id,client_id,status,created_at) VALUES(?,?,?,?)",
                         (tutor_id, client_id, "proposed", datetime.now().isoformat(timespec="minutes")))
            db().commit()
            flash(f"Tutor {tutor['full_name']} allocated to {client['full_name']}. Set the tuition hours and amount in the Sessions section.", "success")
    return redirect(url_for("admin_dashboard") + "#clients")

@app.route("/admin/user/<int:user_id>", methods=["POST"])
@admin_required
def admin_user(user_id):
    action=request.form.get("action")
    user=db().execute("SELECT * FROM users WHERE id=? AND role!='admin'",(user_id,)).fetchone()
    if not user: flash("Member not found.", "error"); return redirect(url_for("admin_dashboard"))
    if action == "delete_tutor":
        if user["role"] != "tutor":
            flash("Only tutor accounts can be permanently deleted from this action.", "error")
            return redirect(url_for("admin_dashboard") + "#members")
        conn = db()
        try:
            # Delete tutor-owned or tutor-linked records before deleting the account.
            conn.execute("DELETE FROM messages WHERE sender_id=? OR recipient_id=?", (user_id, user_id))
            conn.execute("DELETE FROM sessions WHERE tutor_id=? OR client_id=?", (user_id, user_id))
            conn.execute("DELETE FROM applications WHERE tutor_id=? OR client_id=?", (user_id, user_id))
            conn.execute("DELETE FROM lesson_earning_records WHERE tutor_id=? OR client_id=?", (user_id, user_id))
            conn.execute("DELETE FROM withdrawals WHERE tutor_id=?", (user_id,))
            conn.execute("DELETE FROM tutor_balance_adjustments WHERE tutor_id=?", (user_id,))
            conn.execute("DELETE FROM payments WHERE user_id=?", (user_id,))
            conn.execute("DELETE FROM password_resets WHERE user_id=?", (user_id,))
            conn.execute("UPDATE users SET referred_by=NULL WHERE referred_by=?", (user_id,))
            result = conn.execute("DELETE FROM users WHERE id=? AND role='tutor'", (user_id,))
            if result.rowcount != 1:
                raise RuntimeError("The tutor account was not deleted.")
            conn.commit()
            flash(f"Tutor account {user['username']} and its linked records were permanently deleted.", "success")
        except Exception as exc:
            conn.rollback()
            app.logger.exception("Could not permanently delete tutor id=%s", user_id)
            flash(f"Deletion failed: {exc}", "error")
        return redirect(url_for("admin_dashboard") + "#members")
    if action == "approve":
        db().execute("UPDATE users SET is_approved=1 WHERE id=?",(user_id,))
        flash("Account approved.", "success")
    elif action == "active":
        if user["role"] == "client" and not user["is_active"]:
            # Admin's Set Active action confirms the profile and clears draft status
            # so there is no separate confirmation step for admin-created clients.
            db().execute("UPDATE users SET is_active=1, is_approved=1, profile_confirmed=1, profile_draft=0 WHERE id=?", (user_id,))
            flash("Client profile confirmed and made visible to tutors.", "success")
        else:
            # For clients already active (and for tutor visibility controls), toggle off.
            db().execute("UPDATE users SET is_active=0 WHERE id=?", (user_id,))
            flash("Profile visibility updated.", "success")
    elif action == "rate":
        try:
            rate=float(request.form.get("hourly_rate","0"))
            if rate < 0: raise ValueError()
            db().execute("UPDATE users SET hourly_rate=? WHERE id=?",(rate,user_id))
            flash("Hourly rate saved.", "success")
        except ValueError: flash("Enter a valid non-negative hourly rate.", "error")
    elif action == "verify_payment":
        db().execute("UPDATE users SET payment_status='paid',is_approved=1 WHERE id=?",(user_id,))
        db().execute("UPDATE payments SET status='paid' WHERE user_id=? AND payment_type IN ('activation','client_activation','manual_activation_receipt') AND status='pending'",(user_id,))
        flash("Activation payment marked as verified. Client visibility remains controlled by the admin.", "success")
    elif action == "reject_payment":
        db().execute("UPDATE payments SET status='rejected' WHERE user_id=? AND payment_type IN ('activation','client_activation','manual_activation_receipt') AND status='pending'",(user_id,))
        flash("Payment submission marked rejected. Contact the member if they need to resubmit.", "success")
    elif action == "save_profile":
        try:
            rate=float(request.form.get("hourly_rate",user["hourly_rate"] or 0) or 0)
            hours=float(request.form.get("hours_per_day",user["hours_per_day"] or 1) or 0)
            if rate < 0 or hours < 0: raise ValueError()
            photo_name=user["profile_photo"] or ""
            photo=request.files.get("profile_photo")
            if photo and photo.filename:
                ext=photo.filename.rsplit(".",1)[-1].lower() if "." in photo.filename else ""
                if ext not in ALLOWED_IMAGE_EXTENSIONS: raise ValueError()
                photo_name=secure_filename(f"client_{user_id}_{int(datetime.now().timestamp())}.{ext}")
                photo.save(os.path.join(UPLOAD_DIR,photo_name))
            # Editing a client profile starts a fresh client listing. Remove the old
            # client-specific application/session records first (sessions reference applications).
            # Keep the registered account and login intact, but force the listing hidden as a draft
            # until the admin reviews it and explicitly activates it again.
            if user["role"] == "client":
                db().execute("DELETE FROM sessions WHERE client_id=?", (user_id,))
                db().execute("DELETE FROM applications WHERE client_id=?", (user_id,))
            db().execute("""UPDATE users SET full_name=?,email=?,phone=?,country='Kenya',bio=?,hourly_rate=?,
              timezone=?,learning_level=?,teaching_language=?,lesson_format=?,hours_per_day=?,days_per_week=?,
              preferred_schedule=?,start_date=?,special_requirements=?,profile_photo=?,admin_notes=?,
              profile_confirmed=?,profile_draft=?,is_active=? WHERE id=?""",
              (request.form.get("full_name",user["full_name"]).strip(),request.form.get("email",user["email"]).strip().lower(),
               request.form.get("phone","").strip(),request.form.get("bio","").strip(),rate,
               request.form.get("timezone",user["timezone"] or "Africa/Nairobi").strip(),
               request.form.get("learning_level",user["learning_level"] or "").strip(),
               request.form.get("teaching_language",user["teaching_language"] or "English").strip(),
               request.form.get("lesson_format",user["lesson_format"] or "Online (Zoom/Google Meet)").strip(),
               hours,request.form.get("days_per_week",user["days_per_week"] or "").strip(),
               request.form.get("preferred_schedule",user["preferred_schedule"] or "").strip(),
               request.form.get("start_date",user["start_date"] or "").strip(),
               request.form.get("special_requirements",user["special_requirements"] or "").strip(),
               photo_name,request.form.get("admin_notes",user["admin_notes"] or "").strip(),
               0, 1, 0, user_id))
            flash("Client details saved as a new hidden draft. Previous applications and tuition sessions for this client were cleared. Review the new profile, then use Make active when ready.","success")
        except ValueError:
            flash("Enter valid non-negative rate/hours and a supported image file.","error")
    db().commit()
    return redirect(url_for("admin_dashboard"))

@app.route("/admin/application/<int:app_id>", methods=["POST"])
@admin_required
def admin_application(app_id):
    application=db().execute("SELECT * FROM applications WHERE id=?",(app_id,)).fetchone()
    if not application: flash("Application not found.", "error"); return redirect(url_for("admin_dashboard"))
    action=request.form.get("action")
    if action=="forward":
        db().execute("UPDATE applications SET status='forwarded' WHERE id=?",(app_id,))
        flash("Application marked as forwarded to the client.", "success")
    elif action=="decline":
        db().execute("UPDATE applications SET status='declined' WHERE id=?",(app_id,))
        flash("Application declined.", "success")
    elif action=="accept":
        existing=db().execute("SELECT id FROM sessions WHERE application_id=?",(app_id,)).fetchone()
        if existing:
            flash("A tuition session already exists for this application.","error")
            return redirect(url_for("admin_dashboard")+"#applications")
        tutor=db().execute("SELECT id,email,full_name FROM users WHERE id=? AND role='tutor'",(application["tutor_id"],)).fetchone()
        client=db().execute("SELECT id,email,full_name,country FROM users WHERE id=? AND role='client'",(application["client_id"],)).fetchone()
        if not tutor or not client or not tutor["email"] or not client["email"]:
            flash("Both tutor and client must have email addresses before allocating the tutor.","error")
            return redirect(url_for("admin_dashboard")+"#applications")
        room="jamboclass-"+secrets.token_urlsafe(18).replace("-", "").replace("_", "")
        code=''.join(secrets.choice('0123456789') for _ in range(10))
        cur=db().execute("INSERT INTO sessions(tutor_id,client_id,application_id,status,created_at,room_name,session_code) VALUES(?,?,?,?,?,?,?) RETURNING id",
          (application["tutor_id"],application["client_id"],app_id,"proposed",datetime.now().isoformat(timespec="minutes"),room,code))
        sid=cur.fetchone()[0]
        country=client["country"] or "Not specified"
        subject="JamboClass: tutor allocation and lesson access code"
        body=("Your JamboClass tutor allocation has been reviewed and created.\n\n"
              f"Client name: {client['full_name']}\nClient country: {country}\nTutor name: {tutor['full_name']}\n"
              f"Lesson access code: {code}\n\n"
              "Both the tutor and client use this same 10-digit code in their own JamboClass Tuition Sessions area. "
              "The video room link is deliberately shown only inside the tuition session after the invitation emails have been sent. "
              "When entering, check the displayed tutor/client details before confirming. If the details do not match your arrangement, cancel and contact the administrator.\n\n"
              "If you leave the video room, return to Tuition Sessions and enter the same code again to rejoin.\n\nJamboClass")
        tutor_ok,tutor_info=send_email(tutor["email"],subject,"Hello "+tutor["full_name"]+",\n\n"+body)
        client_ok,client_info=send_email(client["email"],subject,"Hello "+client["full_name"]+",\n\n"+body)
        if tutor_ok and client_ok:
            db().execute("UPDATE applications SET status='accepted' WHERE id=?",(app_id,))
            db().execute("UPDATE sessions SET invitations_sent=1,email_sent_at=? WHERE id=?",(datetime.now().isoformat(timespec="seconds"),sid))
            db().commit()
            flash("Tutor allocated. Both invitation emails were sent; the code and room entry are now available in Tuition Sessions.","success")
        else:
            db().execute("UPDATE sessions SET invitations_sent=0 WHERE id=?",(sid,))
            db().commit()
            flash("Session record created, but one or both emails failed. The video link remains hidden. Check Brevo configuration, then use Retry invitation emails on this session.","error")
    db().commit()
    return redirect(url_for("admin_dashboard"))

@app.route("/admin/email/tutor-success/<int:tutor_id>", methods=["POST"])
@admin_required
def admin_email_tutor_success(tutor_id):
    tutor=db().execute("SELECT * FROM users WHERE id=? AND role='tutor'",(tutor_id,)).fetchone()
    if not tutor: flash("Tutor not found.","error")
    else:
        message=request.form.get("message", "Congratulations on your teaching success with JamboClass. Thank you for your dedication to your learner.").strip()
        ok,info=send_email(tutor["email"],"JamboClass: teaching success",f"Hello {tutor['full_name']},\n\n{message}\n\nThank you,\nJamboClass Admin")
        flash(info if ok else info,"success" if ok else "error")
    return redirect(url_for("admin_dashboard")+"#members")

def tutor_earned_summary(tutor_id, hourly_rate):
    """Return tracked-session earnings plus administrator-recorded lesson earnings."""
    now = datetime.now()
    rows = db().execute(
        "SELECT tracked_minutes, room_started_at, tutor_last_seen, client_last_seen, status, agreed_hours, amount_due "
        "FROM sessions WHERE tutor_id=? AND status IN ('active','completed')", (tutor_id,)
    ).fetchall()
    total_minutes = 0.0
    for row in rows:
        minutes = float(row['tracked_minutes'] or 0)
        segment = row['room_started_at'] or ''
        if segment:
            try:
                started = datetime.fromisoformat(segment)
                tutor_seen = datetime.fromisoformat(row['tutor_last_seen']) if row['tutor_last_seen'] else None
                client_seen = datetime.fromisoformat(row['client_last_seen']) if row['client_last_seen'] else None
                tutor_recent = tutor_seen is not None and (now - tutor_seen).total_seconds() < 45
                client_recent = client_seen is not None and (now - client_seen).total_seconds() < 45
                if tutor_recent and client_recent:
                    minutes += max(0.0, (now - started).total_seconds() / 60.0)
            except (ValueError, TypeError):
                pass
        total_minutes += minutes
    rate = float(hourly_rate or 0)
    if rate <= 0:
        fallback = db().execute(
            "SELECT amount_due, agreed_hours FROM sessions WHERE tutor_id=? AND status IN ('active','completed') AND agreed_hours>0 ORDER BY id DESC LIMIT 1",
            (tutor_id,)
        ).fetchone()
        if fallback:
            rate = float(fallback['amount_due'] or 0) / float(fallback['agreed_hours'] or 1)
    tracked_earnings = (total_minutes / 60.0) * max(0.0, rate)
    manual = db().execute("SELECT COALESCE(SUM(amount),0), COALESCE(SUM(duration_minutes),0) FROM lesson_earning_records WHERE tutor_id=?", (tutor_id,)).fetchone()
    total_minutes += float(manual[1] or 0)
    return round(tracked_earnings + float(manual[0] or 0), 2), total_minutes

@app.route("/admin/tutor-balances", methods=["GET", "POST"])
@admin_required
def admin_tutor_balances():
    if request.method == "POST":
        try:
            tutor_id = int(request.form.get("tutor_id", "0"))
            amount = float(request.form.get("amount", "0"))
            note = request.form.get("note", "").strip()
            tutor = db().execute("SELECT id,full_name,username FROM users WHERE id=? AND role='tutor'", (tutor_id,)).fetchone()
            if not tutor or not (amount > 0) or amount > 10000000:
                raise ValueError()
            admin_name = (session.get("admin_username") or session.get("admin_user") or "admin")
            db().execute("INSERT INTO tutor_balance_adjustments(tutor_id,amount,note,admin_username,created_at) VALUES(?,?,?,?,?)",
                         (tutor_id, round(amount, 2), note, str(admin_name), datetime.now().isoformat(timespec="minutes")))
            db().commit()
            flash(f"Balance updated for {tutor['full_name']}. The amount is included in their earnings balance.", "success")
        except (ValueError, TypeError):
            flash("Choose a registered tutor and enter a valid positive amount.", "error")
        return redirect(url_for("admin_tutor_balances"))
    tutors = db().execute("SELECT id,full_name,username,email,phone,hourly_rate FROM users WHERE role='tutor' ORDER BY full_name").fetchall()
    rows=[]
    for tutor in tutors:
        earned, _earned_minutes = tutor_earned_summary(tutor['id'], tutor['hourly_rate'])
        credits=db().execute("SELECT COALESCE(SUM(amount),0) FROM tutor_balance_adjustments WHERE tutor_id=?",(tutor['id'],)).fetchone()[0] or 0
        paid=db().execute("SELECT COALESCE(SUM(amount),0) FROM withdrawals WHERE tutor_id=? AND status='paid'",(tutor['id'],)).fetchone()[0] or 0
        pending=db().execute("SELECT COALESCE(SUM(amount),0) FROM withdrawals WHERE tutor_id=? AND status='pending'",(tutor['id'],)).fetchone()[0] or 0
        rows.append({"tutor":tutor,"earned":float(earned)+float(credits),"credits":0.0,"paid":float(paid),"pending":float(pending),"available":max(0,float(earned)+float(credits)-float(paid)-float(pending))})
    adjustments=db().execute("SELECT a.*,u.full_name AS tutor_name,u.username AS tutor_username FROM tutor_balance_adjustments a JOIN users u ON u.id=a.tutor_id ORDER BY a.id DESC LIMIT 200").fetchall()
    return render_template("admin_tutor_balances.html", balance_rows=rows, adjustments=adjustments)

@app.route("/admin/tutor-balance-adjustment/<int:adjustment_id>/delete", methods=["POST"])
@admin_required
def admin_delete_tutor_balance_adjustment(adjustment_id):
    adjustment = db().execute("SELECT id, tutor_id, amount FROM tutor_balance_adjustments WHERE id=?", (adjustment_id,)).fetchone()
    if not adjustment:
        flash("Balance addition was not found; no balance was changed.", "error")
    else:
        db().execute("DELETE FROM tutor_balance_adjustments WHERE id=?", (adjustment_id,))
        db().commit()
        flash(f"Removed the ${float(adjustment['amount']):.2f} balance addition. The tutor's available balance has been recalculated.", "success")
    return redirect(url_for("admin_tutor_balances"))

@app.route("/admin/lesson-earnings/<int:record_id>/delete", methods=["POST"])
@admin_required
def admin_delete_lesson_earning(record_id):
    record = db().execute("SELECT id FROM lesson_earning_records WHERE id=?", (record_id,)).fetchone()
    if not record:
        flash("Lesson history record was not found.", "error")
    else:
        db().execute("DELETE FROM lesson_earning_records WHERE id=?", (record_id,))
        db().commit()
        flash("Lesson history deleted. It is no longer shown in the tutor's lesson history or earnings calculation.", "success")
    return redirect(url_for("admin_lesson_earnings"))

@app.route("/admin/lesson-earnings", methods=["GET", "POST"])
@admin_required
def admin_lesson_earnings():
    if request.method == "POST":
        try:
            record_id = int(request.form.get("record_id", "0") or 0)
            tutor_id = int(request.form.get("tutor_id", "0"))
            client_id = int(request.form.get("client_id", "0"))
            lesson_date = request.form.get("lesson_date", "").strip()
            minutes = int(request.form.get("duration_minutes", "0"))
            rate = float(request.form.get("hourly_rate", "0"))
            note = request.form.get("note", "").strip()[:250]
            tutor = db().execute("SELECT id FROM users WHERE id=? AND role='tutor'", (tutor_id,)).fetchone()
            client = db().execute("SELECT id FROM users WHERE id=? AND role IN ('client','learner')", (client_id,)).fetchone()
            if not tutor or not client or not lesson_date or minutes <= 0 or rate < 0 or minutes > 1440:
                raise ValueError()
            # Round to the nearest whole hour: 30+ remaining minutes round up.
            hours = int((minutes + 30) // 60)
            amount = round(hours * rate, 2)
            now = datetime.now().isoformat(timespec="minutes")
            admin_name = str(session.get("admin_username") or session.get("admin_user") or "admin")
            if record_id:
                existing = db().execute("SELECT id FROM lesson_earning_records WHERE id=?", (record_id,)).fetchone()
                if not existing:
                    raise ValueError()
                db().execute("UPDATE lesson_earning_records SET tutor_id=?,client_id=?,lesson_date=?,duration_minutes=?,hours_taught=?,hourly_rate=?,amount=?,note=?,created_by=?,updated_at=? WHERE id=?",
                             (tutor_id, client_id, lesson_date, minutes, hours, rate, amount, note, admin_name, now, record_id))
                flash("Lesson record updated. The revised amount is reflected in the tutor's lesson earnings.", "success")
            else:
                db().execute("INSERT INTO lesson_earning_records(tutor_id,client_id,lesson_date,duration_minutes,hours_taught,hourly_rate,amount,note,created_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                             (tutor_id, client_id, lesson_date, minutes, hours, rate, amount, note, admin_name, now, now))
                flash("Lesson hours recorded and the calculated amount added to lesson earnings.", "success")
            db().commit()
        except (ValueError, TypeError):
            db().rollback()
            flash("Check the tutor, learner, lesson date, duration in minutes, and hourly rate.", "error")
        return redirect(url_for("admin_lesson_earnings"))
    tutors = db().execute("SELECT id,full_name,username,hourly_rate FROM users WHERE role='tutor' ORDER BY full_name").fetchall()
    clients = db().execute("SELECT id,full_name,username FROM users WHERE role IN ('client','learner') ORDER BY full_name").fetchall()
    records = db().execute("SELECT r.*,t.full_name AS tutor_name,t.username AS tutor_username,c.full_name AS client_name,c.username AS client_username FROM lesson_earning_records r JOIN users t ON t.id=r.tutor_id JOIN users c ON c.id=r.client_id ORDER BY r.lesson_date DESC,r.id DESC").fetchall()
    edit_id = request.args.get("edit", type=int)
    edit_record = db().execute("SELECT * FROM lesson_earning_records WHERE id=?", (edit_id,)).fetchone() if edit_id else None
    return render_template("admin_lesson_earnings.html", tutors=tutors, clients=clients, records=records, edit_record=edit_record)

@app.route("/withdrawals", methods=["GET","POST"])
@login_required
@roles("tutor")
def withdrawals():
    user=current_user()
    # Kenya time, with fallback for Windows machines without zoneinfo data.
    try:
        nairobi_now = datetime.now(ZoneInfo("Africa/Nairobi"))
    except Exception:
        nairobi_now = datetime.utcnow() + timedelta(hours=3)
    window_settings = get_withdrawal_window_settings()
    try:
        current_minutes = nairobi_now.hour * 60 + nairobi_now.minute
        start_hour, start_minute = map(int, window_settings["start"].split(":"))
        end_hour, end_minute = map(int, window_settings["end"].split(":"))
        start_minutes = start_hour * 60 + start_minute
        end_minutes = end_hour * 60 + end_minute
        withdrawal_window_open = (window_settings["enabled"] and nairobi_now.weekday() in window_settings["days"] and start_minutes <= current_minutes < end_minutes)
    except Exception:
        withdrawal_window_open = nairobi_now.weekday() in (1, 4) and 14 <= nairobi_now.hour < 22
    day_names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    schedule_days = ", ".join(day_names[d] for d in window_settings["days"]) or "no days selected"
    def display_time(value):
        return datetime.strptime(value, "%H:%M").strftime("%I:%M %p").lstrip("0")
    withdrawal_schedule_text = f"{schedule_days}, {display_time(window_settings['start'])}–{display_time(window_settings['end'])} East Africa Time" if window_settings["enabled"] else "Withdrawals are temporarily paused by the administrator"
    usd_kes_rate = float(os.environ.get("USD_KES_RATE", "130") or 130)
    if usd_kes_rate <= 0:
        usd_kes_rate = 130.0

    if request.method == "POST":
        action = request.form.get("action", "request_withdrawal")
        if action == "cancel_verification":
            withdrawal_id = request.form.get("withdrawal_id", type=int)
            db().execute("DELETE FROM withdrawals WHERE id=? AND tutor_id=? AND status='awaiting_verification' AND verified_at IS NULL", (withdrawal_id, user["id"]))
            db().commit()
            flash("Verification cancelled. The unverified withdrawal request was removed.", "success")
            return redirect(url_for("withdrawals"))
        if action == "verify_code":
            withdrawal_id = request.form.get("withdrawal_id", type=int)
            code = (request.form.get("verification_code") or "").strip()
            item = db().execute("SELECT * FROM withdrawals WHERE id=? AND tutor_id=? AND status='awaiting_verification'", (withdrawal_id, user["id"])).fetchone()
            if not item:
                flash("Pending withdrawal request not found.", "error")
            elif item["verified_at"]:
                flash("This withdrawal request has already been verified.", "success")
            elif not item["cashout_code_expires"] or item["cashout_code_expires"] < datetime.now().isoformat(timespec="minutes"):
                flash("That verification code has expired. Please contact support to request a new code.", "error")
            elif not item["cashout_code_hash"] or not check_password_hash(item["cashout_code_hash"], code):
                flash("Incorrect verification code. Check the 4-digit code in your email.", "error")
            else:
                verified_at = datetime.now().isoformat(timespec="minutes")
                cooldown_until = (datetime.now() + timedelta(minutes=10)).isoformat(timespec="minutes")
                db().execute("UPDATE withdrawals SET status='pending',verified_at=?,cooldown_until=?,cashout_code_hash='' WHERE id=?", (verified_at, cooldown_until, withdrawal_id))
                db().commit()
                flash("Withdrawal request verified and submitted to the administrator. You can request another withdrawal in 10 minutes.", "success")
            return redirect(url_for("withdrawals"))

        details=(request.form.get("payment_phone", user["phone"] or "").strip())
        if not details or len(details) < 7 or len(details) > 25:
            flash("Enter a valid phone number for receiving your payout.", "error")
            return redirect(url_for("withdrawals"))
        if action == "save_phone":
            db().execute("UPDATE users SET phone=? WHERE id=?", (details, user["id"]))
            db().commit()
            flash("Your payout phone number has been updated.", "success")
            return redirect(url_for("withdrawals"))
        db().execute("UPDATE users SET phone=? WHERE id=?", (details, user["id"]))
        db().commit()
        latest_verified = db().execute("SELECT cooldown_until FROM withdrawals WHERE tutor_id=? AND verified_at IS NOT NULL ORDER BY id DESC LIMIT 1", (user["id"],)).fetchone()
        if latest_verified and latest_verified["cooldown_until"]:
            try:
                cooldown_dt = datetime.fromisoformat(latest_verified["cooldown_until"])
                if datetime.now() < cooldown_dt:
                    remaining = max(1, int((cooldown_dt-datetime.now()).total_seconds()+59)//60)
                    flash(f"Please wait about {remaining} more minute(s) before requesting another withdrawal.", "error")
                    return redirect(url_for("withdrawals"))
            except (ValueError, TypeError):
                pass
        # Allow requests to be submitted at any time; the admin can process them
        # according to the configured payout schedule. Email verification is still required.
        try:
            amount=float(request.form.get("amount", "0"))
            earned, _earned_minutes = tutor_earned_summary(user['id'], user['hourly_rate'])
            credits=db().execute("SELECT COALESCE(SUM(amount),0) FROM tutor_balance_adjustments WHERE tutor_id=?",(user["id"],)).fetchone()[0] or 0
            earned = float(earned) + float(credits)
            paid=db().execute("SELECT COALESCE(SUM(amount),0) FROM withdrawals WHERE tutor_id=? AND status='paid'",(user["id"],)).fetchone()[0] or 0
            pending=db().execute("SELECT COALESCE(SUM(amount),0) FROM withdrawals WHERE tutor_id=? AND status IN ('pending','awaiting_verification')",(user["id"],)).fetchone()[0] or 0
            available=max(0,float(earned)-float(paid)-float(pending))
            if amount < 5:
                flash("The minimum withdrawal amount is $5.00 USD.", "error")
                return redirect(url_for("withdrawals"))
            if amount>available:
                raise ValueError()
            code = f"{secrets.randbelow(10000):04d}"
            expires = (datetime.now() + timedelta(minutes=30)).isoformat(timespec="minutes")
            now = datetime.now().isoformat(timespec="minutes")
            cur = db().execute("INSERT INTO withdrawals(tutor_id,amount,hours_claimed,payment_details,created_at,status,cashout_code_hash,cashout_code_expires,kes_amount,exchange_rate) VALUES(?,?,?,?,?,'awaiting_verification',?,?,?,?) RETURNING id",
                (user["id"],amount,0,details,now,generate_password_hash(code),expires,round(amount*usd_kes_rate,2),usd_kes_rate))
            withdrawal_id = cur.fetchone()[0]
            db().commit()
            subject = "JamboClass: withdrawal request received — verification code"
            body = (f"Hello {user['full_name']},\n\nWe have received your withdrawal request. It will be recorded as pending for administrator review after you enter this code on the withdrawals page.\n\nAmount requested: ${amount:.2f} USD\nEstimated equivalent: KSh {amount*usd_kes_rate:,.2f} (using USD/KES rate {usd_kes_rate:,.2f})\nPayment number: {details}\nRequest reference: WD-{withdrawal_id}\n\nYour 4-digit code to verify this cash-out request is: {code}\nThis code expires in 30 minutes. Enter it on your JamboClass My Earnings & Withdrawals page. Never share this code with anyone. After you enter the code, the request becomes pending and the requested amount is reserved from your available balance. Verification does not mean payment has already been sent; the administrator will review and process the request.\n\nThank you for using JamboClass.")
            ok, info = send_email(user["email"], subject, body)
            if ok:
                flash("Withdrawal request received. Enter the 4-digit code in the pop-up to complete your request.", "success")
            else:
                flash("Your request was saved but the verification email could not be sent. It is awaiting verification and has not yet been deducted from your available balance. Please contact support before submitting another request.", "error")
        except ValueError:
            flash("Enter a valid amount within your available earnings balance.", "error")
        return redirect(url_for("withdrawals", verify=withdrawal_id if 'withdrawal_id' in locals() and ok else None))

    earned, _earned_minutes = tutor_earned_summary(user['id'], user['hourly_rate'])
    credits=db().execute("SELECT COALESCE(SUM(amount),0) FROM tutor_balance_adjustments WHERE tutor_id=?",(user["id"],)).fetchone()[0] or 0
    earned = float(earned) + float(credits)
    paid=db().execute("SELECT COALESCE(SUM(amount),0) FROM withdrawals WHERE tutor_id=? AND status='paid'",(user["id"],)).fetchone()[0] or 0
    pending=db().execute("SELECT COALESCE(SUM(amount),0) FROM withdrawals WHERE tutor_id=? AND status='pending'",(user["id"],)).fetchone()[0] or 0
    requests=db().execute("SELECT * FROM withdrawals WHERE tutor_id=? ORDER BY id DESC",(user["id"],)).fetchall()
    verify_id = request.args.get("verify", type=int)
    verify_request = db().execute("SELECT * FROM withdrawals WHERE id=? AND tutor_id=? AND status='awaiting_verification'", (verify_id, user["id"])).fetchone() if verify_id else None
    _earned_amount, completed = tutor_earned_summary(user['id'], user['hourly_rate'])
    lesson_records = db().execute("SELECT r.*,u.full_name AS client_name FROM lesson_earning_records r JOIN users u ON u.id=r.client_id WHERE r.tutor_id=? ORDER BY r.lesson_date DESC,r.id DESC", (user['id'],)).fetchall()
    return render_template("withdrawals.html",user=user,earned=earned,paid=paid,pending=pending,available=max(0,earned-paid-pending),credits=0,hours=int((completed+30)//60),lesson_records=lesson_records,requests=requests,verify_request=verify_request,withdrawal_window_open=withdrawal_window_open,nairobi_now=nairobi_now,usd_kes_rate=usd_kes_rate,withdrawal_schedule_text=withdrawal_schedule_text)

@app.route("/admin/withdrawal/<int:withdrawal_id>", methods=["POST"])
@admin_required
def admin_withdrawal(withdrawal_id):
    item=db().execute("SELECT w.*,u.email,u.full_name,u.phone FROM withdrawals w JOIN users u ON u.id=w.tutor_id WHERE w.id=?",(withdrawal_id,)).fetchone()
    if not item: flash("Withdrawal request not found.","error"); return redirect(url_for("admin_dashboard"))
    action=request.form.get("action")
    if action=="paid":
        if (item["status"] or "").strip().lower() != "pending" or not item["verified_at"]:
            flash("Only a code-verified pending withdrawal can be marked paid. This request may already have been processed.", "error")
            return redirect(url_for("admin_dashboard")+"#pending-withdrawals")
        processed_at = datetime.now().isoformat(timespec="minutes")
        cur = db().execute("UPDATE withdrawals SET status='paid',processed_at=?,admin_note=? WHERE id=? AND LOWER(TRIM(status))='pending' AND COALESCE(verified_at,'')!=''",(processed_at,request.form.get("admin_note", "").strip(),withdrawal_id))
        db().commit()
        if cur.rowcount != 1:
            flash("This withdrawal was already processed or is no longer pending.", "error")
            return redirect(url_for("admin_dashboard")+"#pending-withdrawals")
        rate = float(item["exchange_rate"] or os.environ.get("USD_KES_RATE", "130"))
        kes_amount = float(item["kes_amount"] or (float(item["amount"])*rate))
        body=(f"Hello {item['full_name']},\n\nGood news — your withdrawal request WD-{withdrawal_id} has been marked as PAID by JamboClass.\n\nAmount: ${item['amount']:.2f} USD\nEstimated equivalent: KSh {kes_amount:,.2f}\nPayment number: {item['payment_details'] or item['phone'] or 'not provided'}\nProcessed on: {item['processed_at'] or datetime.now().isoformat(timespec='minutes')}\n\nThank you for trusting JamboClass. We appreciate your teaching and the work you do with our learners. If you have not received the funds, please reply to this email with the request reference.")
        ok,info=send_email(item["email"],"JamboClass: withdrawal paid — thank you for trusting us",body)
        flash("Withdrawal marked paid. "+info,"success" if ok else "error")
    elif action=="reject":
        if (item["status"] or "").strip().lower() != "pending" or not item["verified_at"]:
            flash("Only a code-verified pending withdrawal can be declined. This request may already have been processed.", "error")
            return redirect(url_for("admin_dashboard")+"#pending-withdrawals")
        note = request.form.get("admin_note", "").strip()
        processed_at = datetime.now().isoformat(timespec="minutes")
        cur = db().execute("UPDATE withdrawals SET status='rejected',admin_note=?,processed_at=? WHERE id=? AND LOWER(TRIM(status))='pending' AND COALESCE(verified_at,'')!=''",(note,processed_at,withdrawal_id))
        db().commit()
        if cur.rowcount != 1:
            flash("This withdrawal was already processed or is no longer pending.", "error")
            return redirect(url_for("admin_dashboard")+"#pending-withdrawals")
        body = (f"Hello {item['full_name']},\n\nYour withdrawal request WD-{withdrawal_id} for ${float(item['amount']):.2f} USD has been declined by the JamboClass administrator.\n\nAdministrator note: {note or 'No additional reason was provided.'}\n\nThe amount has not been paid. If you need clarification, please contact JamboClass support.\n\nThank you.")
        ok, info = send_email(item["email"], "JamboClass: withdrawal request declined", body)
        flash("Withdrawal declined. Tutor notification: " + info, "success" if ok else "error")
    return redirect(url_for("admin_dashboard")+"#pending-withdrawals")

@app.route("/session/<int:session_id>/room", methods=["GET", "POST"])
@login_required
def session_room(session_id):
    user=current_user()
    item=db().execute("SELECT s.*,t.full_name AS tutor_name,t.country AS tutor_country,t.username AS tutor_username,c.full_name AS client_name,c.country AS client_country,c.username AS client_username FROM sessions s JOIN users t ON t.id=s.tutor_id JOIN users c ON c.id=s.client_id WHERE s.id=? AND (s.tutor_id=? OR s.client_id=?)",(session_id,user["id"],user["id"])).fetchone()
    if not item:
        flash("Lesson room not found or you are not assigned to it.","error")
        return redirect(url_for("messages"))
    if item["status"] in ("cancelled", "completed"):
        flash("This tuition session is not currently open for video lessons.","error")
        return redirect(url_for("tutor_dashboard" if user["role"]=="tutor" else "client_dashboard"))
    if not item["invitations_sent"]:
        flash("The lesson room is locked until the tutor and client invitation emails have both been sent successfully.","error")
        return redirect(url_for("tutor_dashboard" if user["role"]=="tutor" else "client_dashboard"))
    room_key=f"room_verified_{session_id}"
    verified=session.get(room_key,False)
    joined=session.get(f"room_joined_{session_id}",False)
    if request.method=="POST":
        action=request.form.get("action")
        if action=="cancel":
            session.pop(room_key,None); session.pop(f"room_joined_{session_id}",None)
            flash("Room entry cancelled. No video was started.","info")
            return redirect(url_for("tutor_dashboard" if user["role"]=="tutor" else "client_dashboard"))
        if action=="verify":
            code=''.join(ch for ch in request.form.get("code","") if ch.isdigit())
            if not secrets.compare_digest(code, str(item["session_code"] or "")) or len(code)!=10:
                flash("That 10-digit code is incorrect. Check the code from your allocation email.","error")
            else:
                session[room_key]=True
                verified=True
        elif action=="accept_room" and verified:
            session[f"room_joined_{session_id}"]=True
            joined=True
            now=datetime.now().isoformat(timespec="seconds")
            if user["id"]==item["tutor_id"]:
                db().execute("UPDATE sessions SET tutor_last_seen=?,actual_start=CASE WHEN actual_start='' THEN ? ELSE actual_start END WHERE id=?",(now,now,session_id))
            else:
                db().execute("UPDATE sessions SET client_last_seen=?,actual_start=CASE WHEN actual_start='' THEN ? ELSE actual_start END WHERE id=?",(now,now,session_id))
            db().commit()
        elif action=="leave":
            session.pop(f"room_joined_{session_id}",None)
            joined=False
    item=db().execute("SELECT s.*,t.full_name AS tutor_name,t.country AS tutor_country,t.username AS tutor_username,c.full_name AS client_name,c.country AS client_country,c.username AS client_username FROM sessions s JOIN users t ON t.id=s.tutor_id JOIN users c ON c.id=s.client_id WHERE s.id=?",(session_id,)).fetchone()
    now=datetime.now()
    def is_recent(value):
        try: return bool(value) and (now-datetime.fromisoformat(value)).total_seconds() < 45
        except (ValueError,TypeError): return False
    tutor_present=is_recent(item["tutor_last_seen"])
    client_present=is_recent(item["client_last_seen"])
    room="https://meet.jit.si/"+(item["room_name"] or f"jamboclass-session-{session_id}")
    return render_template("session_room.html",lesson=item,room_url=room,verified=verified,joined=joined,tutor_present=tutor_present,client_present=client_present,current_role=user["role"])

@app.route("/session/<int:session_id>/heartbeat", methods=["POST"])
@login_required
def session_heartbeat(session_id):
    user=current_user()
    if not session.get(f"room_joined_{session_id}"):
        return jsonify({"ok":False,"error":"Not in room"}),403
    item=db().execute("SELECT id,tutor_id,client_id FROM sessions WHERE id=? AND (tutor_id=? OR client_id=?) AND invitations_sent=1",(session_id,user["id"],user["id"])).fetchone()
    if not item: return jsonify({"ok":False}),404
    now_dt=datetime.now(); now=now_dt.isoformat(timespec="seconds")
    col="tutor_last_seen" if user["id"]==item["tutor_id"] else "client_last_seen"
    db().execute(f"UPDATE sessions SET {col}=? WHERE id=?",(now,session_id))
    fresh=db().execute("SELECT tutor_last_seen,client_last_seen,room_started_at,tracked_minutes FROM sessions WHERE id=?",(session_id,)).fetchone()
    def recent_presence(v):
        try: return bool(v) and (now_dt-datetime.fromisoformat(v)).total_seconds()<45
        except (ValueError,TypeError): return False
    both=recent_presence(fresh["tutor_last_seen"]) and recent_presence(fresh["client_last_seen"])
    segment=fresh["room_started_at"] or ""
    if both and not segment:
        db().execute("UPDATE sessions SET room_started_at=? WHERE id=?",(now,session_id))
    elif not both and segment:
        try: minutes=max(0,int((now_dt-datetime.fromisoformat(segment)).total_seconds()/60))
        except ValueError: minutes=0
        db().execute("UPDATE sessions SET tracked_minutes=tracked_minutes+?,room_started_at='' WHERE id=?",(minutes,session_id))
    db().commit()
    latest=db().execute("SELECT tutor_last_seen,client_last_seen,tracked_minutes,room_started_at FROM sessions WHERE id=?",(session_id,)).fetchone()
    return jsonify({"ok":True,"at":now,"tutor_present":recent_presence(latest["tutor_last_seen"]),"client_present":recent_presence(latest["client_last_seen"]),"tracked_minutes":latest["tracked_minutes"],"both_present":both})

@app.route("/session/<int:session_id>/leave", methods=["POST"])
@login_required
def session_leave(session_id):
    user=current_user()
    item=db().execute("SELECT * FROM sessions WHERE id=? AND (tutor_id=? OR client_id=?)",(session_id,user["id"],user["id"])).fetchone()
    if not item: return jsonify({"ok":False}),404
    session.pop(f"room_joined_{session_id}",None)
    # Do not end the lesson timer when a participant temporarily disconnects.
    return jsonify({"ok":True,"message":"You can re-enter Tuition Sessions and use the same code to rejoin."})

@app.route("/admin/active-lessons")
@admin_required
def admin_active_lessons():
    rows=db().execute("""SELECT s.*,t.full_name AS tutor_name,t.email AS tutor_email,t.phone AS tutor_phone,
      c.full_name AS client_name,c.email AS client_email,c.phone AS client_phone,c.country AS client_country
      FROM sessions s JOIN users t ON t.id=s.tutor_id JOIN users c ON c.id=s.client_id
      WHERE s.invitations_sent=1 AND s.status IN ('proposed','active') ORDER BY s.id DESC""").fetchall()
    now=datetime.now()
    lessons=[]
    for row in rows:
        d=dict(row)
        def recent(v):
            try: return bool(v) and (now-datetime.fromisoformat(v)).total_seconds()<45
            except (ValueError,TypeError): return False
        d['tutor_present']=recent(row['tutor_last_seen'])
        d['client_present']=recent(row['client_last_seen'])
        d['any_present']=d['tutor_present'] or d['client_present']
        d['waiting_for']='Client' if d['tutor_present'] and not d['client_present'] else ('Tutor' if d['client_present'] and not d['tutor_present'] else ('Both participants' if not d['any_present'] else 'Nobody — both present'))
        lessons.append(d)
    return render_template('admin_active_lessons.html',lessons=lessons)

@app.route("/admin/session/<int:session_id>/retry-invitations", methods=["POST"])
@admin_required
def admin_retry_session_invitations(session_id):
    row=db().execute("SELECT s.*,t.email AS tutor_email,t.full_name AS tutor_name,c.email AS client_email,c.full_name AS client_name,c.country AS client_country FROM sessions s JOIN users t ON t.id=s.tutor_id JOIN users c ON c.id=s.client_id WHERE s.id=?",(session_id,)).fetchone()
    if not row: flash("Session not found.","error"); return redirect(url_for("admin_dashboard")+"#sessions")
    code=row["session_code"] or ''.join(secrets.choice('0123456789') for _ in range(10))
    if not row["session_code"]:
        db().execute("UPDATE sessions SET session_code=? WHERE id=?",(code,session_id)); db().commit()
    body=(f"Tutor allocation details\nClient name: {row['client_name']}\nClient country: {row['client_country'] or 'Not specified'}\nTutor name: {row['tutor_name']}\nLesson access code: {code}\n\nUse this same 10-digit code in your Tuition Sessions area. Verify the displayed participant details before accepting room entry. The video link appears only inside Tuition Sessions after both emails have been sent.\n\nJamboClass")
    a,ai=send_email(row['tutor_email'],"JamboClass: tutor allocation and lesson access code","Hello "+row['tutor_name']+",\n\n"+body)
    b,bi=send_email(row['client_email'],"JamboClass: tutor allocation and lesson access code","Hello "+row['client_name']+",\n\n"+body)
    if a and b:
        db().execute("UPDATE sessions SET invitations_sent=1,email_sent_at=? WHERE id=?",(datetime.now().isoformat(timespec="seconds"),session_id))
        if row["application_id"]: db().execute("UPDATE applications SET status='accepted' WHERE id=?",(row["application_id"],))
        db().commit()
        flash("Both invitation emails sent. Tuition session room entry is unlocked.","success")
    else: flash("Invitation email retry failed: tutor: "+ai+"; client: "+bi,"error")
    return redirect(url_for("admin_dashboard")+"#sessions")

@app.route("/admin/session/<int:session_id>", methods=["POST"])
@admin_required
def admin_session(session_id):
    s=db().execute("SELECT * FROM sessions WHERE id=?",(session_id,)).fetchone()
    if not s: flash("Session not found.", "error"); return redirect(url_for("admin_dashboard"))
    action=request.form.get("action")
    if action=="start":
        start=datetime.now().date(); end=start+timedelta(days=30)
        hours=float(request.form.get("hours","0") or 0)
        amount=float(request.form.get("amount","0") or 0)
        if hours < 0 or amount < 0:
            flash("Hours and amount cannot be negative.", "error")
        else:
            db().execute("UPDATE sessions SET status='active',start_date=?,end_date=?,agreed_hours=?,amount_due=? WHERE id=?",
                         (start.isoformat(),end.isoformat(),hours,amount,session_id))
            flash("Tuition period started. Tutor is locked to this client until the period ends or it is cancelled.", "success")
    elif action=="complete":
        db().execute("UPDATE sessions SET status='completed' WHERE id=?",(session_id,))
        flash("Tuition period marked completed.", "success")
    elif action=="cancel":
        reason=request.form.get("reason","").strip()
        refund=float(request.form.get("refund","0") or 0)
        if not reason:
            flash("A cancellation reason is required.", "error")
        elif refund < 0:
            flash("Refund cannot be negative.", "error")
        else:
            db().execute("UPDATE sessions SET status='cancelled',cancellation_reason=?,refund_amount=? WHERE id=?",(reason,refund,session_id))
            flash("Session cancelled and refund balance recorded. Ensure the tutor is paid before issuing any refund.", "success")
    elif action=="pay_tutor":
        db().execute("UPDATE sessions SET tutor_paid=1 WHERE id=?",(session_id,))
        flash("Tutor payment marked as paid.", "success")
    db().commit()
    return redirect(url_for("admin_dashboard"))

@app.route("/messages", methods=["GET","POST"])
@member_or_admin_required
def messages():
    user = current_admin() or current_user()
    if not user:
        flash("Please sign in to continue.", "error")
        return redirect(url_for("login"))
    if user["role"] != "admin" and payment_gate(user):
        return redirect(url_for("activation_payment"))

    is_admin = user["role"] == "admin"
    # Admin may contact any member. Tutors and clients may chat only with
    # each other after a lesson assignment; members cannot contact the admin through Inbox.
    if is_admin:
        contacts = db().execute(
            "SELECT id,username,full_name,role FROM users WHERE role!='admin' ORDER BY full_name"
        ).fetchall()
    else:
        if user["role"] == "tutor":
            assigned = db().execute("""SELECT DISTINCT u.id,u.username,u.full_name,u.role
                FROM users u JOIN sessions s ON s.client_id=u.id
                WHERE s.tutor_id=? AND s.status IN ('proposed','active','completed')
                ORDER BY u.full_name""", (user["id"],)).fetchall()
        elif user["role"] == "client":
            assigned = db().execute("""SELECT DISTINCT u.id,u.username,u.full_name,u.role
                FROM users u JOIN sessions s ON s.tutor_id=u.id
                WHERE s.client_id=? AND s.status IN ('proposed','active','completed')
                ORDER BY u.full_name""", (user["id"],)).fetchall()
        else:
            assigned = []
        contacts = list({c["id"]: c for c in assigned}.values())

    selected_id = request.args.get("with", type=int)
    if request.method == "POST":
        recipient_id = request.form.get("recipient_id", type=int)
        body = request.form.get("body", "").strip()
        can_contact = False
        if recipient_id and body:
            if is_admin:
                can_contact = bool(db().execute(
                    "SELECT id FROM users WHERE id=? AND role!='admin'", (recipient_id,)
                ).fetchone())
            else:
                recipient = db().execute("SELECT id,role FROM users WHERE id=?", (recipient_id,)).fetchone()
                if recipient and user["role"] == "tutor" and recipient["role"] == "client":
                    can_contact = bool(db().execute("""SELECT 1 FROM sessions
                        WHERE tutor_id=? AND client_id=? AND status IN ('proposed','active','completed') LIMIT 1""",
                        (user["id"], recipient_id)).fetchone())
                elif recipient and user["role"] == "client" and recipient["role"] == "tutor":
                    can_contact = bool(db().execute("""SELECT 1 FROM sessions
                        WHERE tutor_id=? AND client_id=? AND status IN ('proposed','active','completed') LIMIT 1""",
                        (recipient_id, user["id"])).fetchone())
        if can_contact:
            db().execute("INSERT INTO messages(sender_id,recipient_id,body,created_at,read_at) VALUES(?,?,?,?,?)",
                (user["id"], recipient_id, body, datetime.now().isoformat(timespec="minutes"), ""))
            db().commit()
        else:
            flash("Inbox conversations are available only with your assigned tutor or learner. The administrator is not available as a direct Inbox contact.", "error")
        return redirect(url_for("messages", **({"with": recipient_id} if recipient_id else {})))

    if not selected_id and contacts:
        selected_id = contacts[0]["id"]
    # Only show a selected conversation if the current user is permitted to access it.
    selected_contact = next((c for c in contacts if c["id"] == selected_id), None)
    if not selected_contact:
        selected_id = None

    conversation = []
    if selected_id:
        # Mark incoming messages in this conversation as read.
        db().execute("UPDATE messages SET read_at=? WHERE sender_id=? AND recipient_id=? AND COALESCE(read_at,'')=''",
                     (datetime.now().isoformat(timespec="minutes"), selected_id, user["id"]))
        db().commit()
        conversation = db().execute("""SELECT m.*,s.full_name AS sender_name FROM messages m
            JOIN users s ON s.id=m.sender_id
            WHERE (m.sender_id=? AND m.recipient_id=?) OR (m.sender_id=? AND m.recipient_id=?)
            ORDER BY m.id""", (user["id"], selected_id, selected_id, user["id"])).fetchall()

    unread_by_contact = {}
    for c in contacts:
        unread_by_contact[c["id"]] = db().execute("""SELECT COUNT(*) FROM messages
            WHERE sender_id=? AND recipient_id=? AND COALESCE(read_at,'')=''""",
            (c["id"], user["id"])).fetchone()[0]
    unread_total = sum(unread_by_contact.values())
    lessons = []
    if user["role"] in ("tutor", "client"):
        lessons = db().execute("SELECT * FROM sessions WHERE (tutor_id=? OR client_id=?) AND status IN ('proposed','active','completed') ORDER BY id DESC",
                               (user["id"], user["id"])).fetchall()
    return render_template("messages.html", contacts=contacts, selected_id=selected_id,
        conversation=conversation, lessons=lessons, me=user,
        unread_by_contact=unread_by_contact, unread_total=unread_total)

@app.route("/profile", methods=["GET","POST"])
@login_required
def profile():
    user=current_user()
    if request.method=="POST":
        db().execute("UPDATE users SET full_name=?,phone=?,country='Kenya',bio=? WHERE id=?",
          (request.form.get("full_name","").strip(),request.form.get("phone","").strip(),
           request.form.get("bio","").strip(),user["id"]))
        db().commit(); flash("Profile saved.", "success"); return redirect(url_for("profile"))
    return render_template("profile.html",user=user)

@app.route("/profile/delete", methods=["POST"])
@login_required
def delete_account():
    user = current_user()
    if request.form.get("confirm_delete") != "DELETE":
        flash("Type DELETE in the confirmation field to permanently delete your account.", "error")
        return redirect(url_for("profile"))
    conn = db()
    uid = user["id"]
    # Remove all personal records that depend on this account, without deleting other members' records.
    conn.execute("DELETE FROM messages WHERE sender_id=? OR recipient_id=?", (uid, uid))
    conn.execute("DELETE FROM sessions WHERE tutor_id=? OR client_id=?", (uid, uid))
    conn.execute("DELETE FROM applications WHERE tutor_id=? OR client_id=?", (uid, uid))
    conn.execute("DELETE FROM payments WHERE user_id=?", (uid,))
    conn.execute("DELETE FROM withdrawals WHERE tutor_id=?", (uid,))
    conn.execute("DELETE FROM tutor_balance_adjustments WHERE tutor_id=?", (uid,))
    conn.execute("DELETE FROM lesson_earning_records WHERE tutor_id=? OR client_id=?", (uid, uid))
    conn.execute("DELETE FROM password_resets WHERE user_id=?", (uid,))
    conn.execute("DELETE FROM users WHERE id=?", (uid,))
    conn.commit()
    session.clear()
    flash("Your account and associated records have been permanently deleted. To use JamboClass again, register a new account; applicable new-account fees and activation rules will apply.", "success")
    return redirect(url_for("home"))

@app.route("/health")
def health():
    return {"status":"ok"}

init_db()
if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")

