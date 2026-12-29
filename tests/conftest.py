"""Shared pytest fixtures for VoiceBook (CarePlus Clinic)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.tools import ist_today
from app.db.models import Base
from app.db.seed import seed_database
from app.db.session import create_engine_for_url


@pytest.fixture
async def db_engine(tmp_path: Path):
    """Create an isolated temporary SQLite async engine per test."""
    db_file = tmp_path / "test_voicebook.db"
    engine = create_engine_for_url(f"sqlite+aiosqlite:///{db_file}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest.fixture
async def session_factory(db_engine):
    """Return an async_sessionmaker seeded with synthetic CarePlus Clinic data."""
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        await seed_database(session, start_date=ist_today(), days=14)
    return factory


@pytest.fixture
async def db_session(session_factory):
    """Provide a single AsyncSession for unit tests."""
    async with session_factory() as session:
        yield session


@pytest.fixture
def open_day_str() -> str:
    """Return tomorrow's IST ISO date (skipping Sunday so clinic is open)."""
    d = ist_today() + timedelta(days=1)
    if d.weekday() == 6:
        d += timedelta(days=1)
    return d.isoformat()
