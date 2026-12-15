"""Shared test setup."""
import datetime as dt

import pytest

from travel_agent import planner

# A Wednesday: plans in tests must not depend on the day they run (weekly
# closing days, seasonal hours).
TEST_DAY = dt.date(2026, 12, 16)


@pytest.fixture(autouse=True)
def _fixed_plan_date(monkeypatch):
    monkeypatch.setattr(planner, "_today", lambda: TEST_DAY)
