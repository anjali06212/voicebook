"""Unit tests for CarePlus Clinic tools, confirmation guards, lookup, and race-condition safety."""

from __future__ import annotations

import asyncio

from sqlalchemy import func, select

from app.agent.tools import (
    book_slot,
    cancel,
    check_slots,
    execute_tool,
    get_business_info,
    get_welcome_catalog,
    lookup_bookings,
    reschedule,
)
from app.db.models import Booking


async def test_check_slots_and_service_not_found(db_session, open_day_str: str):
    res = await check_slots(db_session, date=open_day_str, service="General Consultation")
    assert res["ok"] is True
    assert res["service"] == "General Consultation"
    assert res["price_display"] == "₹500"
    assert res["timezone"] == "IST"
    assert len(res["available_slots"]) > 0
    first = res["available_slots"][0]
    assert {"slot_id", "date", "time", "time_ist", "service", "doctor", "price_display"}.issubset(
        first.keys()
    )
    assert first["time_ist"].endswith("IST")

    missing = await check_slots(db_session, date=open_day_str, service="Astrology Reading")
    assert missing["ok"] is False
    assert missing["error"] == "SERVICE_NOT_FOUND"
    assert "General Consultation" in missing["available_services"]


async def test_check_slots_rejects_ambiguous_date(db_session):
    res = await execute_tool(
        "check_slots",
        {"date": "next Friday", "service": "General Consultation"},
        db_session,
    )
    assert res["ok"] is False
    assert res["error"] == "VALIDATION_ERROR"


async def test_book_slot_hitl_guard_requires_confirmation(db_session, open_day_str: str):
    slots_res = await check_slots(db_session, date=open_day_str, service="Dermatology Consultation")
    slot_id = slots_res["available_slots"][0]["slot_id"]

    rejected = await book_slot(
        db_session,
        slot_id=slot_id,
        name="Sneha Menon",
        phone="+91 98765 43211",
        user_confirmed=False,
    )
    assert rejected["ok"] is False
    assert rejected["error"] == "CONFIRMATION_REQUIRED"

    confirmed = await book_slot(
        db_session,
        slot_id=slot_id,
        name="Sneha Menon",
        phone="+91 98765 43211",
        user_confirmed=True,
    )
    assert confirmed["ok"] is True
    assert confirmed["booking_id"].startswith("BK-")
    assert confirmed["slot"]["slot_id"] == slot_id
    assert confirmed["slot"]["price_display"] == "₹700"


async def test_double_booking_race_condition_only_one_succeeds(
    session_factory, open_day_str: str
):
    async with session_factory() as s0:
        slots_res = await check_slots(s0, date=open_day_str, service="Cardiology Consultation")
        target_slot_id = slots_res["available_slots"][0]["slot_id"]

    async def attempt_book(name: str, phone: str):
        async with session_factory() as session:
            return await book_slot(
                session,
                slot_id=target_slot_id,
                name=name,
                phone=phone,
                user_confirmed=True,
            )

    r1, r2 = await asyncio.gather(
        attempt_book("Patient One", "+91 98765 43201"),
        attempt_book("Patient Two", "+91 98765 43202"),
    )

    outcomes = [r1, r2]
    successes = [r for r in outcomes if r["ok"] is True]
    failures = [r for r in outcomes if r["ok"] is False]

    assert len(successes) == 1
    assert len(failures) == 1
    assert failures[0]["error"] == "SLOT_ALREADY_BOOKED"

    async with session_factory() as verify_session:
        count = (
            await verify_session.execute(
                select(func.count(Booking.id)).where(
                    Booking.slot_id == target_slot_id,
                    Booking.status == "confirmed",
                )
            )
        ).scalar_one()
        assert count == 1


async def test_reschedule_and_cancel_require_confirmation_and_free_slot(
    db_session, open_day_str: str
):
    slots_res = await check_slots(db_session, date=open_day_str, service="Routine Health Checkup")
    slot_a = slots_res["available_slots"][0]["slot_id"]
    slot_b = slots_res["available_slots"][1]["slot_id"]

    booked = await book_slot(
        db_session,
        slot_id=slot_a,
        name="Vikram Pillai",
        phone="+91 98765 43277",
        user_confirmed=True,
    )
    assert booked["ok"] is True
    booking_id = booked["booking_id"]

    # Reschedule without user_confirmed=True must be rejected
    rejected_move = await reschedule(
        db_session,
        booking_id=booking_id,
        new_slot_id=slot_b,
        user_confirmed=False,
    )
    assert rejected_move["ok"] is False
    assert rejected_move["error"] == "CONFIRMATION_REQUIRED"

    moved = await reschedule(
        db_session,
        booking_id=booking_id,
        new_slot_id=slot_b,
        user_confirmed=True,
    )
    assert moved["ok"] is True
    assert moved["new_slot"]["slot_id"] == slot_b

    after_move = await check_slots(db_session, date=open_day_str, service="Routine Health Checkup")
    open_ids = {s["slot_id"] for s in after_move["available_slots"]}
    assert slot_a in open_ids
    assert slot_b not in open_ids

    # Cancel without user_confirmed=True must be rejected
    rejected_cancel = await cancel(db_session, booking_id=booking_id, user_confirmed=False)
    assert rejected_cancel["ok"] is False
    assert rejected_cancel["error"] == "CONFIRMATION_REQUIRED"

    cancelled = await cancel(db_session, booking_id=booking_id, user_confirmed=True)
    assert cancelled["ok"] is True
    assert cancelled["status"] == "cancelled"

    rebooked = await book_slot(
        db_session,
        slot_id=slot_b,
        name="Ananya Das",
        phone="+91 98765 43288",
        user_confirmed=True,
    )
    assert rebooked["ok"] is True


async def test_lookup_bookings_by_indian_phone(db_session):
    res = await lookup_bookings(db_session, phone="9876543210")
    assert res["ok"] is True
    assert res["count"] >= 1
    booking_ids = {b["booking_id"] for b in res["bookings"]}
    assert "BK-1001" in booking_ids


async def test_get_welcome_catalog(db_session):
    catalog = await get_welcome_catalog(db_session, limit_per_service=4)
    assert catalog["clinic"] == "CarePlus Clinic"
    assert len(catalog["services"]) == 5
    names = {s["name"] for s in catalog["services"]}
    assert "General Consultation" in names
    assert "Cardiology Consultation" in names
    for svc in catalog["services"]:
        assert svc["price_display"].startswith("₹")
        assert svc["doctor"]
        assert svc["languages"]
        assert 1 <= len(svc["free_slots"]) <= 4


def test_get_business_info_faq():
    res = get_business_info("What are your opening hours, UPI payment, and emergency number?")
    assert res["ok"] is True
    assert res["clinic"]["name"] == "CarePlus Clinic"
    assert res["clinic"]["address"] == "Kollam, Kerala"
    assert len(res["matches"]) >= 1
    combined = " ".join(m["answer"] for m in res["matches"]).lower()
    assert "kollam" in combined or "upi" in combined or "108" in combined
