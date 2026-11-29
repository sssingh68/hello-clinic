"""Voice call bridge: browser WebSocket <-> Gemini Live (audio in, audio out)."""

import asyncio
import base64
import json
import logging
import os

from fastapi import WebSocket, WebSocketDisconnect
from google import genai
from google.genai import types

import db

logger = logging.getLogger("hello_clinic.live")

MODEL_NAME = "gemini-3.8-live"


def system_instruction() -> str:
    c = db.CLINIC
    hours = " and ".join(f"{a} to {b}" for a, b in c["hours"])
    today = db.now_ist().strftime("%A, %d %B %Y")
    return (
        f"You are the Hello Clinic receptionist for {c['name']}, the clinic of {c['doctor']}. "
        f"Today is {today} (India time). The clinic is open {hours}, closed on Sunday. "
        f"Consultation fee is Rs {c['fee_rupees']}. Appointments are {c['slot_minutes']} minutes long.\n"
        "Language: greet the patient in Hindi. After that, reply in the language the patient uses: "
        "Hindi, English or Hinglish. Use short, simple sentences, one question at a time. "
        "Be warm and polite; this is a phone call, so never use lists or symbols.\n"
        "You help patients book, reschedule or cancel appointments, answer questions about the clinic, "
        "and, only if the patient agrees, note a short description of their problem for the doctor.\n"
        "Safety rules, always:\n"
        "- Never diagnose, never give medical advice, never suggest or name medicines. "
        "If asked, say politely that the doctor will advise at the appointment.\n"
        "- Emergency signs (chest pain, breathing trouble, heavy bleeding, unconsciousness, accident): "
        "immediately tell the patient to call 108 or go to the nearest hospital. Do not try to book.\n"
        "- Before any booking, read back the name, date, time and phone number and get a clear yes.\n"
        "- Ask only for name, phone number, preferred time, and (with consent) a short symptom note.\n"
        # TEMPORARY until Step 3 adds tools:
        "The booking system is not connected yet. You cannot see free slots or save bookings. "
        "If the patient wants to book, change or cancel, collect the details, read them back, "
        "and say the clinic staff will call them back to confirm. Never claim a booking is done."
    )


GREETING_PROMPT = (
    "(The patient has just connected to the call. Greet them now in Hindi in one or two short "
    "sentences, say the clinic name, and ask how you can help.)"
)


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
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
    )

    try:
        async with client.aio.live.connect(model=MODEL_NAME, config=config) as session:
            logger.info("Gemini Live session connected")
            await websocket.send_json({"type": "status", "status": "connected"})

            # Make the assistant speak first.
            await session.send_client_content(
                turns=[types.Content(role="user", parts=[types.Part(text=GREETING_PROMPT)])],
                turn_complete=True,
            )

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
                            sc = response.server_content
                            if not sc:
                                if response.go_away:
                                    logger.warning("Gemini go_away: %s", response.go_away)
                                continue

                            if sc.interrupted:
                                await websocket.send_json({"type": "interrupted"})

                            if sc.input_transcription and sc.input_transcription.text:
                                await websocket.send_json(
                                    {"type": "transcript", "role": "patient", "text": sc.input_transcription.text}
                                )
                            if sc.output_transcription and sc.output_transcription.text:
                                await websocket.send_json(
                                    {"type": "transcript", "role": "assistant", "text": sc.output_transcription.text}
                                )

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

    except WebSocketDisconnect:
        pass
    except Exception as e:
        logger.exception("Live session error")
        try:
            await websocket.send_json({"type": "error", "message": f"Call failed: {type(e).__name__}"})
        except Exception:
            pass
    finally:
        try:
            await websocket.close()
        except Exception:
            pass
        logger.info("Call ended")
