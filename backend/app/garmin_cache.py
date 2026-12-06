"""Garmin daily values with a persistent SQLite cache.

The Streamlit prototype made 30 days x (1 summary + 1-2 weight) = 60-90 Garmin calls on
every page load. Here, finished days come from the garmin_daily table. A day is only
fetched again while it is not yet "final": it is missing, or it was fetched less than
FINAL_AFTER_DAYS days after the day itself (the watch can sync late). In normal use that
is today and yesterday, so 4-6 calls instead of 60-90.

Usage (garmin.py provides the fetcher):

    from .garmin_cache import load_days
    rows = load_days(session, garmin.fetch_day, days=30)

`fetch_day(day_str)` must return `(ok, values)` where values has the keys
steps, kcal_total, kcal_active, kcal_bmr, weight_kg (any may be None). When ok is False
(API error) nothing is cached, so the day is retried next time.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import date, timedelta

from sqlmodel import Session, select

from .models import GarminDaily, utcnow

FINAL_AFTER_DAYS = 2
FIELDS = ("steps", "kcal_total", "kcal_active", "kcal_bmr", "weight_kg")

FetchDay = Callable[[str], tuple[bool, dict]]

_lock = threading.Lock()  # avoid two requests fetching the same days at once


def is_final(row: GarminDaily) -> bool:
    return (row.fetched_at.date() - row.day).days >= FINAL_AFTER_DAYS


def load_days(session: Session, fetch_day: FetchDay | None, days: int = 30, today: date | None = None,
              force: bool = False) -> list[GarminDaily]:
    """Return the last `days` days (oldest first), fetching only what isn't final yet.

    fetch_day=None means Garmin is unavailable: cached rows are returned as they are.
    force=True refetches every day in the range.
    """
    today = today or date.today()
    start = today - timedelta(days=days - 1)
    with _lock:
        cached = {r.day: r for r in session.exec(
            select(GarminDaily).where(GarminDaily.day >= start, GarminDaily.day <= today))}
        changed = False
        for i in range(days):
            d = start + timedelta(days=i)
            row = cached.get(d)
            if fetch_day is None or (row is not None and is_final(row) and not force):
                continue
            ok, values = fetch_day(d.isoformat())
            if not ok:
                continue
            if row is None:
                row = GarminDaily(day=d)
                cached[d] = row
            for k in FIELDS:
                setattr(row, k, values.get(k))
            row.fetched_at = utcnow()
            session.add(row)
            changed = True
        if changed:
            session.commit()
    return [cached[d] for d in sorted(cached)]
