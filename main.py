"""Hello Clinic: FastAPI entry point."""

import html
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket
from fastapi.responses import HTMLResponse

import db
import live

load_dotenv()  # optional: a missing .env is fine
logging.basicConfig(level=logging.INFO)

TEMPLATES = Path(__file__).parent / "templates"


def voice_enabled() -> bool:
    return bool(os.getenv("GEMINI_API_KEY", "").strip())


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    yield


app = FastAPI(title="Hello Clinic", lifespan=lifespan)


def render(name: str, **values: str) -> HTMLResponse:
    page = (TEMPLATES / name).read_text(encoding="utf-8")
    for key, value in values.items():
        page = page.replace("{{" + key + "}}", value)
    return HTMLResponse(page)


@app.get("/", response_class=HTMLResponse)
def patient_page():
    if voice_enabled():
        banner = ""
        button = '<button id="callBtn" class="call">Call the clinic · क्लिनिक को कॉल करें</button>'
    else:
        banner = '<div class="banner">Voice is off: GEMINI_API_KEY not set</div>'
        button = '<button class="call" disabled>Voice is off: GEMINI_API_KEY not set</button>'
    return render(
        "index.html",
        CLINIC=html.escape(db.CLINIC["name"]),
        DOCTOR=html.escape(db.CLINIC["doctor"]),
        BANNER=banner,
        CALL_BUTTON=button,
    )


@app.get("/dashboard", response_class=HTMLResponse)
def dashboard_page():
    rows = []
    for r in db.upcoming_appointments():
        rows.append(
            "<tr>"
            f"<td>{html.escape(r['slot_start'])}</td>"
            f"<td>{html.escape(r['patient_name'])}</td>"
            f"<td>{html.escape(r['phone'])}</td>"
            f"<td>{html.escape(r['status'])}</td>"
            f"<td>{html.escape(r['summary'] or '')}</td>"
            "</tr>"
        )
    empty = '<tr><td colspan="5">No upcoming appointments.</td></tr>'

    today = db.now_ist().strftime("%Y-%m-%d")
    call_rows = []
    for c in db.recent_calls():
        started = c["started_at"]
        when = started[11:16] if started.startswith(today) else started[:16]
        if c["ended_at"] is None:
            outcome = "in progress"
        else:
            outcome = c["outcome"] or "-"
        badge = '<span class="badge">URGENT</span> ' if c["urgent"] else ""
        call_rows.append(
            f'<tr class="{"urgent" if c["urgent"] else ""}">'
            f"<td>{html.escape(when)}</td>"
            f"<td>{html.escape(c['language'] or '-')}</td>"
            f"<td>{html.escape(outcome)}</td>"
            f"<td>{badge}{html.escape(c['urgent_reason'] or '')}</td>"
            "</tr>"
        )
    no_calls = '<tr><td colspan="4">No calls yet.</td></tr>'

    counts = db.today_counts()
    return render(
        "dashboard.html",
        CLINIC=html.escape(db.CLINIC["name"]),
        ROWS="\n".join(rows) or empty,
        CALL_ROWS="\n".join(call_rows) or no_calls,
        CALLS_TODAY=str(counts["calls"]),
        BOOKINGS_TODAY=str(counts["bookings"]),
        URGENT_TODAY=str(counts["urgent"]),
        URGENT_CLASS="hot" if counts["urgent"] else "",
    )


@app.websocket("/ws/call")
async def ws_call(websocket: WebSocket):
    await live.handle_call(websocket)


@app.get("/health")
def health():
    return {"status": "ok", "voice_enabled": voice_enabled(), "db_path": db.DB_PATH}
