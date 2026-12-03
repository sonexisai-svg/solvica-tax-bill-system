#!/usr/bin/env python3
"""
SOLVICA GROUP — Tax File Bill System — shared core logic.

Pure request handler: handle_request(method, path, query, headers, body)
returns (status, headers_list, body_bytes).

Used by:
  - server.py  : BaseHTTPRequestHandler adapter (local / tunnel deployments)
  - app.py     : WSGI application (PythonAnywhere deployments)
"""

import json
import os
import re
import sqlite3
import hashlib
import uuid
from datetime import datetime, date
from urllib.parse import parse_qs

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "tax_bills.db")
INDEX_PATH = os.path.join(BASE_DIR, "index.html")

COMPANY = "SOLVICA GROUP"

AMOUNT_BY_TYPE = {
    "online": 1000,
    "offline": 1000,
    "real": 2000,
    "zero": 500,
}
VALID_TYPES = set(AMOUNT_BY_TYPE)
PAYMENT_METHODS = ["Bank", "bKash", "Nagad", "Cash"]

# seed accounts: (username, password, role)
DEFAULT_USERS = [
    ("admin", "Mss01410308054$", "admin"),
    ("rafat", "Ab123456$", "agent"),
]
DEMO_LEFTOVER_USERS = ["agent"]  # old demo account to remove on startup

SESSIONS = {}  # token -> {"username":..., "role":...}


def hash_password(pw):
    return hashlib.sha256(pw.encode("utf-8")).hexdigest()


def get_db():
    db = sqlite3.connect(DB_PATH, timeout=15)
    db.row_factory = sqlite3.Row
    return db


def init_db():
    db = get_db()
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bill_no TEXT NOT NULL,
            entry_date TEXT NOT NULL,
            student_name TEXT NOT NULL,
            sponsor_name TEXT NOT NULL,
            tin TEXT NOT NULL,
            tax_year TEXT NOT NULL,
            tax_type TEXT NOT NULL,
            amount INTEGER NOT NULL,
            paid_amount INTEGER NOT NULL DEFAULT 0,
            payment_method TEXT NOT NULL DEFAULT '',
            agent TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )
        """
    )
    # migrate older DBs
    cols = {r["name"] for r in db.execute("PRAGMA table_info(entries)").fetchall()}
    if "paid_amount" not in cols:
        db.execute("ALTER TABLE entries ADD COLUMN paid_amount INTEGER NOT NULL DEFAULT 0")
    if "payment_method" not in cols:
        db.execute("ALTER TABLE entries ADD COLUMN payment_method TEXT NOT NULL DEFAULT ''")
    if "agent" not in cols:
        db.execute("ALTER TABLE entries ADD COLUMN agent TEXT NOT NULL DEFAULT ''")

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            password TEXT NOT NULL,
            role TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    uc = {r["name"] for r in db.execute("PRAGMA table_info(users)").fetchall()}
    if "created_at" not in uc:
        db.execute("ALTER TABLE users ADD COLUMN created_at TEXT NOT NULL DEFAULT ''")

    # agent rate configuration (per-agent bill rate by number of tax years)
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_rates (
            agent TEXT PRIMARY KEY,
            single_rate INTEGER NOT NULL,
            multi_rate INTEGER NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    # seed rafat's fixed rate: 1 year -> 1000, 2+ years -> 800/year
    if db.execute("SELECT 1 FROM agent_rates WHERE agent = ?", ("rafat",)).fetchone() is None:
        db.execute(
            "INSERT INTO agent_rates (agent, single_rate, multi_rate, updated_at) VALUES (?, ?, ?, ?)",
            ("rafat", 1000, 800, datetime.now().isoformat(timespec="seconds")),
        )

    # agent-wise payment records (payment is agent-wide, not per-file)
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            agent TEXT NOT NULL,
            amount INTEGER NOT NULL,
            method TEXT NOT NULL,
            payment_date TEXT NOT NULL,
            created_at TEXT NOT NULL,
            allocation TEXT NOT NULL DEFAULT ''
        )
        """
    )
    # migrate older payments table to include allocation column
    pay_cols = {r["name"] for r in db.execute("PRAGMA table_info(payments)").fetchall()}
    if "allocation" not in pay_cols:
        db.execute("ALTER TABLE payments ADD COLUMN allocation TEXT NOT NULL DEFAULT ''")
    db.execute("CREATE INDEX IF NOT EXISTS idx_payments_agent ON payments(agent)")

    db.execute("CREATE INDEX IF NOT EXISTS idx_entries_date ON entries(entry_date)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_entries_agent ON entries(agent)")

    now = datetime.now().isoformat(timespec="seconds")
    # ensure seed accounts exist / are updated
    for username, pw, role in DEFAULT_USERS:
        if db.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
            db.execute(
                "UPDATE users SET password = ?, role = ? WHERE username = ?",
                (hash_password(pw), role, username),
            )
        else:
            db.execute(
                "INSERT INTO users (username, password, role, created_at) VALUES (?, ?, ?, ?)",
                (username, hash_password(pw), role, now),
            )
    # remove old demo accounts
    for username in DEMO_LEFTOVER_USERS:
        db.execute("DELETE FROM users WHERE username = ?", (username,))
    db.commit()
    db.close()


def next_bill_no(db):
    seq = db.execute("SELECT COUNT(*) AS c FROM entries").fetchone()["c"] + 1
    return f"TFB-{date.today().year}-{seq:04d}"


def get_agent_rate(db, agent):
    """Return {single_rate, multi_rate} for an agent, or None if no rate configured."""
    if not agent:
        return None
    row = db.execute(
        "SELECT single_rate, multi_rate FROM agent_rates WHERE agent = ?", (agent,)
    ).fetchone()
    if row is None:
        return None
    return {"single_rate": row["single_rate"], "multi_rate": row["multi_rate"]}


def row_dict(r):
    return dict(r)


def _json(code, obj, set_cookie=None):
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    headers = [
        ("Content-Type", "application/json; charset=utf-8"),
        ("Cache-Control", "no-cache, no-store, must-revalidate"),
        ("Pragma", "no-cache"),
    ]
    if set_cookie:
        headers.append(("Set-Cookie", set_cookie))
    return code, headers, body


def _html(text):
    body = text.encode("utf-8")
    headers = [
        ("Content-Type", "text/html; charset=utf-8"),
        ("Cache-Control", "no-cache, no-store, must-revalidate"),
        ("Pragma", "no-cache"),
        ("Expires", "0"),
    ]
    return 200, headers, body


def _get_header(headers, name):
    """Case-insensitive header lookup."""
    lname = name.lower()
    for k, v in headers.items():
        if isinstance(k, str) and k.lower() == lname:
            return v
    return None


def _token(headers):
    cookie = _get_header(headers, "Cookie") or ""
    for part in cookie.split(";"):
        part = part.strip()
        if part.startswith("token="):
            return part[len("token="):]
    return None


def _current_user(headers):
    return SESSIONS.get(_token(headers))


def _agent_usernames(db):
    return {
        r["username"]
        for r in db.execute("SELECT username FROM users WHERE role = 'agent'").fetchall()
    }


def handle_request(method, path, query, headers, body=b""):
    """
    method: GET / POST / DELETE
    path:   request path (without query string)
    query:  raw query string ("" if none)
    headers: dict of request headers (case-insensitive lookup used)
    body:   raw request body bytes
    returns: (status_code, headers_list, body_bytes)
    """
    qs = parse_qs(query or "")

    # ---------- static index ----------
    if method == "GET" and (path == "/" or path == "/index.html"):
        with open(INDEX_PATH, "r", encoding="utf-8") as f:
            return _html(f.read())

    # ---------- static assets (logo) ----------
    if method == "GET" and path == "/logo.png":
        logo_path = os.path.join(BASE_DIR, "logo.png")
        if os.path.exists(logo_path):
            with open(logo_path, "rb") as f:
                data = f.read()
            return 200, [("Content-Type", "image/png")], data
        return _json(404, {"error": "Logo not found"})

    # ---------- login (no auth required) ----------
    if method == "POST" and path == "/api/login":
        try:
            data = json.loads(body.decode("utf-8")) if body else {}
        except Exception:
            return _json(400, {"error": "Invalid JSON body"})
        username = (data.get("username") or "").strip()
        password = (data.get("password") or "").strip()
        if not username or not password:
            return _json(400, {"error": "Username and password required"})
        db = get_db()
        row = db.execute(
            "SELECT * FROM users WHERE username = ?", (username,)
        ).fetchone()
        db.close()
        if row is None or row["password"] != hash_password(password):
            return _json(401, {"error": "Invalid username or password"})
        token = uuid.uuid4().hex
        SESSIONS[token] = {"username": row["username"], "role": row["role"]}
        return _json(
            200,
            {"ok": True, "token": token, "user": SESSIONS[token]},
            set_cookie=f"token={token}; Path=/; HttpOnly; SameSite=Lax",
        )

    if method == "POST" and path == "/api/logout":
        token = _token(headers)
        if token in SESSIONS:
            del SESSIONS[token]
        return _json(
            200,
            {"ok": True},
            set_cookie="token=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0",
        )

    # ---------- everything below requires auth ----------
    user = _current_user(headers)
    if not user:
        return _json(401, {"error": "Login required"})

    # ================= GET =================
    if method == "GET":

        if path == "/api/me":
            return _json(200, {"user": user})

        if path == "/api/entries":
            q = (qs.get("q", [""])[0] or "").strip()
            db = get_db()
            # agents only see their own entries
            agent_filter = ""
            params_base = []
            if user["role"] == "agent":
                agent_filter = " AND agent = ?"
                params_base = [user["username"]]
            if q:
                like = f"%{q}%"
                rows = db.execute(
                    f"""
                    SELECT * FROM entries
                    WHERE (student_name LIKE ? OR sponsor_name LIKE ? OR tin LIKE ?)
                      {agent_filter}
                    ORDER BY entry_date DESC, id DESC
                    """,
                    [like, like, like] + params_base,
                ).fetchall()
            else:
                rows = db.execute(
                    f"SELECT * FROM entries WHERE 1=1 {agent_filter} ORDER BY entry_date DESC, id DESC",
                    params_base,
                ).fetchall()
            db.close()
            entries = [row_dict(r) for r in rows]
            total = sum(e["amount"] for e in entries)
            return _json(200, {"entries": entries, "count": len(entries), "total_amount": total})

        if path == "/api/report":
            rtype = (qs.get("type", [""])[0] or "").strip().lower()
            value = (qs.get("value", [""])[0] or "").strip()
            agent = (qs.get("agent", [""])[0] or "").strip()
            if rtype == "daily" and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                return _json(400, {"error": "Daily report needs date format YYYY-MM-DD"})
            if rtype == "monthly" and not re.fullmatch(r"\d{4}-\d{2}", value):
                return _json(400, {"error": "Monthly report needs format YYYY-MM"})
            if rtype == "yearly" and not re.fullmatch(r"\d{4}", value):
                return _json(400, {"error": "Yearly report needs format YYYY"})
            if rtype == "range":
                start = (qs.get("start", [""])[0] or "").strip()
                end = (qs.get("end", [""])[0] or "").strip()
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", start):
                    return _json(400, {"error": "Start date must be YYYY-MM-DD"})
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", end):
                    return _json(400, {"error": "End date must be YYYY-MM-DD"})
                if start > end:
                    return _json(400, {"error": "Start date cannot be after end date"})
                value = f"{start} to {end}"
            if rtype not in ("daily", "monthly", "yearly", "range"):
                return _json(400, {"error": "type must be daily, monthly, yearly or range"})

            if rtype == "daily":
                where, params = "entry_date = ?", [value]
            elif rtype == "monthly":
                where, params = "substr(entry_date,1,7) = ?", [value]
            elif rtype == "yearly":
                where, params = "substr(entry_date,1,4) = ?", [value]
            else:
                where = "entry_date >= ? AND entry_date <= ?"
                params = [qs.get("start", [""])[0], qs.get("end", [""])[0]]
            # agents only see their own entries — force the filter to their username
            if user["role"] == "agent":
                agent = user["username"]
            if agent:
                where += " AND agent = ?"
                params.append(agent)

            db = get_db()
            rows = db.execute(
                f"SELECT * FROM entries WHERE {where} ORDER BY entry_date DESC, id DESC",
                params,
            ).fetchall()
            db.close()
            entries = [row_dict(r) for r in rows]
            total = sum(e["amount"] for e in entries)

            # agent-wise breakdown within the same filter
            by_agent = {}
            for e in entries:
                a = e["agent"] or "Unassigned"
                g = by_agent.setdefault(a, {"entries": 0, "billed": 0, "paid": 0, "pending": 0})
                g["entries"] += 1
                g["billed"] += e["amount"]
                g["paid"] += e["paid_amount"]
                g["pending"] += e["amount"] - e["paid_amount"]

            return _json(
                200,
                {
                    "type": rtype,
                    "value": value,
                    "agent": agent,
                    "entries": entries,
                    "count": len(entries),
                    "total_amount": total,
                    "by_agent": by_agent,
                },
            )

        m = re.fullmatch(r"/api/bill/(\d+)", path)
        if m:
            bill_id = int(m.group(1))
            db = get_db()
            row = db.execute("SELECT * FROM entries WHERE id = ?", (bill_id,)).fetchone()
            db.close()
            if row is None:
                return _json(404, {"error": "Bill not found"})
            # agents can only view their own bills
            if user["role"] == "agent" and row["agent"] != user["username"]:
                return _json(403, {"error": "Not allowed — this bill belongs to another agent"})
            entry = row_dict(row)
            return _json(
                200,
                {"company": COMPANY, "bill": entry, "title": "TAX FILE BILL"},
            )

        if path == "/api/summary":
            db = get_db()
            # agents only see their own summary
            if user["role"] == "agent":
                agent_cond, agent_params = "agent = ?", [user["username"]]
            else:
                agent_cond, agent_params = "1=1", []
            total_entries = db.execute(
                f"SELECT COUNT(*) AS c FROM entries WHERE {agent_cond}", agent_params
            ).fetchone()["c"]
            total_billed = db.execute(
                f"SELECT COALESCE(SUM(amount),0) AS s FROM entries WHERE {agent_cond}", agent_params
            ).fetchone()["s"]
            total_paid = db.execute(
                f"SELECT COALESCE(SUM(paid_amount),0) AS s FROM entries WHERE {agent_cond}", agent_params
            ).fetchone()["s"]
            by_method = {m: 0 for m in PAYMENT_METHODS}
            for r in db.execute(
                f"SELECT payment_method, COALESCE(SUM(paid_amount),0) AS s FROM entries "
                f"WHERE payment_method != '' AND {agent_cond} GROUP BY payment_method",
                agent_params,
            ).fetchall():
                if r["payment_method"] in by_method:
                    by_method[r["payment_method"]] = r["s"]
            by_agent = {}
            for r in db.execute(
                f"""
                SELECT agent,
                       COUNT(*) AS entries,
                       COALESCE(SUM(amount),0) AS billed,
                       COALESCE(SUM(paid_amount),0) AS paid
                FROM entries
                WHERE agent != '' AND {agent_cond}
                GROUP BY agent
                """,
                agent_params,
            ).fetchall():
                by_agent[r["agent"]] = {
                    "entries": r["entries"],
                    "billed": r["billed"],
                    "paid": r["paid"],
                    "pending": r["billed"] - r["paid"],
                }
            db.close()
            return _json(
                200,
                {
                    "total_entries": total_entries,
                    "total_billed": total_billed,
                    "total_paid": total_paid,
                    "pending": total_billed - total_paid,
                    "by_method": by_method,
                    "by_agent": by_agent,
                },
            )

        if path == "/api/today":
            today = date.today().isoformat()
            try:
                from zoneinfo import ZoneInfo
                today = datetime.now(ZoneInfo("Asia/Dhaka")).date().isoformat()
            except Exception:
                pass
            db = get_db()
            if user["role"] == "agent":
                where, params = "entry_date = ? AND agent = ?", [today, user["username"]]
            else:
                where, params = "entry_date = ?", [today]
            row = db.execute(
                f"SELECT COUNT(*) AS c, COALESCE(SUM(amount),0) AS billed, "
                f"COALESCE(SUM(paid_amount),0) AS paid FROM entries WHERE {where}",
                params,
            ).fetchone()
            db.close()
            return _json(
                200,
                {
                    "date": today,
                    "total_files": row["c"],
                    "total_bill": row["billed"],
                    "total_paid": row["paid"],
                },
            )

        if path == "/api/agents":
            if user["role"] != "admin":
                return _json(403, {"error": "Admin only"})
            db = get_db()
            rows = db.execute(
                """
                SELECT u.id, u.username, u.created_at,
                       (SELECT COUNT(*) FROM entries e WHERE e.agent = u.username) AS entry_count
                FROM users u WHERE u.role = 'agent' ORDER BY u.id
                """
            ).fetchall()
            db.close()
            return _json(200, {"agents": [row_dict(r) for r in rows]})

        if path == "/api/agentrates":
            if user["role"] != "admin":
                return _json(403, {"error": "Admin only"})
            db = get_db()
            rows = db.execute(
                "SELECT agent, single_rate, multi_rate, updated_at FROM agent_rates ORDER BY agent"
            ).fetchall()
            rates = {r["agent"]: {"single_rate": r["single_rate"], "multi_rate": r["multi_rate"],
                                  "updated_at": r["updated_at"]} for r in rows}
            db.close()
            return _json(200, {"rates": rates})

        # list agent-wise payment records (admin: any agent; agent: own only)
        if path == "/api/payments":
            db = get_db()
            if user["role"] == "agent":
                rows = db.execute(
                    "SELECT * FROM payments WHERE agent = ? ORDER BY payment_date DESC, id DESC",
                    (user["username"],),
                ).fetchall()
            else:
                agent_filter = (qs.get("agent", [""])[0] or "").strip()
                if agent_filter:
                    rows = db.execute(
                        "SELECT * FROM payments WHERE agent = ? ORDER BY payment_date DESC, id DESC",
                        (agent_filter,),
                    ).fetchall()
                else:
                    rows = db.execute(
                        "SELECT * FROM payments ORDER BY payment_date DESC, id DESC"
                    ).fetchall()
            db.close()
            return _json(200, {"payments": [row_dict(r) for r in rows]})

        # agent bill breakdown: each bill with due, plus totals
        if path == "/api/payments/breakdown":
            agent = (qs.get("agent", [""])[0] or "").strip()
            if user["role"] == "agent":
                agent = user["username"]
            if not agent:
                return _json(400, {"error": "agent is required"})
            db = get_db()
            if user["role"] == "admin" and not db.execute(
                "SELECT 1 FROM users WHERE username = ? AND role = 'agent'", (agent,)
            ).fetchone():
                db.close()
                return _json(404, {"error": f"Agent '{agent}' not found"})
            bills = [row_dict(b) for b in db.execute(
                "SELECT * FROM entries WHERE agent = ? ORDER BY entry_date, id",
                (agent,),
            ).fetchall()]
            for b in bills:
                b["due"] = b["amount"] - b["paid_amount"]
            total_billed = sum(b["amount"] for b in bills)
            total_paid = sum(b["paid_amount"] for b in bills)
            payments = db.execute(
                "SELECT * FROM payments WHERE agent = ? ORDER BY payment_date DESC, id DESC",
                (agent,),
            ).fetchall()
            db.close()
            return _json(200, {
                "agent": agent,
                "bills": bills,
                "payments": [row_dict(p) for p in payments],
                "total_billed": total_billed,
                "total_paid": total_paid,
                "total_due": total_billed - total_paid,
            })

        return _json(404, {"error": "Not found"})

    # ================= POST =================
    if method == "POST":

        if path == "/api/entry":
            if user["role"] != "admin":
                return _json(403, {"error": "Admin only"})
            try:
                data = json.loads(body.decode("utf-8")) if body else {}
            except Exception:
                return _json(400, {"error": "Invalid JSON body"})

            student_name = (data.get("student_name") or "").strip()
            sponsor_name = (data.get("sponsor_name") or "").strip()
            tin = (data.get("tin") or "").strip()
            tax_year = (data.get("tax_year") or "").strip()
            tax_type = (data.get("tax_type") or "").strip().lower()
            agent = (data.get("agent") or "").strip()
            entry_date = (data.get("entry_date") or "").strip()
            custom_amount_raw = data.get("custom_amount")
            year_count_raw = data.get("year_count", 1)

            missing = [
                f for f, v in [
                    ("student_name", student_name),
                    ("sponsor_name", sponsor_name),
                    ("tin", tin),
                    ("tax_year", tax_year),
                ] if not v
            ]
            if missing:
                return _json(400, {"error": "Missing fields: " + ", ".join(missing)})
            if tax_type not in VALID_TYPES:
                return _json(400, {"error": "tax_type must be one of: online, offline, real, zero"})

            db = get_db()
            if agent:
                agents = _agent_usernames(db)
                if agent not in agents:
                    db.close()
                    return _json(400, {"error": f"Agent '{agent}' does not exist"})

            if not entry_date:
                entry_date = date.today().isoformat()
            else:
                try:
                    entry_date = datetime.strptime(entry_date, "%Y-%m-%d").date().isoformat()
                except ValueError:
                    db.close()
                    return _json(400, {"error": "entry_date must be YYYY-MM-DD"})

            # --- bill amount: custom override > agent rate > tax-type default ---
            custom_amount = None
            if custom_amount_raw not in (None, ""):
                try:
                    custom_amount = int(custom_amount_raw)
                except (TypeError, ValueError):
                    db.close()
                    return _json(400, {"error": "custom_amount must be a number"})
                if custom_amount <= 0:
                    db.close()
                    return _json(400, {"error": "custom_amount must be greater than 0"})
            try:
                year_count = int(year_count_raw)
                if year_count < 1:
                    year_count = 1
            except (TypeError, ValueError):
                year_count = 1

            if custom_amount is not None:
                amount = custom_amount
            else:
                rate = get_agent_rate(db, agent)
                if rate is not None:
                    amount = rate["multi_rate"] if year_count >= 2 else rate["single_rate"]
                else:
                    amount = AMOUNT_BY_TYPE[tax_type]

            bill_no = next_bill_no(db)
            created_at = datetime.now().isoformat(timespec="seconds")
            cur = db.execute(
                """
                INSERT INTO entries
                    (bill_no, entry_date, student_name, sponsor_name, tin, tax_year, tax_type,
                     amount, paid_amount, payment_method, agent, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, '', ?, ?)
                """,
                (bill_no, entry_date, student_name, sponsor_name, tin, tax_year, tax_type,
                 amount, agent, created_at),
            )
            db.commit()
            row = db.execute("SELECT * FROM entries WHERE id = ?", (cur.lastrowid,)).fetchone()
            db.close()
            return _json(200, {"ok": True, "entry": row_dict(row)})

        if path == "/api/billentry":
            if user["role"] != "admin":
                return _json(403, {"error": "Admin only"})
            try:
                data = json.loads(body.decode("utf-8")) if body else {}
            except Exception:
                return _json(400, {"error": "Invalid JSON body"})

            entry_date = (data.get("entry_date") or "").strip()
            amount_raw = data.get("amount")
            method = (data.get("method") or "").strip()
            agent = (data.get("agent") or "").strip()

            if not entry_date:
                entry_date = date.today().isoformat()
            else:
                try:
                    entry_date = datetime.strptime(entry_date, "%Y-%m-%d").date().isoformat()
                except ValueError:
                    return _json(400, {"error": "entry_date must be YYYY-MM-DD"})

            try:
                amount = int(amount_raw)
            except (TypeError, ValueError):
                return _json(400, {"error": "amount must be a number"})
            if amount <= 0:
                return _json(400, {"error": "amount must be greater than 0"})
            if method not in PAYMENT_METHODS:
                return _json(400, {"error": "method must be one of: " + ", ".join(PAYMENT_METHODS)})

            db = get_db()
            if agent:
                agents = _agent_usernames(db)
                if agent not in agents:
                    db.close()
                    return _json(400, {"error": f"Agent '{agent}' does not exist"})

            bill_no = next_bill_no(db)
            created_at = datetime.now().isoformat(timespec="seconds")
            cur = db.execute(
                """
                INSERT INTO entries
                    (bill_no, entry_date, student_name, sponsor_name, tin, tax_year, tax_type,
                     amount, paid_amount, payment_method, agent, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (bill_no, entry_date, "—", "—", "—", "—", "online",
                 amount, amount, method, agent, created_at),
            )
            db.commit()
            row = db.execute("SELECT * FROM entries WHERE id = ?", (cur.lastrowid,)).fetchone()
            db.close()
            return _json(200, {"ok": True, "entry": row_dict(row)})

        if path == "/api/payment":
            if user["role"] != "admin":
                return _json(403, {"error": "Admin only"})
            try:
                data = json.loads(body.decode("utf-8")) if body else {}
            except Exception:
                return _json(400, {"error": "Invalid JSON body"})
            # agent-wise payment: amount is applied across the agent's bills
            agent = (data.get("agent") or "").strip()
            method = (data.get("method") or "").strip()
            if not agent:
                return _json(400, {"error": "agent is required (payment is agent-wise)"})
            if method not in PAYMENT_METHODS:
                return _json(400, {"error": "method must be one of: " + ", ".join(PAYMENT_METHODS)})
            try:
                amount = int(data.get("amount"))
            except (TypeError, ValueError):
                return _json(400, {"error": "amount must be a number"})
            if amount <= 0:
                return _json(400, {"error": "amount must be greater than 0"})
            payment_date = (data.get("payment_date") or "").strip()
            if payment_date:
                try:
                    payment_date = datetime.strptime(payment_date, "%Y-%m-%d").date().isoformat()
                except ValueError:
                    return _json(400, {"error": "payment_date must be YYYY-MM-DD"})
            else:
                payment_date = date.today().isoformat()

            db = get_db()
            agents = _agent_usernames(db)
            if agent not in agents:
                db.close()
                return _json(400, {"error": f"Agent '{agent}' does not exist"})

            # waterfall: apply payment to agent's unpaid bills, oldest first
            remaining = amount
            allocated = []  # [{id, bill_no, amount_before, amount_after, allocated}]
            pending_rows = db.execute(
                "SELECT id, bill_no, amount, paid_amount FROM entries "
                "WHERE agent = ? AND paid_amount < amount "
                "ORDER BY entry_date, id",
                (agent,),
            ).fetchall()
            for r in pending_rows:
                if remaining <= 0:
                    break
                due = r["amount"] - r["paid_amount"]
                alloc = min(due, remaining)
                new_paid = r["paid_amount"] + alloc
                db.execute(
                    "UPDATE entries SET paid_amount = ?, payment_method = ? WHERE id = ?",
                    (new_paid, method, r["id"]),
                )
                allocated.append({
                    "id": r["id"],
                    "bill_no": r["bill_no"],
                    "amount_before": r["paid_amount"],
                    "amount_after": new_paid,
                    "allocated": alloc,
                })
                remaining -= alloc

            created_at = datetime.now().isoformat(timespec="seconds")
            import json as _jsonmod
            allocation_json = _jsonmod.dumps(allocated)
            db.execute(
                "INSERT INTO payments (agent, amount, method, payment_date, created_at, allocation) VALUES (?, ?, ?, ?, ?, ?)",
                (agent, amount, method, payment_date, created_at, allocation_json),
            )
            db.commit()
            db.close()
            return _json(200, {
                "ok": True,
                "agent": agent,
                "amount": amount,
                "allocated": allocated,
                "remaining_unallocated": remaining,
            })

        if path == "/api/agents":
            if user["role"] != "admin":
                return _json(403, {"error": "Admin only"})
            try:
                data = json.loads(body.decode("utf-8")) if body else {}
            except Exception:
                return _json(400, {"error": "Invalid JSON body"})
            username = (data.get("username") or "").strip()
            password = (data.get("password") or "").strip()
            if not username or not password:
                return _json(400, {"error": "Username and password are required"})
            if not re.fullmatch(r"[\w.@+-]{3,50}", username):
                return _json(400, {"error": "Username must be 3-50 chars (letters, numbers, _ . @ + -)"})
            db = get_db()
            if db.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
                db.close()
                return _json(400, {"error": "Username already exists"})
            db.execute(
                "INSERT INTO users (username, password, role, created_at) VALUES (?, ?, 'agent', ?)",
                (username, hash_password(password), datetime.now().isoformat(timespec="seconds")),
            )
            db.commit()
            db.close()
            return _json(200, {"ok": True, "username": username})

        if path == "/api/agentrates":
            if user["role"] != "admin":
                return _json(403, {"error": "Admin only"})
            try:
                data = json.loads(body.decode("utf-8")) if body else {}
            except Exception:
                return _json(400, {"error": "Invalid JSON body"})
            agent = (data.get("agent") or "").strip()
            single_raw = data.get("single_rate")
            multi_raw = data.get("multi_rate")
            if not agent:
                return _json(400, {"error": "agent is required"})
            try:
                single_rate = int(single_raw)
                multi_rate = int(multi_raw)
            except (TypeError, ValueError):
                return _json(400, {"error": "single_rate and multi_rate must be numbers"})
            if single_rate < 0 or multi_rate < 0:
                return _json(400, {"error": "rates must be >= 0"})
            db = get_db()
            if not db.execute("SELECT 1 FROM users WHERE username = ? AND role = 'agent'", (agent,)).fetchone():
                db.close()
                return _json(400, {"error": f"Agent '{agent}' does not exist"})
            db.execute(
                "INSERT INTO agent_rates (agent, single_rate, multi_rate, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(agent) DO UPDATE SET single_rate=excluded.single_rate, "
                "multi_rate=excluded.multi_rate, updated_at=excluded.updated_at",
                (agent, single_rate, multi_rate, datetime.now().isoformat(timespec="seconds")),
            )
            db.commit()
            db.close()
            return _json(200, {"ok": True, "agent": agent, "single_rate": single_rate, "multi_rate": multi_rate})

        return _json(404, {"error": "Not found"})

    # ================= DELETE (admin only) =================
    if method == "DELETE":
        if user["role"] != "admin":
            return _json(403, {"error": "Admin only"})

        m = re.fullmatch(r"/api/agents/(\d+)", path)
        if m:
            agent_id = int(m.group(1))
            db = get_db()
            row = db.execute("SELECT username FROM users WHERE id = ?", (agent_id,)).fetchone()
            if row is None:
                db.close()
                return _json(404, {"error": "Agent not found"})
            db.execute("DELETE FROM users WHERE id = ?", (agent_id,))
            # unassign this agent's entries
            db.execute("UPDATE entries SET agent = '' WHERE agent = ?", (row["username"],))
            db.commit()
            db.close()
            return _json(200, {"ok": True})

        m = re.fullmatch(r"/api/entry/(\d+)", path)
        if m:
            db = get_db()
            db.execute("DELETE FROM entries WHERE id = ?", (int(m.group(1)),))
            db.commit()
            db.close()
            return _json(200, {"ok": True})

        m = re.fullmatch(r"/api/agentrates/([^/]+)", path)
        if m:
            agent = m.group(1)
            db = get_db()
            cur = db.execute("DELETE FROM agent_rates WHERE agent = ?", (agent,))
            db.commit()
            db.close()
            if cur.rowcount == 0:
                return _json(404, {"error": f"No rate configured for '{agent}'"})
            return _json(200, {"ok": True})

        # delete an agent-wise payment and revert its allocation
        m = re.fullmatch(r"/api/payments/(\d+)", path)
        if m:
            payment_id = int(m.group(1))
            db = get_db()
            pay = db.execute("SELECT * FROM payments WHERE id = ?", (payment_id,)).fetchone()
            if pay is None:
                db.close()
                return _json(404, {"error": "Payment not found"})
            import json as _jsonmod2
            try:
                allocated = _jsonmod2.loads(pay["allocation"]) if pay["allocation"] else []
            except Exception:
                allocated = []
            for a in allocated:
                db.execute(
                    "UPDATE entries SET paid_amount = MAX(0, paid_amount - ?), payment_method = '' "
                    "WHERE id = ? AND paid_amount >= ?",
                    (a["allocated"], a["id"], a["allocated"]),
                )
            db.execute("DELETE FROM payments WHERE id = ?", (payment_id,))
            db.commit()
            db.close()
            return _json(200, {"ok": True})

        return _json(404, {"error": "Not found"})

    # ================= PUT (edit entry, admin only) =================
    if method == "PUT":
        if user["role"] != "admin":
            return _json(403, {"error": "Admin only"})

        m = re.fullmatch(r"/api/entry/(\d+)", path)
        if not m:
            return _json(404, {"error": "Not found"})
        entry_id = int(m.group(1))

        try:
            data = json.loads(body.decode("utf-8")) if body else {}
        except Exception:
            return _json(400, {"error": "Invalid JSON body"})

        db = get_db()
        row = db.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
        if row is None:
            db.close()
            return _json(404, {"error": "Entry not found"})

        # build updates only for fields present in the request
        updates = {}
        params = []

        if "student_name" in data:
            student_name = (data.get("student_name") or "").strip()
            if not student_name:
                db.close()
                return _json(400, {"error": "student_name cannot be empty"})
            updates["student_name"] = student_name
            params.append(student_name)
        if "sponsor_name" in data:
            sponsor_name = (data.get("sponsor_name") or "").strip()
            if not sponsor_name:
                db.close()
                return _json(400, {"error": "sponsor_name cannot be empty"})
            updates["sponsor_name"] = sponsor_name
            params.append(sponsor_name)
        if "tin" in data:
            tin = (data.get("tin") or "").strip()
            if not tin:
                db.close()
                return _json(400, {"error": "tin cannot be empty"})
            updates["tin"] = tin
            params.append(tin)
        if "tax_year" in data:
            tax_year = (data.get("tax_year") or "").strip()
            if not tax_year:
                db.close()
                return _json(400, {"error": "tax_year cannot be empty"})
            updates["tax_year"] = tax_year
            params.append(tax_year)
        if "tax_type" in data:
            tax_type = (data.get("tax_type") or "").strip().lower()
            if tax_type not in VALID_TYPES:
                db.close()
                return _json(400, {"error": "tax_type must be one of: online, offline, real, zero"})
            updates["tax_type"] = tax_type
            params.append(tax_type)
        if "agent" in data:
            agent = (data.get("agent") or "").strip()
            if agent:
                agents = _agent_usernames(db)
                if agent not in agents:
                    db.close()
                    return _json(400, {"error": f"Agent '{agent}' does not exist"})
            updates["agent"] = agent
            params.append(agent)
        if "entry_date" in data:
            entry_date = (data.get("entry_date") or "").strip()
            try:
                entry_date = datetime.strptime(entry_date, "%Y-%m-%d").date().isoformat()
            except ValueError:
                db.close()
                return _json(400, {"error": "entry_date must be YYYY-MM-DD"})
            updates["entry_date"] = entry_date
            params.append(entry_date)
        if "amount" in data:
            amount_raw = data.get("amount")
            try:
                amount = int(amount_raw)
            except (TypeError, ValueError):
                db.close()
                return _json(400, {"error": "amount must be a number"})
            if amount < 0:
                db.close()
                return _json(400, {"error": "amount must be >= 0"})
            updates["amount"] = amount
            params.append(amount)

        if not updates:
            db.close()
            return _json(400, {"error": "No fields to update"})

        set_clause = ", ".join(f"{k} = ?" for k in updates)
        params.append(entry_id)
        db.execute(f"UPDATE entries SET {set_clause} WHERE id = ?", params)
        db.commit()
        row = db.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
        db.close()
        return _json(200, {"ok": True, "entry": row_dict(row)})

    return _json(404, {"error": "Not found"})
