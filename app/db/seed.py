"""Synthetic seed data for CarePlus Clinic (Kollam, Kerala - IST / INR)."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Booking, Service, Slot, Staff
from app.db.session import get_async_session, init_db

IST = ZoneInfo("Asia/Kolkata")

SYNTHETIC_STAFF = [
    {
        "name": "Dr. Arun Nair",
        "role": "General Physician",
        "specialty": "General Consultation & Routine Health Checkup",
        "languages": "English, Malayalam, Hindi",
    },
    {
        "name": "Dr. Meera Menon",
        "role": "Consultant Dermatologist",
        "specialty": "Dermatology Consultation",
        "languages": "English, Malayalam",
    },
    {
        "name": "Dr. Kavya Verma",
        "role": "Consultant Pediatrician",
        "specialty": "Pediatrics Consultation",
        "languages": "English, Malayalam, Hindi",
    },
    {
        "name": "Dr. Rajesh Iyer",
        "role": "Consultant Cardiologist",
        "specialty": "Cardiology Consultation",
        "languages": "English, Hindi, Tamil",
    },
]

SYNTHETIC_SERVICES = [
    {
        "name": "General Consultation",
        "duration_minutes": 20,
        "price_inr": 500,
        "description": "Outpatient physician evaluation for fever, cold, cough, and general health.",
    },
    {
        "name": "Dermatology Consultation",
        "duration_minutes": 30,
        "price_inr": 700,
        "description": "Specialist skin, hair, and allergy consultation.",
    },
    {
        "name": "Pediatrics Consultation",
        "duration_minutes": 20,
        "price_inr": 600,
        "description": "Child health checkup, growth monitoring, and pediatric outpatient care.",
    },
    {
        "name": "Cardiology Consultation",
        "duration_minutes": 30,
        "price_inr": 1000,
        "description": "Heart health evaluation, blood pressure review, and cardiac consultation.",
    },
    {
        "name": "Routine Health Checkup",
        "duration_minutes": 45,
        "price_inr": 1500,
        "description": "Comprehensive preventive wellness and vitals review with physician follow-up.",
    },
]

# Clinic hours: 9:00 AM - 8:00 PM IST, Mon-Sat.
# Dr. Arun Nair handles two services, so times are staggered to avoid staff collisions.
SERVICE_DEFAULT_TIMES: dict[str, list[str]] = {
    "General Consultation": ["09:00", "10:00", "11:30", "14:00", "16:30", "18:30"],
    "Routine Health Checkup": ["09:30", "12:30", "15:30", "19:00"],
    "Dermatology Consultation": ["09:30", "11:00", "13:30", "15:30", "17:30", "19:00"],
    "Pediatrics Consultation": ["09:00", "10:30", "12:30", "14:30", "16:30", "18:00"],
    "Cardiology Consultation": ["10:00", "11:30", "14:00", "16:00", "17:30", "19:00"],
}


def ist_today() -> date:
    """Return today's date in Asia/Kolkata (IST)."""
    return datetime.now(IST).date()


async def seed_database(
    session: AsyncSession,
    start_date: date | None = None,
    days: int = 14,
) -> dict[str, int]:
    """Idempotently populate synthetic doctors, outpatient services, slots, and BK-1001."""
    base_date = start_date or ist_today()

    # Staff
    existing_staff = {
        s.name: s for s in (await session.execute(select(Staff))).scalars().all()
    }
    staff_added = 0
    for item in SYNTHETIC_STAFF:
        if item["name"] not in existing_staff:
            staff = Staff(**item, active=True)
            session.add(staff)
            existing_staff[item["name"]] = staff
            staff_added += 1
    await session.flush()

    # Services
    existing_services = {
        s.name: s for s in (await session.execute(select(Service))).scalars().all()
    }
    services_added = 0
    for item in SYNTHETIC_SERVICES:
        if item["name"] not in existing_services:
            svc = Service(**item)
            session.add(svc)
            existing_services[item["name"]] = svc
            services_added += 1
    await session.flush()

    # Map service to assigned doctor
    service_staff_map = {
        "General Consultation": existing_staff["Dr. Arun Nair"],
        "Routine Health Checkup": existing_staff["Dr. Arun Nair"],
        "Dermatology Consultation": existing_staff["Dr. Meera Menon"],
        "Pediatrics Consultation": existing_staff["Dr. Kavya Verma"],
        "Cardiology Consultation": existing_staff["Dr. Rajesh Iyer"],
    }

    existing_slot_keys = set(
        (await session.execute(select(Slot.staff_id, Slot.slot_date, Slot.start_time))).all()
    )
    slots_added = 0
    for offset in range(days):
        day = base_date + timedelta(days=offset)
        # Clinic closed on Sundays (weekday == 6)
        if day.weekday() == 6:
            continue
        for service_name, doctor in service_staff_map.items():
            svc = existing_services[service_name]
            for time_str in SERVICE_DEFAULT_TIMES.get(service_name, ["09:00", "14:00"]):
                key = (doctor.id, day, time_str)
                if key not in existing_slot_keys:
                    session.add(
                        Slot(
                            staff_id=doctor.id,
                            service_id=svc.id,
                            slot_date=day,
                            start_time=time_str,
                            is_booked=False,
                        )
                    )
                    existing_slot_keys.add(key)
                    slots_added += 1
    await session.flush()

    # Seed one synthetic booking for reschedule/cancel/lookup demos (BK-1001)
    sample_booking = (
        await session.execute(select(Booking).where(Booking.booking_id == "BK-1001"))
    ).scalar_one_or_none()
    bookings_added = 0
    if sample_booking is None:
        first_open_slot = (
            await session.execute(
                select(Slot)
                .where(Slot.is_booked.is_(False))
                .order_by(Slot.slot_date.asc(), Slot.start_time.asc(), Slot.id.asc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if first_open_slot is not None:
            first_open_slot.is_booked = True
            session.add(
                Booking(
                    booking_id="BK-1001",
                    slot_id=first_open_slot.id,
                    customer_name="Aarav Krishnan",
                    customer_phone="+91 98765 43210",
                    status="confirmed",
                )
            )
            bookings_added = 1

    await session.commit()
    return {
        "staff_added": staff_added,
        "services_added": services_added,
        "slots_added": slots_added,
        "bookings_added": bookings_added,
    }


async def _main() -> None:
    await init_db()
    async with get_async_session() as session:
        summary = await seed_database(session)
        print(f"Seed complete: {summary}")


if __name__ == "__main__":
    asyncio.run(_main())
