"""SQLite storage for Hello Clinic: schema, clinic info and first-start seed data."""

import os
import sqlite3
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

# /data is the Docker volume; fall back to ./data for local runs.
DATA_DIR = "/data" if os.path.isdir("/data") else os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
DB_PATH = os.path.join(DATA_DIR, "clinic.db")

CLINIC = {
    "name": "Sharma Dental Clinic",
    "doctor": "Dr. Anita Sharma",
    "hours": [("10:00", "14:00"), ("17:00", "20:00")],
    "closed_weekdays": [6],  # Monday=0 ... Sunday=6
    "fee_rupees": 300,
    "slot_minutes": 15,
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS appointments (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_name TEXT    NOT NULL,
    phone        TEXT    NOT NULL,
    slot_start   TEXT    NOT NULL,          -- 'YYYY-MM-DD HH:MM', IST
    status       TEXT    NOT NULL DEFAULT 'booked',  -- booked | cancelled
    created_at   TEXT    NOT NULL,
    updated_at   TEXT    NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_booking_per_slot
    ON appointments(slot_start) WHERE status = 'booked';

CREATE TABLE IF NOT EXISTS calls (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at    TEXT NOT NULL,
    ended_at      TEXT,
    outcome       TEXT,                     -- booked | rescheduled | cancelled | info | urgent | dropped
    urgent        INTEGER NOT NULL DEFAULT 0,
    urgent_reason TEXT
);

CREATE TABLE IF NOT EXISTS intake (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    appointment_id INTEGER NOT NULL REFERENCES appointments(id),
    summary        TEXT    NOT NULL,
    consent        INTEGER NOT NULL DEFAULT 1,
    created_at     TEXT    NOT NULL
);
"""


def now_ist() -> datetime:
    return datetime.now(IST)


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def next_open_days(start: date, count: int) -> list[date]:
    days, d = [], start
    while len(days) < count:
        if d.weekday() not in CLINIC["closed_weekdays"]:
            days.append(d)
        d += timedelta(days=1)
    return days


def init_db() -> None:
    """Create tables and seed sample bookings the first time only."""
    os.makedirs(DATA_DIR, exist_ok=True)
    with connect() as conn:
        conn.executescript(SCHEMA)
        if conn.execute("SELECT COUNT(*) FROM appointments").fetchone()[0] == 0:
            _seed(conn)


def _seed(conn: sqlite3.Connection) -> None:
    stamp = now_ist().strftime("%Y-%m-%d %H:%M")
    day1, day2 = next_open_days(now_ist().date(), 2)
    bookings = [
        ("Rahul Verma", "9876543210", f"{day1} 10:30"),
        ("Priya Nair", "9811122233", f"{day1} 11:15"),
        ("Mohammed Asif", "9988776655", f"{day1} 17:45"),
        ("Sunita Devi", "9123456780", f"{day2} 10:00"),
        ("Arjun Mehta", "9001234567", f"{day2} 18:30"),
    ]
    for name, phone, slot in bookings:
        conn.execute(
            "INSERT INTO appointments (patient_name, phone, slot_start, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (name, phone, slot, stamp, stamp),
        )
    first_id = conn.execute("SELECT id FROM appointments ORDER BY id LIMIT 1").fetchone()[0]
    conn.execute(
        "INSERT INTO intake (appointment_id, summary, consent, created_at) VALUES (?, ?, 1, ?)",
        (first_id, "Tooth pain on lower left side for 3 days, worse with cold water.", stamp),
    )


def upcoming_appointments() -> list[sqlite3.Row]:
    today = now_ist().strftime("%Y-%m-%d")
    with connect() as conn:
        return conn.execute(
            "SELECT a.id, a.patient_name, a.phone, a.slot_start, a.status, i.summary "
            "FROM appointments a LEFT JOIN intake i ON i.appointment_id = a.id "
            "WHERE a.slot_start >= ? ORDER BY a.slot_start",
            (today,),
        ).fetchall()
