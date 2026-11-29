# Hello Clinic: project rules

## What it is
Hello Clinic is a voice-first receptionist for small clinics in India. Patients speak Hindi, English or Hinglish. It books, reschedules and cancels appointments, collects a short symptom note for the doctor (with consent), and flags emergencies. It never gives medical advice. Built for the Scaler x Wispr Flow "Build for Bharat" hackathon, Healthcare theme.

## Stack
- Python FastAPI, one service. Gemini Live API (model gemini-3.8-live, audio responses) for the voice call, reusing the pattern in reference/live.py and reference/employee.html (WebSocket bridge, 16 kHz mic in, 24 kHz audio out, multi-turn receive loop with while True).
- SQLite at /data/clinic.db (a Docker volume). No cloud database.
- Plain HTML/JS pages: / (patient call screen, mobile-first) and /dashboard (clinic staff, English).

## Hard requirements (the hackathon checks these)
- `docker compose up` must build and start the app on http://localhost:8000 with no extra steps.
- The app must start and show its main screen even with no .env file and no API key. If GEMINI_API_KEY is missing, the call button shows "Voice is off: GEMINI_API_KEY not set" instead of crashing.
- Provide .env.example with placeholder values. Never commit .env or real keys.
- README lists every environment variable and how to run.

## Agent tools (the only actions the voice agent can take)
get_clinic_info, get_free_slots(date, part_of_day), book_appointment(name, phone, slot_start), find_booking(phone), reschedule_booking(booking_id, new_slot_start), cancel_booking(booking_id), save_intake_summary(booking_id, summary), flag_urgent(reason).

## Safety rules
- Never diagnose, give medical advice or suggest medicines.
- Emergencies (chest pain, breathing trouble, heavy bleeding, unconsciousness, accident): tell the patient to call 108 or go to the nearest hospital, and call flag_urgent.
- Read back name, date, time and phone number and get a clear yes before booking.
- Store only name, phone, appointment and intake summary, and intake only with consent. The call transcript is stored only when the patient consented to intake; otherwise the call log keeps just times, outcome, language and the urgent flag.

## Sample data
Sharma Dental Clinic. Dr. Anita Sharma. Open 10:00-14:00 and 17:00-20:00, closed Sunday. Fee Rs 300. 15-minute slots. Seed a few bookings for today and tomorrow on first start.

## How to work
One small step at a time. Explain each change briefly. Use PowerShell syntax on Windows. Docker is not available on this laptop, so don't try to run docker locally; docker compose will be tested in GitHub Codespaces. For local testing, run the app with uvicorn. Suggest a git commit message after each working step.
