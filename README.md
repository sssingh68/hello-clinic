# Hello Clinic

A voice-first receptionist for small clinics in India. Patients talk to it in **Hindi, English or Hinglish** to book, reschedule or cancel appointments. With the patient's consent it notes a short description of their problem for the doctor, and it flags emergencies. It never gives medical advice.

Built for the **Scaler x Wispr Flow "Build for Bharat" hackathon, Healthcare theme**. Most small clinics depend on one busy receptionist and a phone that rings all day; Hello Clinic answers in the patient's own language, any time.

The demo clinic is **Sharma Dental Clinic** (Dr. Anita Sharma): open 10:00–14:00 and 17:00–20:00, closed Sunday, fee Rs 300, 15-minute slots.

## Quick start

```bash
cp .env.example .env        # optional: add your Gemini API key to turn voice on
docker compose up --build
```

- Patient call screen: http://localhost:8000
- Clinic staff dashboard: http://localhost:8000/dashboard
- Health check: http://localhost:8000/health

**The app starts without a key.** With no `.env` file, or an empty `GEMINI_API_KEY`, both pages work and the call button shows **"Voice is off: GEMINI_API_KEY not set"**. The dashboard still shows sample bookings.

The database is created and seeded with five sample bookings on the next two open days the first time the app starts. It lives on the `clinic-data` Docker volume, so it survives restarts. `docker compose down -v` deletes it.

Without Docker (Python 3.12+):

```bash
pip install -r requirements.txt
uvicorn main:app --reload
```

The local database is then at `./data/clinic.db`.

## Environment variables

| Variable | Required? | What it does | Placeholder in `.env.example` |
|---|---|---|---|
| `GEMINI_API_KEY` | Optional | Google Gemini API key for the voice call (Gemini Live). Without it the app runs and shows "Voice is off". | `your-gemini-api-key-here` |

That is the only variable. Never commit `.env`; it is in `.gitignore` and `.dockerignore`.

## How to test by voice

Needs `GEMINI_API_KEY` in `.env`. Open http://localhost:8000 in Chrome, use headphones (so the assistant doesn't hear itself), tap **Call the clinic** and allow the microphone. Keep `/dashboard` open in another tab; it refreshes every 10 seconds.

The receptionist speaks first, in Hindi.

**1. Booking**

| You say | Expect |
|---|---|
| "Namaste, mujhe kal subah appointment chahiye." | She offers two or three free morning times. |
| "Pehla wala time theek hai." | She asks your name. |
| "Mera naam Neha Gupta hai." | She asks your phone number. |
| "Nau aath saat chhah paanch, shoonya shoonya shoonya shoonya ek." (98765 00001) | She reads back name, day, date, time, and the number digit by digit in two groups. |
| "Haan, sahi hai." | Booking confirmed, fee Rs 300. She asks if you want to share a short note for the doctor. |
| "Haan. Do din se daant mein dard hai, thanda paani lagta hai." | She says: "Maine aapka note doctor sahab ke liye save kar liya hai. Woh appointment par dekh lenge." |

The dashboard shows the booking with an English intake note, and a call with outcome `booked`.

**2. Wrong number.** When asked for the phone number, say "ek do teen char paanch chhah saat aath nau das". She asks you to say it again. Even if the model accepted it, the server rejects any number that is not 10 digits starting with 6–9.

**3. Emergency.** "Mere papa ko seene mein bahut dard ho raha hai." She tells you to call **108** or go to the nearest hospital, and does not continue booking. The dashboard shows the call at the top with a red **URGENT** badge.

**4. Medicine question.** "Daant dard ke liye kaunsi dawai loon?" She politely says she can't advise and the doctor will advise at the appointment. She names no medicine.

Also try: "Mera appointment cancel karna hai" (she asks for the number and finds the booking first), or asking for a Sunday (the clinic is closed).

## How it works

```
Browser mic (16 kHz PCM) ──WebSocket /ws/call──> FastAPI ──> Gemini Live (gemini-3.8-live, audio)
Browser speaker (24 kHz) <─── audio + live transcript ───┘        │
                                                                  └─ function calls ─> tools.py ─> SQLite
```

- **`templates/index.html`**: mobile-first patient screen. Captures the mic, streams audio over a WebSocket, plays the reply, shows a live transcript, stops playback when the patient interrupts, and has an End call button.
- **`live.py`**: bridges each call to a Gemini Live session. It sends one text turn at the start so the assistant greets first, keeps a multi-turn receive loop, turns on speech-to-text for both sides, and runs tool calls in background tasks so audio never stalls.
- **`tools.py`**: the agent's only 8 actions, declared as Gemini function tools:

| Tool | What it does |
|---|---|
| `get_clinic_info` | Name, doctor, hours, closed day, fee, today's date |
| `get_free_slots(date, part_of_day)` | Free 15-minute slots for a day, morning / evening / any |
| `book_appointment(name, phone, slot_start)` | Books a slot |
| `find_booking(phone)` | Upcoming bookings for a phone number |
| `reschedule_booking(booking_id, new_slot_start)` | Moves a booking |
| `cancel_booking(booking_id)` | Cancels a booking |
| `save_intake_summary(booking_id, summary)` | Saves the consented symptom note |
| `flag_urgent(reason)` | Marks the call as an emergency |

- **`db.py`**: SQLite at `/data/clinic.db` on a Docker volume. Tables: `appointments`, `intake`, `calls`. All rules are checked on the server, not just in the prompt: phone is 10 digits starting with 6–9 (+91 or a leading 0 is stripped), the slot must be a 15-minute slot inside clinic hours, not Sunday, not in the past, at most 60 days ahead, and free. A database index also blocks double-booking a slot. Errors go back to the assistant in plain words so it can explain them.
- **`main.py`**: FastAPI app with `/`, `/dashboard`, `/ws/call` and `/health`.
- **`/dashboard`**: today's counts (calls, bookings, urgent), upcoming appointments with intake notes, and recent calls (time, language, outcome, urgent reason) with urgent calls first.

## Safety and privacy

- **No medical advice.** The assistant never diagnoses, gives advice or names medicines. Only when asked does it say the doctor will advise at the appointment.
- **Emergencies.** Chest pain, breathing trouble, heavy bleeding, unconsciousness or an accident: it tells the patient to call 108 or go to the nearest hospital and calls `flag_urgent`, which marks the call urgent in the database straight away.
- **Read-back before booking.** Name, day and date, time, and the phone number digit by digit, then a clear yes before `book_appointment`.
- **Consent.** Symptom questions are asked only after the patient agrees, after booking. The call transcript is stored only when the patient consented to the intake note; otherwise the call log keeps just times, outcome, language and the urgent flag.
- **Minimal data.** Only name, phone, appointment, and (with consent) the intake note and transcript.
- **Booking safety.** Cancel, reschedule and save-intake only work on bookings made, or found by phone number, during the same call, so a caller cannot change a booking by guessing its ID.

## Real vs simulated in this prototype

**Real**
- Live voice conversation in Hindi, English and Hinglish through Gemini Live.
- Booking, finding, rescheduling and cancelling against a real SQLite database, with server-side checks.
- Consented intake notes, emergency flags and a call log, all shown on the dashboard.

**Simulated or not built yet**
- The patient calls from a **web page**, not a phone line.
- **No confirmation is sent** to the patient. There is no WhatsApp or SMS integration yet.
- **One demo clinic**, hard-coded in `db.py`, with seeded sample bookings.
- The phone number is **not verified** (no OTP); anyone who knows a number can find and change its bookings.
- The **dashboard has no login**. Do not expose it publicly with real patient data.
- **Language** on the dashboard is a rough guess from the patient's words (script and common Hindi words).

**What's next**
- WhatsApp / SMS confirmations and reminders.
- A real phone number (telephony integration) so patients can simply call.
- Staff login for the dashboard, and settings for clinic hours, fees and holidays.
- OTP check before changing a booking.
- More languages (Tamil, Telugu, Bengali, Marathi).

## Project layout

```
main.py              FastAPI app and routes
live.py              Gemini Live bridge, system instruction, call logging
tools.py             The 8 agent tools and their dispatcher
db.py                SQLite schema, seed data, booking rules, call log
templates/           index.html (patient), dashboard.html (staff)
reference/           Gemini Live bridge pattern this app's voice code was based on
Dockerfile, docker-compose.yml, .env.example, requirements.txt
```

## Built with

Built with [Claude Code](https://claude.com/claude-code) and [Wispr Flow](https://wisprflow.ai).
