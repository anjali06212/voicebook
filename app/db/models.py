"""SQLAlchemy 2.0 ORM models for CarePlus Clinic."""

from __future__ import annotations

from datetime import UTC, date, datetime

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Base class for all ORM models."""


class Staff(Base):
    """Clinic doctor / specialist."""

    __tablename__ = "staff"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
    role: Mapped[str] = mapped_column(String(120), nullable=False)
    specialty: Mapped[str] = mapped_column(String(200), nullable=False)
    languages: Mapped[str] = mapped_column(String(200), nullable=False, default="English")
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    slots: Mapped[list[Slot]] = relationship(back_populates="staff", cascade="all, delete-orphan")


class Service(Base):
    """Outpatient consultation service offered by CarePlus Clinic."""

    __tablename__ = "services"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
    duration_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    price_inr: Mapped[int] = mapped_column(Integer, nullable=False)
    description: Mapped[str] = mapped_column(String(400), nullable=False, default="")

    slots: Mapped[list[Slot]] = relationship(back_populates="service", cascade="all, delete-orphan")


class Slot(Base):
    """Bookable appointment time slot."""

    __tablename__ = "slots"
    __table_args__ = (
        UniqueConstraint("staff_id", "slot_date", "start_time", name="uq_staff_date_time"),
        Index("ix_slots_date_service", "slot_date", "service_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    staff_id: Mapped[int] = mapped_column(ForeignKey("staff.id", ondelete="CASCADE"), nullable=False)
    service_id: Mapped[int] = mapped_column(
        ForeignKey("services.id", ondelete="CASCADE"), nullable=False
    )
    slot_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    start_time: Mapped[str] = mapped_column(String(5), nullable=False)  # HH:MM (24h)
    is_booked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    staff: Mapped[Staff] = relationship(back_populates="slots")
    service: Mapped[Service] = relationship(back_populates="slots")
    bookings: Mapped[list[Booking]] = relationship(back_populates="slot")


class Booking(Base):
    """Confirmed or cancelled appointment booking.

    Enforces a partial unique index on slot_id where status = 'confirmed'
    so two concurrent requests can never double-book the same slot.
    """

    __tablename__ = "bookings"
    __table_args__ = (
        Index(
            "uq_booked_slot_id",
            "slot_id",
            unique=True,
            sqlite_where=text("status = 'confirmed'"),
            postgresql_where=text("status = 'confirmed'"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    booking_id: Mapped[str] = mapped_column(String(32), nullable=False, unique=True, index=True)
    slot_id: Mapped[int] = mapped_column(
        ForeignKey("slots.id", ondelete="RESTRICT"), nullable=False
    )
    customer_name: Mapped[str] = mapped_column(String(120), nullable=False)
    customer_phone: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="confirmed")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )

    slot: Mapped[Slot] = relationship(back_populates="bookings")
