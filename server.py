#!/usr/bin/env python3
"""
SOLVICA GROUP — Tax File Bill System (admin + agent)

- Single login panel: user id + password -> auto panel by role
- Admin: full access (entry, edit/delete, payments, add agents, reports)
- Agent: view-only (entries, bills, reports) — no entry, no correction
- Each entry can be assigned to an agent; reports support agent-wise filter

Bill amount per tax type:
  Online  -> 1000 Tk   Offline -> 1000 Tk
  Real    -> 2000 Tk   Zero    -> 500 Tk
"""

import json
import os
import re
import sqlite3
import hashlib
import uuid
from datetime import datetime, date
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

HOST = "0.0.0.0"
# Use the PORT environment variable when provided (e.g. Render, Railway, Fly),
# defaulting to 8000 for local runs.
PORT = int(os.environ.get("PORT", "8000"))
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


def row_dict(r):
    return dict(r)


class Handler(BaseHTTPRequestHandler):
    server_version = "SOLVICATaxBill/3.0"

    def log_message(self, fmt, *args):
        pass

    # ---------- helpers ----------
    def _json(self, code, obj, set_cookie=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if set_cookie:
            self.send_header("Set-Cookie", set_cookie)
        self.end_headers()
        self.wfile.write(body)

    def _html(self, text):
        body = text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        length = int(self.headers.get("Content-Length", 0) or 0)
        raw = self.rfile.read(length) if length else b""
        return json.loads(raw.decode("utf-8")) if raw else {}

    def _token(self):
        cookie = self.headers.get("Cookie", "")
        for part in cookie.split(";"):
            part = part.strip()
            if part.startswith("token="):
                return part[len("token="):]
        return None

    def _current_user(self):
        return SESSIONS.get(self._token())

    def _agent_usernames(self, db):
        return {
            r["username"]
            for r in db.execute("SELECT username FROM users WHERE role = 'agent'").fetchall()
        }

    # ---------- GET routes ----------
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/" or path == "/index.html":
            with open(INDEX_PATH, "r", encoding="utf-8") as f:
                self._html(f.read())
            return

        if path == "/api/me":
            user = self._current_user()
            if not user:
                self._json(401, {"error": "Login required"})
                return
            self._json(200, {"user": user})
            return

        user = self._current_user()
        if not user:
            self._json(401, {"error": "Login required"})
            return

        if path == "/api/entries":
            q = (qs.get("q", [""])[0] or "").strip()
            db = get_db()
            if q:
                like = f"%{q}%"
                rows = db.execute(
                    """
                    SELECT * FROM entries
                    WHERE student_name LIKE ? OR sponsor_name LIKE ? OR tin LIKE ?
                    ORDER BY entry_date DESC, id DESC
                    """,
                    (like, like, like),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM entries ORDER BY entry_date DESC, id DESC"
                ).fetchall()
            db.close()
            entries = [row_dict(r) for r in rows]
            total = sum(e["amount"] for e in entries)
            self._json(200, {"entries": entries, "count": len(entries), "total_amount": total})
            return

        if path == "/api/report":
            rtype = (qs.get("type", [""])[0] or "").strip().lower()
            value = (qs.get("value", [""])[0] or "").strip()
            agent = (qs.get("agent", [""])[0] or "").strip()
            if rtype == "daily" and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                self._json(400, {"error": "Daily report needs date format YYYY-MM-DD"})
                return
            if rtype == "monthly" and not re.fullmatch(r"\d{4}-\d{2}", value):
                self._json(400, {"error": "Monthly report needs format YYYY-MM"})
                return
            if rtype == "yearly" and not re.fullmatch(r"\d{4}", value):
                self._json(400, {"error": "Yearly report needs format YYYY"})
                return
            if rtype == "range":
                start = (qs.get("start", [""])[0] or "").strip()
                end = (qs.get("end", [""])[0] or "").strip()
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", start):
                    self._json(400, {"error": "Start date must be YYYY-MM-DD"})
                    return
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", end):
                    self._json(400, {"error": "End date must be YYYY-MM-DD"})
                    return
                if start > end:
                    self._json(400, {"error": "Start date cannot be after end date"})
                    return
                value = f"{start} to {end}"
            if rtype not in ("daily", "monthly", "yearly", "range"):
                self._json(400, {"error": "type must be daily, monthly, yearly or range"})
                return

            if rtype == "daily":
                where, params = "entry_date = ?", [value]
            elif rtype == "monthly":
                where, params = "substr(entry_date,1,7) = ?", [value]
            elif rtype == "yearly":
                where, params = "substr(entry_date,1,4) = ?", [value]
            else:
                where = "entry_date >= ? AND entry_date <= ?"
                params = [qs.get("start", [""])[0], qs.get("end", [""])[0]]
            if agent:
                where += " AND agent = ?"
                params.append(agent)

            db = get_db()
            rows = db.execute(
                f"SELECT * FROM entries WHERE {where} ORDER BY entry_date DESC, id DESC",
                params,
            ).fetchall()
            entries = [row_dict(r) for r in rows]
            db.close()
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

            self._json(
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
            return

        m = re.fullmatch(r"/api/bill/(\d+)", path)
        if m:
            bill_id = int(m.group(1))
            db = get_db()
            row = db.execute("SELECT * FROM entries WHERE id = ?", (bill_id,)).fetchone()
            db.close()
            if row is None:
                self._json(404, {"error": "Bill not found"})
                return
            entry = row_dict(row)
            self._json(
                200,
                {"company": COMPANY, "bill": entry, "title": "TAX FILE BILL"},
            )
            return

        if path == "/api/summary":
            db = get_db()
            total_entries = db.execute("SELECT COUNT(*) AS c FROM entries").fetchone()["c"]
            total_billed = db.execute(
                "SELECT COALESCE(SUM(amount),0) AS s FROM entries"
            ).fetchone()["s"]
            total_paid = db.execute(
                "SELECT COALESCE(SUM(paid_amount),0) AS s FROM entries"
            ).fetchone()["s"]
            by_method = {m: 0 for m in PAYMENT_METHODS}
            for r in db.execute(
                "SELECT payment_method, COALESCE(SUM(paid_amount),0) AS s FROM entries "
                "WHERE payment_method != '' GROUP BY payment_method"
            ).fetchall():
                if r["payment_method"] in by_method:
                    by_method[r["payment_method"]] = r["s"]
            by_agent = {}
            for r in db.execute(
                """
                SELECT agent,
                       COUNT(*) AS entries,
                       COALESCE(SUM(amount),0) AS billed,
                       COALESCE(SUM(paid_amount),0) AS paid
                FROM entries
                WHERE agent != ''
                GROUP BY agent
                """
            ).fetchall():
                by_agent[r["agent"]] = {
                    "entries": r["entries"],
                    "billed": r["billed"],
                    "paid": r["paid"],
                    "pending": r["billed"] - r["paid"],
                }
            db.close()
            self._json(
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
            return

        if path == "/api/agents":
            if user["role"] != "admin":
                self._json(403, {"error": "Admin only"})
                return
            db = get_db()
            rows = db.execute(
                """
                SELECT u.id, u.username, u.created_at,
                       (SELECT COUNT(*) FROM entries e WHERE e.agent = u.username) AS entry_count
                FROM users u WHERE u.role = 'agent' ORDER BY u.id
                """
            ).fetchall()
            db.close()
            self._json(200, {"agents": [row_dict(r) for r in rows]})
            return

        self._json(404, {"error": "Not found"})

    # ---------- POST routes ----------
    def do_POST(self):
        parsed = urlparse(self.path)

        if parsed.path == "/api/login":
            try:
                data = self._read_json()
            except Exception:
                self._json(400, {"error": "Invalid JSON body"})
                return
            username = (data.get("username") or "").strip()
            password = (data.get("password") or "").strip()
            if not username or not password:
                self._json(400, {"error": "Username and password required"})
                return
            db = get_db()
            row = db.execute(
                "SELECT * FROM users WHERE username = ?", (username,)
            ).fetchone()
            db.close()
            if row is None or row["password"] != hash_password(password):
                self._json(401, {"error": "Invalid username or password"})
                return
            token = uuid.uuid4().hex
            SESSIONS[token] = {"username": row["username"], "role": row["role"]}
            self._json(
                200,
                {"ok": True, "user": SESSIONS[token]},
                set_cookie=f"token={token}; Path=/; HttpOnly; SameSite=Lax",
            )
            return

        if parsed.path == "/api/logout":
            token = self._token()
            if token in SESSIONS:
                del SESSIONS[token]
            self._json(
                200,
                {"ok": True},
                set_cookie="token=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0",
            )
            return

        user = self._current_user()
        if not user:
            self._json(401, {"error": "Login required"})
            return

        if parsed.path == "/api/entry":
            if user["role"] != "admin":
                self._json(403, {"error": "Admin only"})
                return
            try:
                data = self._read_json()
            except Exception:
                self._json(400, {"error": "Invalid JSON body"})
                return

            student_name = (data.get("student_name") or "").strip()
            sponsor_name = (data.get("sponsor_name") or "").strip()
            tin = (data.get("tin") or "").strip()
            tax_year = (data.get("tax_year") or "").strip()
            tax_type = (data.get("tax_type") or "").strip().lower()
            agent = (data.get("agent") or "").strip()
            entry_date = (data.get("entry_date") or "").strip()

            missing = [
                f for f, v in [
                    ("student_name", student_name),
                    ("sponsor_name", sponsor_name),
                    ("tin", tin),
                    ("tax_year", tax_year),
                ] if not v
            ]
            if missing:
                self._json(400, {"error": "Missing fields: " + ", ".join(missing)})
                return
            if tax_type not in VALID_TYPES:
                self._json(400, {"error": "tax_type must be one of: online, offline, real, zero"})
                return

            db = get_db()
            if agent:
                agents = self._agent_usernames(db)
                if agent not in agents:
                    db.close()
                    self._json(400, {"error": f"Agent '{agent}' does not exist"})
                    return

            if not entry_date:
                entry_date = date.today().isoformat()
            else:
                try:
                    entry_date = datetime.strptime(entry_date, "%Y-%m-%d").date().isoformat()
                except ValueError:
                    db.close()
                    self._json(400, {"error": "entry_date must be YYYY-MM-DD"})
                    return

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
            self._json(200, {"ok": True, "entry": row_dict(row)})
            return

        if parsed.path == "/api/payment":
            if user["role"] != "admin":
                self._json(403, {"error": "Admin only"})
                return
            try:
                data = self._read_json()
            except Exception:
                self._json(400, {"error": "Invalid JSON body"})
                return
            entry_id = data.get("entry_id")
            method = (data.get("method") or "").strip()
            if method not in PAYMENT_METHODS:
                self._json(400, {"error": "method must be one of: " + ", ".join(PAYMENT_METHODS)})
                return
            try:
                amount = int(data.get("amount"))
            except (TypeError, ValueError):
                self._json(400, {"error": "amount must be a number"})
                return
            if amount < 0:
                self._json(400, {"error": "amount cannot be negative"})
                return

            db = get_db()
            row = db.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
            if row is None:
                db.close()
                self._json(404, {"error": "Bill not found"})
                return
            if amount > row["amount"]:
                db.close()
                self._json(400, {"error": "Paid amount cannot exceed bill amount"})
                return
            db.execute(
                "UPDATE entries SET paid_amount = ?, payment_method = ? WHERE id = ?",
                (amount, method, entry_id),
            )
            db.commit()
            row = db.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
            db.close()
            self._json(200, {"ok": True, "entry": row_dict(row)})
            return

        if parsed.path == "/api/agents":
            if user["role"] != "admin":
                self._json(403, {"error": "Admin only"})
                return
            try:
                data = self._read_json()
            except Exception:
                self._json(400, {"error": "Invalid JSON body"})
                return
            username = (data.get("username") or "").strip()
            password = (data.get("password") or "").strip()
            if not username or not password:
                self._json(400, {"error": "Username and password are required"})
                return
            if not re.fullmatch(r"[\w.@+-]{3,50}", username):
                self._json(400, {"error": "Username must be 3-50 chars (letters, numbers, _ . @ + -)"})
                return
            db = get_db()
            if db.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
                db.close()
                self._json(400, {"error": "Username already exists"})
                return
            db.execute(
                "INSERT INTO users (username, password, role, created_at) VALUES (?, ?, 'agent', ?)",
                (username, hash_password(password), datetime.now().isoformat(timespec="seconds")),
            )
            db.commit()
            db.close()
            self._json(200, {"ok": True, "username": username})
            return

        self._json(404, {"error": "Not found"})

    # ---------- DELETE routes (admin only) ----------
    def do_DELETE(self):
        user = self._current_user()
        if not user:
            self._json(401, {"error": "Login required"})
            return
        if user["role"] != "admin":
            self._json(403, {"error": "Admin only"})
            return

        m = re.fullmatch(r"/api/agents/(\d+)", urlparse(self.path).path)
        if m:
            agent_id = int(m.group(1))
            db = get_db()
            row = db.execute("SELECT username FROM users WHERE id = ?", (agent_id,)).fetchone()
            if row is None:
                db.close()
                self._json(404, {"error": "Agent not found"})
                return
            db.execute("DELETE FROM users WHERE id = ?", (agent_id,))
            # unassign this agent's entries
            db.execute("UPDATE entries SET agent = '' WHERE agent = ?", (row["username"],))
            db.commit()
            db.close()
            self._json(200, {"ok": True})
            return

        m = re.fullmatch(r"/api/entry/(\d+)", urlparse(self.path).path)
        if m:
            db = get_db()
            db.execute("DELETE FROM entries WHERE id = ?", (int(m.group(1)),))
            db.commit()
            db.close()
            self._json(200, {"ok": True})
            return

        self._json(404, {"error": "Not found"})


def main():
    init_db()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"[SOLVICA GROUP] Tax File Bill System running at http://{HOST}:{PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
