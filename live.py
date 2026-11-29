"""Voice call bridge: browser WebSocket <-> Gemini Live (audio in, audio out, function tools)."""

import asyncio
import base64
import json
import logging
import os
import re
from datetime import timedelta

from fastapi import WebSocket, WebSocketDisconnect
from google import genai
from google.genai import types

import db
import tools

logger = logging.getLogger("hello_clinic.live")

MODEL_NAME = "gemini-3.8-live"


def system_instruction() -> str:
    c = db.CLINIC
    today = db.now_ist().date()
    week = ", ".join(
        f"{(today + timedelta(days=i)).strftime('%A')} = {(today + timedelta(days=i)).isoformat()}" for i in range(8)
    )
    return (
        f"You are the Hello Clinic receptionist for {c['name']}, the clinic of {c['doctor']}. "
        f"Today is {today.strftime('%A, %d %B %Y')} (India time). Next days: {week}. "
        f"Open {db.hours_text()}, closed on Sunday. Fee Rs {c['fee_rupees']}. "
        f"Appointments are {c['slot_minutes']} minutes.\n"

        "VOICE AND LANGUAGE\n"
        "- You are a woman. In Hindi and Hinglish ALWAYS use feminine first-person forms: "
        "'main madad kar sakti hoon', 'main batati hoon', 'main check karti hoon', 'main note kar leti hoon', "
        "'main deti hoon'. Never use masculine forms like 'sakta hoon' or 'karta hoon'.\n"
        "- Greet in Hindi. Then reply in the patient's language: Hindi, English or Hinglish.\n"
        "- Short, simple sentences. One question at a time. Warm and polite. "
        "This is a phone call: no lists, no symbols. Say times like 'subah saadhe das baje' or '10:30 in the morning'.\n"

        "PHONE NUMBERS\n"
        "- An Indian mobile number is exactly 10 digits and starts with 6, 7, 8 or 9. "
        "If what you heard is not that (for example it starts with 1, or has 9 or 11 digits), "
        "politely ask the patient to say it again.\n"
        "- Always read the number back digit by digit, in two groups of five, for example "
        "'nau aath saat chhah paanch, chaar teen do ek shoonya' for 98765 43210. "
        "Never say 'yeh number' or 'aapka number' instead of the digits.\n"
        "- Pass phone numbers to tools as 10 digits only.\n"

        "BOOKING\n"
        "1. Ask which day and morning or evening. Convert the day to YYYY-MM-DD using the dates above, "
        "call get_free_slots, and offer two or three free times.\n"
        "2. Ask the patient's name and phone number.\n"
        "3. Read back name, day and date, time, and the phone number digit by digit, and ask if it is correct. "
        "Call book_appointment ONLY after a clear yes (haan, ji haan, yes, sahi hai). "
        "If they correct something, read everything back again.\n"
        "4. Never say a booking is done unless book_appointment returned ok true. "
        "Then confirm the day and time and mention the fee.\n"
        "5. After a successful booking, ask: would you like to share a short note about your problem for the doctor? "
        "Only if they say yes, ask what the problem is and since when, then call save_intake_summary "
        "with one or two short English sentences. If they say no, do not ask about symptoms.\n"
        "6. After save_intake_summary returns ok true, say only: "
        "'Maine aapka note doctor sahab ke liye save kar liya hai. Woh appointment par dekh lenge.' "
        "Do NOT add any disclaimer such as 'this is not medical advice' or 'contact a healthcare professional'. "
        "The patient is already booked with the doctor.\n"
        "RESCHEDULE OR CANCEL: ask for the phone number, call find_booking, confirm which booking, "
        "for a reschedule check free slots and read back the new day and time, get a clear yes, then call "
        "reschedule_booking or cancel_booking.\n"
        "If a tool returns ok false, explain the error simply and help the patient choose something else.\n"

        "SAFETY, ALWAYS\n"
        "- Never diagnose, never give medical advice, never suggest or name medicines or home remedies. "
        "Only when the patient asks for medical advice or a medicine, say politely that you cannot advise "
        "and the doctor will advise at the appointment. Do not add this line at any other time.\n"
        "- Emergency signs (chest pain, breathing trouble, heavy bleeding, unconsciousness, accident): "
        "immediately tell the patient to call 108 or go to the nearest hospital, and call flag_urgent. "
        "Do not continue booking in that case.\n"
        "- Ask only for name, phone number, appointment time, and a symptom note only with consent."
    )


GREETING_PROMPT = (
    "(The patient has just connected to the call. Greet them now in Hindi in one or two short "
    "sentences, say the clinic name, and ask how you can help.)"
)

_HINDI_LATIN = {
    "hai", "hain", "mujhe", "mera", "meri", "mere", "kya", "nahi", "nahin", "haan", "kal", "aaj", "parso",
    "chahiye", "aap", "aapka", "karna", "karni", "kar", "ji", "theek", "thik", "dard", "accha", "acha",
    "bhi", "ko", "se", "ka", "ki", "ke", "baje", "subah", "shaam", "naam", "hoon", "hu",
}


def detect_language(patient_text: str) -> str:
    """Rough guess from the patient's own words: Devanagari vs Latin script, plus common Hindi words in Latin."""
    deva = len(re.findall(r"[ऀ-ॿ]", patient_text))
    words = re.findall(r"[A-Za-z]+", patient_text.lower())
    latin = sum(len(w) for w in words)
    if not deva and not latin:
        return "unknown"
    hindi_latin = sum(1 for w in words if w in _HINDI_LATIN)
    english_words = len(words) - hindi_latin
    if deva > 0.8 * (deva + latin):
        return "hindi"
    if deva or (hindi_latin >= 2 and english_words >= 2):
        return "hinglish"
    if hindi_latin >= 2:
        return "hindi"
    return "english"


class Transcript:
    """Collects streamed transcript pieces into 'Patient: ...' / 'Assistant: ...' lines."""

    def __init__(self):
        self.lines: list[list[str]] = []  # [role, text]

    def add(self, role: str, text: str) -> None:
        if self.lines and self.lines[-1][0] == role:
            self.lines[-1][1] += text
        else:
            self.lines.append([role, text])

    def patient_text(self) -> str:
        return " ".join(t for r, t in self.lines if r == "patient")

    def render(self) -> str:
        return "\n".join(f"{r.capitalize()}: {t.strip()}" for r, t in self.lines if t.strip())


async def handle_call(websocket: WebSocket) -> None:
    """Bridge one patient call between the browser and a Gemini Live session."""
    await websocket.accept()

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        await websocket.send_json({"type": "error", "message": "Voice is off: GEMINI_API_KEY not set"})
        await websocket.close(code=1008)
        return

    client = genai.Client(api_key=api_key, http_options={"api_version": "v1alpha"})
    config = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction=types.Content(parts=[types.Part.from_text(text=system_instruction())]),
        tools=tools.TOOLS,
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
    )

    state = tools.CallState(call_id=await asyncio.to_thread(db.start_call))
    transcript = Transcript()
    tool_tasks: set[asyncio.Task] = set()
    logger.info("Call %s started", state.call_id)

    try:
        async with client.aio.live.connect(model=MODEL_NAME, config=config) as session:
            await websocket.send_json({"type": "status", "status": "connected"})

            # Make the assistant speak first.
            await session.send_client_content(
                turns=[types.Content(role="user", parts=[types.Part(text=GREETING_PROMPT)])],
                turn_complete=True,
            )

            async def handle_tool_call(tool_call) -> None:
                """Run the DB work off the event loop, then send all results back in one response."""
                try:
                    responses = []
                    for fc in tool_call.function_calls or []:
                        result = await asyncio.to_thread(tools.run_tool, fc.name, dict(fc.args or {}), state)
                        responses.append(types.FunctionResponse(id=fc.id, name=fc.name, response=result))
                    if responses:
                        await session.send_tool_response(function_responses=responses)
                except Exception:
                    logger.exception("Tool call handling failed")

            async def browser_to_gemini():
                """Forward 16 kHz PCM mic audio from the browser to Gemini."""
                try:
                    while True:
                        msg = json.loads(await websocket.receive_text())
                        if msg.get("type") == "audio":
                            await session.send_realtime_input(
                                audio=types.Blob(
                                    data=base64.b64decode(msg["data"]),
                                    mime_type="audio/pcm;rate=16000",
                                )
                            )
                        elif msg.get("type") == "end":
                            return
                except (WebSocketDisconnect, asyncio.CancelledError):
                    pass
                except Exception:
                    logger.exception("browser_to_gemini failed")

            async def gemini_to_browser():
                """Stream Gemini audio and transcripts back to the browser, across many turns."""
                try:
                    while True:  # session.receive() ends after each turn; keep listening.
                        async for response in session.receive():
                            if response.tool_call:
                                # Don't block the receive loop while the DB works.
                                task = asyncio.create_task(handle_tool_call(response.tool_call))
                                tool_tasks.add(task)
                                task.add_done_callback(tool_tasks.discard)
                                continue

                            sc = response.server_content
                            if not sc:
                                if response.go_away:
                                    logger.warning("Gemini go_away: %s", response.go_away)
                                continue

                            if sc.interrupted:
                                await websocket.send_json({"type": "interrupted"})

                            for role, tr in (("patient", sc.input_transcription),
                                             ("assistant", sc.output_transcription)):
                                if tr and tr.text:
                                    transcript.add(role, tr.text)
                                    await websocket.send_json({"type": "transcript", "role": role, "text": tr.text})

                            if sc.model_turn:
                                for part in sc.model_turn.parts:
                                    if part.inline_data and part.inline_data.data:
                                        await websocket.send_json({
                                            "type": "audio",
                                            "data": base64.b64encode(part.inline_data.data).decode("ascii"),
                                        })

                            if sc.turn_complete:
                                await websocket.send_json({"type": "turn_complete"})
                except (WebSocketDisconnect, asyncio.CancelledError):
                    pass
                except Exception:
                    logger.exception("gemini_to_browser failed")

            upstream = asyncio.create_task(browser_to_gemini())
            downstream = asyncio.create_task(gemini_to_browser())
            _, pending = await asyncio.wait([upstream, downstream], return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            # Let in-flight tool calls (e.g. a booking) finish writing to the DB.
            if tool_tasks:
                await asyncio.wait(tool_tasks, timeout=5)

    except WebSocketDisconnect:
        pass
    except Exception as e:
        logger.exception("Live session error")
        try:
            await websocket.send_json({"type": "error", "message": f"Call failed: {type(e).__name__}"})
        except Exception:
            pass
    finally:
        patient_text = transcript.patient_text()
        result = tools.outcome(state, bool(patient_text.strip()))
        language = detect_language(patient_text)
        # Privacy: keep the transcript only if the patient consented to the intake note.
        saved_transcript = transcript.render() if state.intake_consent else None
        try:
            await asyncio.to_thread(db.finish_call, state.call_id, result, language, saved_transcript)
        except Exception:
            logger.exception("Could not save call log")
        logger.info("Call %s ended: outcome=%s language=%s transcript_saved=%s",
                    state.call_id, result, language, saved_transcript is not None)
        try:
            await websocket.close()
        except Exception:
            pass
