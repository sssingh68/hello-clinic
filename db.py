"""SQLite storage for Hello Clinic: schema, seed data, booking rules and call log."""

import os
import re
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
    "hours": [("10:00", "14:00"), ("17:00", "20:00")],  # [morning, evening]
    "closed_weekdays": [6],  # Monday=0 ... Sunday=6
    "fee_rupees": 300,
    "slot_minutes": 15,
}
MAX_DAYS_AHEAD = 60
PHONE_RE = re.compile(r"^[6-9]\d{9}$")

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
    urgent_reason TEXT,
    language      TEXT,                     -- hindi | english | hinglish | unknown
    transcript    TEXT                      -- only when the patient consented to intake; else NULL
);

CREATE TABLE IF NOT EXISTS intake (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    appointment_id INTEGER NOT NULL REFERENCES appointments(id),
    summary        TEXT    NOT NULL,
    consent        INTEGER NOT NULL DEFAULT 1,
    created_at     TEXT    NOT NULL
);
"""


class BookingError(Exception):
    """A rule was broken; the message is safe to pass to the assistant."""


def now_ist() -> datetime:
    return datetime.now(IST)


def _stamp() -> str:
    return now_ist().strftime("%Y-%m-%d %H:%M:%S")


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
    """Create tables (and add columns missing from older DBs); seed sample bookings the first time only."""
    os.makedirs(DATA_DIR, exist_ok=True)
    with connect() as conn:
        conn.executescript(SCHEMA)
        existing = {r["name"] for r in conn.execute("PRAGMA table_info(calls)")}
        for col in ("language", "transcript"):
            if col not in existing:
                conn.execute(f"ALTER TABLE calls ADD COLUMN {col} TEXT")
        if conn.execute("SELECT COUNT(*) FROM appointments").fetchone()[0] == 0:
            _seed(conn)


def _seed(conn: sqlite3.Connection) -> None:
    stamp = _stamp()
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


def recent_calls(limit: int = 20) -> list[sqlite3.Row]:
    """The latest calls, with urgent ones moved to the top."""
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM (SELECT * FROM calls ORDER BY started_at DESC, id DESC LIMIT ?) "
            "ORDER BY urgent DESC, started_at DESC, id DESC",
            (limit,),
        ).fetchall()


def today_counts() -> dict:
    """Today's calls, calls that ended in a booking, and urgent calls (IST)."""
    today = now_ist().strftime("%Y-%m-%d")
    with connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*), "
            "COALESCE(SUM(outcome = 'booked'), 0), "
            "COALESCE(SUM(urgent), 0) "
            "FROM calls WHERE started_at LIKE ?",
            (f"{today}%",),
        ).fetchone()
    return {"calls": row[0], "bookings": row[1], "urgent": row[2]}


# ---------- validation ----------

def hours_text() -> str:
    return " and ".join(f"{a}-{b}" for a, b in CLINIC["hours"])


def normalize_phone(raw) -> str:
    digits = re.sub(r"\D", "", str(raw or ""))
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if not PHONE_RE.match(digits):
        raise BookingError(
            "Invalid phone number. It must be a 10-digit Indian mobile number starting with 6, 7, 8 or 9. "
            "Ask the patient to say it again."
        )
    return digits


def _parse_date(raw) -> date:
    try:
        d = date.fromisoformat(str(raw).strip())
    except ValueError:
        raise BookingError("Date must be in YYYY-MM-DD format.")
    today = now_ist().date()
    if d < today:
        raise BookingError("That date is in the past. Ask for a future date.")
    if d > today + timedelta(days=MAX_DAYS_AHEAD):
        raise BookingError(f"Bookings are open only for the next {MAX_DAYS_AHEAD} days.")
    if d.weekday() in CLINIC["closed_weekdays"]:
        raise BookingError("The clinic is closed on Sunday. Offer another day.")
    return d


def _session_slots(start: str, end: str) -> list[str]:
    t = datetime.strptime(start, "%H:%M")
    close = datetime.strptime(end, "%H:%M")
    step = timedelta(minutes=CLINIC["slot_minutes"])
    out = []
    while t + step <= close:
        out.append(t.strftime("%H:%M"))
        t += step
    return out


def _parse_slot(raw) -> str:
    try:
        dt = datetime.strptime(str(raw).strip(), "%Y-%m-%d %H:%M")
    except ValueError:
        raise BookingError("slot_start must look like 'YYYY-MM-DD HH:MM' (24-hour time).")
    d = _parse_date(dt.date().isoformat())
    hhmm = dt.strftime("%H:%M")
    all_slots = [s for a, b in CLINIC["hours"] for s in _session_slots(a, b)]
    if hhmm not in all_slots:
        raise BookingError(
            f"{hhmm} is not an appointment time. The clinic is open {hours_text()}, "
            f"in {CLINIC['slot_minutes']}-minute slots. Offer a time from get_free_slots."
        )
    if dt.replace(tzinfo=IST) <= now_ist():
        raise BookingError("That time has already passed. Offer a later time.")
    return f"{d.isoformat()} {hhmm}"


def _booking_row(conn, booking_id) -> sqlite3.Row:
    try:
        bid = int(booking_id)
    except (TypeError, ValueError):
        raise BookingError("booking_id must be a number from find_booking or book_appointment.")
    row = conn.execute("SELECT * FROM appointments WHERE id = ?", (bid,)).fetchone()
    if not row:
        raise BookingError("No booking with that ID.")
    if row["status"] != "booked":
        raise BookingError("That booking is already cancelled.")
    return row


def _describe(row) -> dict:
    dt = datetime.strptime(row["slot_start"], "%Y-%m-%d %H:%M")
    return {
        "booking_id": row["id"],
        "name": row["patient_name"],
        "phone": row["phone"],
        "date": dt.strftime("%Y-%m-%d"),
        "weekday": dt.strftime("%A"),
        "time": dt.strftime("%H:%M"),
    }


# ---------- agent actions ----------

def clinic_info() -> dict:
    today = now_ist().date()
    return {
        "name": CLINIC["name"],
        "doctor": CLINIC["doctor"],
        "hours": hours_text(),
        "closed": "Sunday",
        "fee_rupees": CLINIC["fee_rupees"],
        "slot_minutes": CLINIC["slot_minutes"],
        "today": today.isoformat(),
        "today_weekday": today.strftime("%A"),
    }


def free_slots(date_str, part_of_day) -> dict:
    d = _parse_date(date_str)
    part = str(part_of_day or "any").strip().lower()
    sessions = {"morning": CLINIC["hours"][:1], "evening": CLINIC["hours"][1:], "any": CLINIC["hours"]}
    if part not in sessions:
        raise BookingError("part_of_day must be 'morning', 'evening' or 'any'.")
    candidates = [f"{d} {s}" for a, b in sessions[part] for s in _session_slots(a, b)]
    now = now_ist().strftime("%Y-%m-%d %H:%M")
    with connect() as conn:
        taken = {r[0] for r in conn.execute(
            "SELECT slot_start FROM appointments WHERE status = 'booked' AND slot_start LIKE ?", (f"{d}%",)
        )}
    free = [c[-5:] for c in candidates if c not in taken and c > now]
    return {
        "date": d.isoformat(),
        "weekday": d.strftime("%A"),
        "part_of_day": part,
        "free_times": free,
        "note": "Offer two or three of these times." if free else "No free times. Offer another day or part of day.",
    }


def book(name, phone, slot_start) -> dict:
    name = " ".join(str(name or "").split())
    if not (2 <= len(name) <= 60):
        raise BookingError("Please get the patient's name.")
    phone = normalize_phone(phone)
    slot = _parse_slot(slot_start)
    stamp = _stamp()
    try:
        with connect() as conn:
            cur = conn.execute(
                "INSERT INTO appointments (patient_name, phone, slot_start, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (name, phone, slot, stamp, stamp),
            )
            row = conn.execute("SELECT * FROM appointments WHERE id = ?", (cur.lastrowid,)).fetchone()
    except sqlite3.IntegrityError:
        raise BookingError("That time is already booked. Offer another free time.")
    return {"status": "booked", **_describe(row), "fee_rupees": CLINIC["fee_rupees"]}


def find_by_phone(phone) -> dict:
    phone = normalize_phone(phone)
    now = now_ist().strftime("%Y-%m-%d %H:%M")
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM appointments WHERE phone = ? AND status = 'booked' AND slot_start > ? "
            "ORDER BY slot_start",
            (phone, now),
        ).fetchall()
    if not rows:
        return {"bookings": [], "note": "No upcoming booking for this number. Check the number with the patient."}
    return {"bookings": [_describe(r) for r in rows]}


def reschedule(booking_id, new_slot_start) -> dict:
    slot = _parse_slot(new_slot_start)
    try:
        with connect() as conn:
            row = _booking_row(conn, booking_id)
            if row["slot_start"] == slot:
                raise BookingError("The booking is already at that time.")
            old = _describe(row)
            conn.execute(
                "UPDATE appointments SET slot_start = ?, updated_at = ? WHERE id = ?",
                (slot, _stamp(), row["id"]),
            )
            new = _describe(conn.execute("SELECT * FROM appointments WHERE id = ?", (row["id"],)).fetchone())
    except sqlite3.IntegrityError:
        raise BookingError("That time is already booked. Offer another free time.")
    return {"status": "rescheduled", "old_date": old["date"], "old_time": old["time"], **new}


def cancel(booking_id) -> dict:
    with connect() as conn:
        row = _booking_row(conn, booking_id)
        conn.execute(
            "UPDATE appointments SET status = 'cancelled', updated_at = ? WHERE id = ?", (_stamp(), row["id"])
        )
    return {"status": "cancelled", **_describe(row)}


def save_intake(booking_id, summary) -> dict:
    summary = " ".join(str(summary or "").split())
    if not summary:
        raise BookingError("Summary is empty.")
    summary = summary[:500]
    with connect() as conn:
        row = _booking_row(conn, booking_id)
        conn.execute("DELETE FROM intake WHERE appointment_id = ?", (row["id"],))
        conn.execute(
            "INSERT INTO intake (appointment_id, summary, consent, created_at) VALUES (?, ?, 1, ?)",
            (row["id"], summary, _stamp()),
        )
    return {"status": "saved", "booking_id": row["id"]}


# ---------- call log ----------

def start_call() -> int:
    with connect() as conn:
        return conn.execute("INSERT INTO calls (started_at) VALUES (?)", (_stamp(),)).lastrowid


def mark_call_urgent(call_id: int, reason: str) -> None:
    with connect() as conn:
        conn.execute("UPDATE calls SET urgent = 1, urgent_reason = ? WHERE id = ?", (reason[:300], call_id))


def finish_call(call_id: int, outcome: str, language: str, transcript: str | None) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE calls SET ended_at = ?, outcome = ?, language = ?, transcript = ? WHERE id = ?",
            (_stamp(), outcome, language, transcript, call_id),
        )
