"""Strictly typed Pydantic schemas and CarePlus Clinic booking tools (IST / INR)."""

from __future__ import annotations

import json
import re
import uuid
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.models import Booking, Service, Slot

IST = ZoneInfo("Asia/Kolkata")
FAQ_PATH = Path(__file__).resolve().parent.parent / "data" / "faq.json"


def ist_today() -> date:
    """Return current calendar date in Asia/Kolkata (IST)."""
    return datetime.now(IST).date()


def format_inr(amount: int | float) -> str:
    """Format an INR amount with rupee symbol and Indian/standard grouping."""
    val = int(round(float(amount)))
    return f"₹{val:,}"


def format_time_ist(time_24: str) -> str:
    """Format HH:MM 24-hour string into '9:00 AM IST'."""
    dt = datetime.strptime(time_24.strip(), "%H:%M")
    hour = dt.strftime("%I").lstrip("0") or "12"
    return f"{hour}:{dt.strftime('%M %p')} IST"


def format_slot_label(slot_date: date, time_24: str) -> str:
    """Format date + time for compact UI slot pills (e.g., '30 Dec, 9:00 AM IST')."""
    day_num = str(slot_date.day)
    month_abbr = slot_date.strftime("%b")
    return f"{day_num} {month_abbr}, {format_time_ist(time_24)}"


def _normalize_phone_key(phone: str) -> str:
    digits = re.sub(r"\D", "", phone)
    return digits[-10:] if len(digits) >= 10 else digits


class CheckSlotsInput(BaseModel):
    """Input schema for check_slots."""

    model_config = ConfigDict(extra="forbid")

    date: str = Field(..., description="Appointment date in YYYY-MM-DD format (IST).")
    service: str = Field(..., min_length=2, max_length=120, description="Consultation name.")

    @field_validator("date")
    @classmethod
    def validate_iso_date(cls, value: str) -> str:
        cleaned = value.strip()
        try:
            date.fromisoformat(cleaned)
        except ValueError as exc:
            raise ValueError("date must be an exact YYYY-MM-DD calendar date") from exc
        return cleaned


class BookSlotInput(BaseModel):
    """Input schema for book_slot."""

    model_config = ConfigDict(extra="forbid")

    slot_id: int = Field(..., gt=0, description="Exact integer slot_id returned by check_slots.")
    name: str = Field(..., min_length=2, max_length=120, description="Patient full name.")
    phone: str = Field(
        ...,
        min_length=7,
        max_length=32,
        description="Patient phone number (e.g. +91 98765 43210).",
    )
    user_confirmed: bool = Field(
        ...,
        description="Must be True ONLY after the caller explicitly confirmed the read-back.",
    )

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        cleaned = " ".join(value.strip().split())
        if len(cleaned) < 2:
            raise ValueError("name must contain at least 2 characters")
        return cleaned

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        digits = re.sub(r"\D", "", value)
        if len(digits) < 7:
            raise ValueError("phone must contain at least 7 digits")
        return value.strip()


class RescheduleInput(BaseModel):
    """Input schema for reschedule."""

    model_config = ConfigDict(extra="forbid")

    booking_id: str = Field(..., min_length=3, max_length=32, description="Existing booking ID.")
    new_slot_id: int = Field(..., gt=0, description="New available slot_id.")
    user_confirmed: bool = Field(
        ...,
        description="Must be True ONLY after the caller explicitly confirmed the reschedule read-back.",
    )


class CancelInput(BaseModel):
    """Input schema for cancel."""

    model_config = ConfigDict(extra="forbid")

    booking_id: str = Field(..., min_length=3, max_length=32, description="Booking ID to cancel.")
    user_confirmed: bool = Field(
        ...,
        description="Must be True ONLY after the caller explicitly confirmed the cancellation read-back.",
    )


class GetBusinessInfoInput(BaseModel):
    """Input schema for get_business_info."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(..., min_length=2, max_length=300, description="Caller FAQ question.")


class LookupBookingsInput(BaseModel):
    """Input schema for lookup_bookings."""

    model_config = ConfigDict(extra="forbid")

    phone: str = Field(
        ...,
        min_length=7,
        max_length=32,
        description="Patient phone number (e.g. +91 98765 43210 or 9876543210).",
    )

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        digits = re.sub(r"\D", "", value)
        if len(digits) < 7:
            raise ValueError("phone must contain at least 7 digits")
        return value.strip()


@lru_cache
def load_faq_data() -> dict[str, Any]:
    """Load clinic FAQ JSON from disk."""
    with FAQ_PATH.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def _format_slot(slot: Slot) -> dict[str, Any]:
    return {
        "slot_id": slot.id,
        "date": slot.slot_date.isoformat(),
        "time": slot.start_time,
        "time_ist": format_time_ist(slot.start_time),
        "service": slot.service.name,
        "duration_minutes": slot.service.duration_minutes,
        "price_inr": int(slot.service.price_inr),
        "price_display": format_inr(slot.service.price_inr),
        "staff": slot.staff.name,
        "doctor": slot.staff.name,
        "languages": slot.staff.languages,
    }


async def get_welcome_catalog(
    session: AsyncSession,
    limit_per_service: int = 5,
    from_date: date | None = None,
) -> dict[str, Any]:
    """Query services, assigned doctors (with languages), and next free IST slots."""
    start_day = from_date or ist_today()
    services = (await session.execute(select(Service).order_by(Service.id.asc()))).scalars().all()

    catalog_services: list[dict[str, Any]] = []
    for svc in services:
        free_stmt = (
            select(Slot)
            .options(selectinload(Slot.staff))
            .where(
                Slot.service_id == svc.id,
                Slot.slot_date >= start_day,
                Slot.is_booked.is_(False),
            )
            .order_by(Slot.slot_date.asc(), Slot.start_time.asc(), Slot.id.asc())
            .limit(limit_per_service)
        )
        free_slots = (await session.execute(free_stmt)).scalars().all()

        doctor_name = ""
        doctor_role = ""
        doctor_languages = ""
        if free_slots:
            doctor_name = free_slots[0].staff.name
            doctor_role = free_slots[0].staff.role
            doctor_languages = free_slots[0].staff.languages
        else:
            any_slot = (
                await session.execute(
                    select(Slot)
                    .options(selectinload(Slot.staff))
                    .where(Slot.service_id == svc.id)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if any_slot is not None:
                doctor_name = any_slot.staff.name
                doctor_role = any_slot.staff.role
                doctor_languages = any_slot.staff.languages

        catalog_services.append(
            {
                "service_id": svc.id,
                "name": svc.name,
                "duration_minutes": svc.duration_minutes,
                "price_inr": int(svc.price_inr),
                "price_display": format_inr(svc.price_inr),
                "description": svc.description,
                "doctor": doctor_name,
                "doctor_role": doctor_role,
                "languages": doctor_languages,
                "free_slots": [
                    {
                        "slot_id": sl.id,
                        "date": sl.slot_date.isoformat(),
                        "time": sl.start_time,
                        "time_ist": format_time_ist(sl.start_time),
                        "label": format_slot_label(sl.slot_date, sl.start_time),
                    }
                    for sl in free_slots
                ],
            }
        )

    return {
        "clinic": "CarePlus Clinic",
        "location": "Kollam, Kerala",
        "timezone": "IST",
        "greeting": (
            "Welcome to CarePlus Clinic! Here are our available consultations, "
            "doctors, and upcoming free slots:"
        ),
        "policy_note": "Pay at clinic (UPI/Card/Cash) • Free reschedule up to 2 hours before",
        "services": catalog_services,
    }


async def check_slots(session: AsyncSession, date: str, service: str) -> dict[str, Any]:
    """Return available IST slots for a given YYYY-MM-DD date and consultation name."""
    payload = CheckSlotsInput(date=date, service=service)
    target_date = globals()["date"].fromisoformat(payload.date)

    services = (await session.execute(select(Service).order_by(Service.name.asc()))).scalars().all()
    query_norm = payload.service.strip().lower()

    matched_service: Service | None = None
    for svc in services:
        if svc.name.lower() == query_norm:
            matched_service = svc
            break
    if matched_service is None:
        for svc in services:
            if query_norm in svc.name.lower() or svc.name.lower() in query_norm:
                matched_service = svc
                break

    if matched_service is None:
        return {
            "ok": False,
            "error": "SERVICE_NOT_FOUND",
            "message": f"Consultation '{payload.service}' was not found.",
            "available_services": [s.name for s in services],
        }

    stmt = (
        select(Slot)
        .options(selectinload(Slot.staff), selectinload(Slot.service))
        .where(
            Slot.slot_date == target_date,
            Slot.service_id == matched_service.id,
            Slot.is_booked.is_(False),
        )
        .order_by(Slot.start_time.asc(), Slot.id.asc())
    )
    slots = (await session.execute(stmt)).scalars().all()

    return {
        "ok": True,
        "date": target_date.isoformat(),
        "timezone": "IST",
        "service": matched_service.name,
        "price_inr": int(matched_service.price_inr),
        "price_display": format_inr(matched_service.price_inr),
        "available_slots": [_format_slot(slot) for slot in slots],
    }


async def book_slot(
    session: AsyncSession,
    slot_id: int,
    name: str,
    phone: str,
    user_confirmed: bool,
) -> dict[str, Any]:
    """Book a slot after verifying HITL confirmation and acquiring a DB row lock."""
    payload = BookSlotInput(
        slot_id=slot_id,
        name=name,
        phone=phone,
        user_confirmed=user_confirmed,
    )

    if payload.user_confirmed is not True:
        return {
            "ok": False,
            "error": "CONFIRMATION_REQUIRED",
            "message": (
                "Booking rejected: user_confirmed must be True after reading back "
                "the patient's name, date, time (IST), and consultation and receiving explicit confirmation."
            ),
        }

    dialect_name = session.bind.dialect.name if session.bind is not None else "sqlite"

    try:
        stmt = (
            select(Slot)
            .options(selectinload(Slot.staff), selectinload(Slot.service))
            .where(Slot.id == payload.slot_id)
        )
        if dialect_name == "postgresql":
            stmt = stmt.with_for_update()

        slot = (await session.execute(stmt)).scalar_one_or_none()
        if slot is None:
            await session.rollback()
            return {
                "ok": False,
                "error": "SLOT_NOT_FOUND",
                "message": f"Slot {payload.slot_id} does not exist.",
            }

        if slot.is_booked:
            await session.rollback()
            return {
                "ok": False,
                "error": "SLOT_ALREADY_BOOKED",
                "message": f"Slot {payload.slot_id} is already booked.",
            }

        existing_active = (
            await session.execute(
                select(Booking.id).where(
                    Booking.slot_id == slot.id,
                    Booking.status == "confirmed",
                )
            )
        ).scalar_one_or_none()
        if existing_active is not None:
            slot.is_booked = True
            await session.commit()
            return {
                "ok": False,
                "error": "SLOT_ALREADY_BOOKED",
                "message": f"Slot {payload.slot_id} is already booked.",
            }

        booking_code = f"BK-{uuid.uuid4().hex[:6].upper()}"
        booking = Booking(
            booking_id=booking_code,
            slot_id=slot.id,
            customer_name=payload.name,
            customer_phone=payload.phone,
            status="confirmed",
        )
        slot.is_booked = True
        session.add(booking)
        await session.commit()

        return {
            "ok": True,
            "booking_id": booking.booking_id,
            "status": booking.status,
            "name": booking.customer_name,
            "phone": booking.customer_phone,
            "clinic_location": "CarePlus Clinic, Kollam, Kerala",
            "slot": _format_slot(slot),
        }
    except IntegrityError:
        await session.rollback()
        return {
            "ok": False,
            "error": "SLOT_ALREADY_BOOKED",
            "message": f"Slot {payload.slot_id} was just booked by another patient.",
        }


async def reschedule(
    session: AsyncSession,
    booking_id: str,
    new_slot_id: int,
    user_confirmed: bool,
) -> dict[str, Any]:
    """Move an existing confirmed booking to a new open slot after explicit confirmation."""
    payload = RescheduleInput(
        booking_id=booking_id,
        new_slot_id=new_slot_id,
        user_confirmed=user_confirmed,
    )
    if payload.user_confirmed is not True:
        return {
            "ok": False,
            "error": "CONFIRMATION_REQUIRED",
            "message": (
                "Reschedule rejected: user_confirmed must be True after reading back "
                "the booking ID, new date, new time (IST), and consultation and receiving explicit yes."
            ),
        }

    normalized_id = payload.booking_id.strip().upper()
    dialect_name = session.bind.dialect.name if session.bind is not None else "sqlite"

    try:
        booking_stmt = select(Booking).where(Booking.booking_id == normalized_id)
        if dialect_name == "postgresql":
            booking_stmt = booking_stmt.with_for_update()

        booking = (await session.execute(booking_stmt)).scalar_one_or_none()
        if booking is None or booking.status != "confirmed":
            await session.rollback()
            return {
                "ok": False,
                "error": "BOOKING_NOT_FOUND",
                "message": f"Active booking '{normalized_id}' was not found.",
            }

        if booking.slot_id == payload.new_slot_id:
            await session.rollback()
            return {
                "ok": False,
                "error": "SAME_SLOT",
                "message": "The requested new slot is already assigned to this booking.",
            }

        slot_ids = sorted([booking.slot_id, payload.new_slot_id])
        slot_stmt = (
            select(Slot)
            .options(selectinload(Slot.staff), selectinload(Slot.service))
            .where(Slot.id.in_(slot_ids))
            .order_by(Slot.id.asc())
        )
        if dialect_name == "postgresql":
            slot_stmt = slot_stmt.with_for_update()

        slots_by_id = {s.id: s for s in (await session.execute(slot_stmt)).scalars().all()}
        old_slot = slots_by_id.get(booking.slot_id)
        new_slot = slots_by_id.get(payload.new_slot_id)

        if new_slot is None:
            await session.rollback()
            return {
                "ok": False,
                "error": "SLOT_NOT_FOUND",
                "message": f"New slot {payload.new_slot_id} does not exist.",
            }

        if new_slot.is_booked:
            await session.rollback()
            return {
                "ok": False,
                "error": "SLOT_ALREADY_BOOKED",
                "message": f"New slot {payload.new_slot_id} is already booked.",
            }

        if old_slot is not None:
            old_slot.is_booked = False
        new_slot.is_booked = True
        booking.slot_id = new_slot.id
        await session.commit()

        return {
            "ok": True,
            "booking_id": booking.booking_id,
            "status": booking.status,
            "name": booking.customer_name,
            "new_slot": _format_slot(new_slot),
        }
    except IntegrityError:
        await session.rollback()
        return {
            "ok": False,
            "error": "SLOT_ALREADY_BOOKED",
            "message": f"New slot {payload.new_slot_id} is no longer available.",
        }


async def cancel(
    session: AsyncSession,
    booking_id: str,
    user_confirmed: bool,
) -> dict[str, Any]:
    """Cancel an existing confirmed booking after explicit confirmation and free its slot."""
    payload = CancelInput(booking_id=booking_id, user_confirmed=user_confirmed)
    if payload.user_confirmed is not True:
        return {
            "ok": False,
            "error": "CONFIRMATION_REQUIRED",
            "message": (
                "Cancellation rejected: user_confirmed must be True after reading back "
                "the booking ID and appointment details and receiving explicit yes."
            ),
        }

    normalized_id = payload.booking_id.strip().upper()
    dialect_name = session.bind.dialect.name if session.bind is not None else "sqlite"

    booking_stmt = select(Booking).where(Booking.booking_id == normalized_id)
    if dialect_name == "postgresql":
        booking_stmt = booking_stmt.with_for_update()

    booking = (await session.execute(booking_stmt)).scalar_one_or_none()
    if booking is None:
        return {
            "ok": False,
            "error": "BOOKING_NOT_FOUND",
            "message": f"Booking '{normalized_id}' was not found.",
        }
    if booking.status == "cancelled":
        return {
            "ok": False,
            "error": "ALREADY_CANCELLED",
            "message": f"Booking '{normalized_id}' is already cancelled.",
        }

    slot_stmt = select(Slot).where(Slot.id == booking.slot_id)
    if dialect_name == "postgresql":
        slot_stmt = slot_stmt.with_for_update()
    slot = (await session.execute(slot_stmt)).scalar_one_or_none()

    booking.status = "cancelled"
    if slot is not None:
        slot.is_booked = False

    await session.commit()
    return {
        "ok": True,
        "booking_id": booking.booking_id,
        "status": "cancelled",
        "freed_slot_id": booking.slot_id,
    }


async def lookup_bookings(
    session: AsyncSession,
    phone: str,
    from_date: date | None = None,
) -> dict[str, Any]:
    """Look up upcoming confirmed bookings for a patient phone number."""
    payload = LookupBookingsInput(phone=phone)
    target_key = _normalize_phone_key(payload.phone)
    today_ist = from_date or ist_today()

    stmt = (
        select(Booking)
        .join(Slot, Booking.slot_id == Slot.id)
        .options(selectinload(Booking.slot).selectinload(Slot.service))
        .options(selectinload(Booking.slot).selectinload(Slot.staff))
        .where(
            Booking.status == "confirmed",
            Slot.slot_date >= today_ist,
        )
        .order_by(Slot.slot_date.asc(), Slot.start_time.asc())
    )
    rows = (await session.execute(stmt)).scalars().all()

    matched: list[dict[str, Any]] = []
    for bk in rows:
        if _normalize_phone_key(bk.customer_phone) == target_key:
            matched.append(
                {
                    "booking_id": bk.booking_id,
                    "customer_name": bk.customer_name,
                    "customer_phone": bk.customer_phone,
                    "status": bk.status,
                    "slot": _format_slot(bk.slot),
                }
            )

    return {
        "ok": True,
        "phone": payload.phone,
        "count": len(matched),
        "bookings": matched,
    }


def get_business_info(question: str) -> dict[str, Any]:
    """Answer CarePlus Clinic FAQ questions from app/data/faq.json."""
    payload = GetBusinessInfoInput(question=question)
    data = load_faq_data()
    tokens = set(re.findall(r"[a-z0-9]+", payload.question.lower()))

    scored: list[tuple[int, dict[str, Any]]] = []
    for entry in data.get("faqs", []):
        keywords = {kw.lower() for kw in entry.get("keywords", [])}
        q_tokens = set(re.findall(r"[a-z0-9]+", entry.get("question", "").lower()))
        score = len(tokens & keywords) * 3 + len(tokens & q_tokens)
        if score > 0:
            scored.append((score, entry))

    scored.sort(key=lambda item: item[0], reverse=True)
    matches = [
        {"question": item["question"], "answer": item["answer"]}
        for _, item in scored[:3]
    ]

    return {
        "ok": True,
        "clinic": data.get("clinic", {}),
        "matches": matches,
    }


OPENAI_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "check_slots",
            "description": (
                "Check available appointment slots for CarePlus Clinic (IST) on an exact "
                "YYYY-MM-DD date and consultation name."
            ),
            "parameters": CheckSlotsInput.model_json_schema(),
        },
    },
    {
        "type": "function",
        "function": {
            "name": "book_slot",
            "description": (
                "Book an available slot. ONLY call with user_confirmed=true after reading back "
                "patient name, date, time (IST), doctor, and consultation and hearing an explicit yes."
            ),
            "parameters": BookSlotInput.model_json_schema(),
        },
    },
    {
        "type": "function",
        "function": {
            "name": "reschedule",
            "description": (
                "Move an existing confirmed booking to a new available slot_id. "
                "ONLY call with user_confirmed=true after reading back the booking ID and new slot details."
            ),
            "parameters": RescheduleInput.model_json_schema(),
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel",
            "description": (
                "Cancel an existing confirmed booking by its booking_id. "
                "ONLY call with user_confirmed=true after reading back the booking details and hearing yes."
            ),
            "parameters": CancelInput.model_json_schema(),
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lookup_bookings",
            "description": (
                "Look up upcoming confirmed bookings using the patient's phone number "
                "(e.g. +91 98765 43210) so they can view, reschedule, or cancel without a booking ID."
            ),
            "parameters": LookupBookingsInput.model_json_schema(),
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_business_info",
            "description": "Look up CarePlus Clinic hours, Kollam address, INR pricing, doctor languages, payment/reschedule policies, and emergency info.",
            "parameters": GetBusinessInfoInput.model_json_schema(),
        },
    },
]


async def execute_tool(
    name: str,
    arguments: dict[str, Any],
    session: AsyncSession,
) -> dict[str, Any]:
    """Validate arguments via Pydantic and execute one of the allowed clinic tools."""
    try:
        if name == "check_slots":
            return await check_slots(session=session, **arguments)
        if name == "book_slot":
            return await book_slot(session=session, **arguments)
        if name == "reschedule":
            return await reschedule(session=session, **arguments)
        if name == "cancel":
            return await cancel(session=session, **arguments)
        if name == "lookup_bookings":
            return await lookup_bookings(session=session, **arguments)
        if name == "get_business_info":
            return get_business_info(**arguments)
        return {
            "ok": False,
            "error": "UNKNOWN_TOOL",
            "message": f"Unknown tool '{name}'.",
        }
    except (ValidationError, TypeError) as exc:
        return {
            "ok": False,
            "error": "VALIDATION_ERROR",
            "message": str(exc),
        }
