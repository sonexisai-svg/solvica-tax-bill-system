# SOLVICA GROUP — Tax File Bill System

An online tax file bill system with **Admin & Agent** login, entry management, agent-wise reports, and payment tracking.

## ✨ Features

- **Single login panel** — User ID + password → auto panel by role
- **Admin**: full access — entries, edit/delete, payments, add agents, reports
- **Agent**: view-only — entries, bills, reports (no entry, no correction)
- **Entry form**: date, student name, sponsor name, TIN, tax year (multiple years per entry), type of tax
- **Auto bill amount** per tax type:
  - Online → ৳1,000  |  Offline → ৳1,000
  - Real → ৳2,000   |  Zero → ৳500
- **Search** by student name / sponsor name / TIN
- **Reports** — date range (start–end), agent-wise summary
- **Payments** — total billed / paid / pending, method: Bank / bKash / Nagad / Cash
- **Printable Tax File Bill** per entry
- Data stored in SQLite (`tax_bills.db`)

## 🔐 Default accounts

| Role  | User ID | Password      |
|-------|---------|---------------|
| Admin | `admin` | `Mss01410308054$` |
| Agent | `rafat` | `Ab123456$`       |

> Change these after first login if needed (update `DEFAULT_USERS` in `server.py`).

## 🚀 Run locally

```bash
git clone https://github.com/sonexisai-svg/solvica-tax-bill-system.git
cd solvica-tax-bill-system
python3 server.py
```

Then open **http://localhost:8000**

> Requires Python 3.8+. No third-party packages — the server uses only the Python standard library.

## 🐳 Run with Docker

```bash
docker build -t solvica-tax-bill .
docker run -p 8000:8000 solvica-tax-bill
```

Open **http://localhost:8000**

## ☁️ Deploy to a PaaS (Render / Railway / Fly / etc.)

The app is a single Python process listening on **port 8000**, so it deploys anywhere:

- **Render**: connect the repo, set start command `python3 server.py`, free web service is enough.
- **Railway**: `railway init`, deploy — the app auto-starts on port 8000.
- **Fly.io**: `fly launch`, `fly deploy`.

The database file (`tax_bills.db`) is created automatically on first start. For production, mount a persistent volume/disk so data survives redeploys.

## 📁 Project structure

```
server.py        Backend server (HTTP API + SQLite, stdlib only)
index.html       Frontend UI
Dockerfile       Docker image definition
requirements.txt (no third-party deps)
```

## 📡 API overview

| Method | Endpoint            | Auth        | Description                       |
|--------|---------------------|-------------|-----------------------------------|
| POST   | `/api/login`        | public      | Login, sets session cookie         |
| POST   | `/api/logout`       | login       | Logout                            |
| GET    | `/api/me`           | login       | Current user                       |
| GET    | `/api/entries`      | login       | List/search entries                |
| POST   | `/api/entry`        | admin       | Create entry                       |
| DELETE | `/api/entry/<id>`   | admin       | Delete entry                       |
| GET    | `/api/report`       | login       | Report (daily/monthly/yearly/range + agent) |
| GET    | `/api/bill/<id>`    | login       | Get a bill                        |
| GET    | `/api/summary`      | login       | Totals + by-method + by-agent     |
| GET    | `/api/agents`       | admin       | List agents                       |
| POST   | `/api/agents`       | admin       | Add agent                         |
| DELETE | `/api/agents/<id>`  | admin       | Delete agent                       |
| POST   | `/api/payment`      | admin       | Update payment                    |

---
© SOLVICA GROUP · Tax File Bill System
