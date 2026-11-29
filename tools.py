"""The voice agent's tools: Gemini function declarations and a dispatcher backed by db.py."""

import logging
from dataclasses import dataclass, field

from google.genai import types

import db

logger = logging.getLogger("hello_clinic.tools")


@dataclass
class CallState:
    """What one call has done; used for safety checks and the call log."""
    call_id: int
    known_booking_ids: set[int] = field(default_factory=set)  # booked or found in THIS call
    outcomes: set[str] = field(default_factory=set)
    urgent: bool = False
    intake_consent: bool = False  # patient agreed to share a symptom note; only then is the transcript kept


def _fn(name: str, description: str, properties: dict | None = None, required: list[str] | None = None):
    params = None
    if properties:
        params = types.Schema(type="OBJECT", properties=properties, required=required or list(properties))
    return types.FunctionDeclaration(name=name, description=description, parameters=params)


S = lambda desc: types.Schema(type="STRING", description=desc)          # noqa: E731
I = lambda desc: types.Schema(type="INTEGER", description=desc)         # noqa: E731

TOOLS = [types.Tool(function_declarations=[
    _fn("get_clinic_info", "Clinic name, doctor, opening hours, closed day, fee and today's date."),
    _fn("get_free_slots", "List free appointment times on one day.", {
        "date": S("Day in YYYY-MM-DD format."),
        "part_of_day": types.Schema(type="STRING", enum=["morning", "evening", "any"],
                                    description="morning = 10:00-14:00, evening = 17:00-20:00."),
    }),
    _fn("book_appointment",
        "Book an appointment. Call ONLY after reading back name, date, time and phone and the patient said yes.", {
            "name": S("Patient's name."),
            "phone": S("10-digit Indian mobile number, digits only."),
            "slot_start": S("Start time as 'YYYY-MM-DD HH:MM' (24-hour), taken from get_free_slots."),
        }),
    _fn("find_booking", "Find the patient's upcoming bookings by phone number.", {
        "phone": S("10-digit Indian mobile number, digits only."),
    }),
    _fn("reschedule_booking",
        "Move a booking to a new time. Call only after the patient confirmed the new date and time.", {
            "booking_id": I("booking_id from find_booking or book_appointment in this call."),
            "new_slot_start": S("New start time as 'YYYY-MM-DD HH:MM' (24-hour), from get_free_slots."),
        }),
    _fn("cancel_booking", "Cancel a booking. Call only after the patient clearly confirmed the cancellation.", {
        "booking_id": I("booking_id from find_booking or book_appointment in this call."),
    }),
    _fn("save_intake_summary",
        "Save a short note of the patient's problem for the doctor. ONLY if the patient agreed to share it.", {
            "booking_id": I("booking_id of the appointment."),
            "summary": S("One or two short sentences in English: the problem and since when. No advice."),
        }),
    _fn("flag_urgent", "Mark this call as an emergency for clinic staff.", {
        "reason": S("Short reason in English, e.g. 'chest pain'."),
    }),
])]


def _require_known(state: CallState, booking_id) -> None:
    """Only touch bookings this caller booked or looked up by their own phone number in this call."""
    try:
        bid = int(booking_id)
    except (TypeError, ValueError):
        raise db.BookingError("booking_id must be a number.")
    if bid not in state.known_booking_ids:
        raise db.BookingError("Unknown booking for this call. First ask for the phone number and call find_booking.")


def run_tool(name: str, args: dict, state: CallState) -> dict:
    """Run one tool call. Never raises; errors come back as {'ok': False, 'error': ...}."""
    try:
        if name == "get_clinic_info":
            result = db.clinic_info()
            state.outcomes.add("info")
        elif name == "get_free_slots":
            result = db.free_slots(args.get("date"), args.get("part_of_day", "any"))
            state.outcomes.add("info")
        elif name == "book_appointment":
            result = db.book(args.get("name"), args.get("phone"), args.get("slot_start"))
            state.known_booking_ids.add(result["booking_id"])
            state.outcomes.add("booked")
        elif name == "find_booking":
            result = db.find_by_phone(args.get("phone"))
            state.known_booking_ids.update(b["booking_id"] for b in result["bookings"])
            state.outcomes.add("info")
        elif name == "reschedule_booking":
            _require_known(state, args.get("booking_id"))
            result = db.reschedule(args.get("booking_id"), args.get("new_slot_start"))
            state.outcomes.add("rescheduled")
        elif name == "cancel_booking":
            _require_known(state, args.get("booking_id"))
            result = db.cancel(args.get("booking_id"))
            state.outcomes.add("cancelled")
        elif name == "save_intake_summary":
            _require_known(state, args.get("booking_id"))
            result = db.save_intake(args.get("booking_id"), args.get("summary"))
            state.intake_consent = True
        elif name == "flag_urgent":
            reason = str(args.get("reason") or "unspecified")
            db.mark_call_urgent(state.call_id, reason)
            state.urgent = True
            result = {"status": "flagged",
                      "say": "Tell the patient to call 108 now or go to the nearest hospital."}
        else:
            result = {"ok": False, "error": f"Unknown tool {name}."}
            logger.info("[Tool] %s %s -> %s", name, args, result)
            return result
        result = {"ok": True, **result}
    except db.BookingError as e:
        result = {"ok": False, "error": str(e)}
    except Exception:
        logger.exception("[Tool] %s crashed", name)
        result = {"ok": False, "error": "System problem. Apologise and say the clinic staff will call back."}
    logger.info("[Tool] %s %s -> %s", name, args, result)
    return result


def outcome(state: CallState, patient_spoke: bool) -> str:
    if state.urgent:
        return "urgent"
    for o in ("booked", "rescheduled", "cancelled", "info"):
        if o in state.outcomes:
            return o
    return "info" if patient_spoke else "dropped"
