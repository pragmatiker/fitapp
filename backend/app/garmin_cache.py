"""Garmin daily values with a persistent SQLite cache.

Garmin is only asked when it can know something new, and then for a whole range at once:

- A day is "final" once it was fetched at least FINAL_AFTER_DAYS days after the day itself
  (the watch can sync late). Final days are never fetched again, except once to add the
  activities to rows stored before activities were cached.
- Days that are not final (normally today and yesterday) are fetched again at most every
  REFRESH_AFTER_S seconds, however often the app asks. A failed request also waits that long.
- All days that are due are fetched together with one `fetch_days(start, end)` call, which
  costs five Garmin requests (daily summaries, weights, activities, sleep, HRV) whatever the range.

Usage (garmin.py provides the fetcher):

    from .garmin_cache import load_days
    rows = load_days(session, garmin.fetch_days, days=30)

`fetch_days(start, end)` must return `(ok, {day: values})` with day as ISO string. values may
have steps, kcal_total, kcal_active, kcal_bmr, weight_kg, body_fat_pct, muscle_mass_kg,
body_water_pct and activities; a key that is missing
leaves the stored value alone. When ok is False nothing is stored.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone

from sqlmodel import Session, select

from .models import GarminDaily, utcnow

FINAL_AFTER_DAYS = 2
RECOVERY_DAYS = 31        # sleep and HRV are fetched for this many days back (Garmin's limit per request)
REFRESH_AFTER_S = 15 * 60
FIELDS = ("steps", "kcal_total", "kcal_active", "kcal_bmr", "weight_kg", "body_fat_pct", "muscle_mass_kg",
          "body_water_pct", "activities", "resting_hr", "sleep_s", "sleep_deep_s", "sleep_rem_s", "hrv_ms", "hrv_status",
          "recovery_ok")

FetchDays = Callable[[str, str], tuple[bool, dict[str, dict]]]

_lock = threading.Lock()  # avoid two requests fetching the same days at once
_last_failure: float | None = None  # time.monotonic() of the last failed fetch


def fetched_at_utc(row: GarminDaily) -> datetime:
    """fetched_at as aware UTC (SQLite hands it back without a time zone)."""
    t = row.fetched_at
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def is_final(row: GarminDaily) -> bool:
    return (fetched_at_utc(row).date() - row.day).days >= FINAL_AFTER_DAYS


def needs_update(row: GarminDaily) -> bool:
    """Not final yet, stored before activities were cached (activities is None, not []), or in the recovery
    window (sleep / HRV) without recovery data ever having been asked for."""
    recent = (date.today() - row.day).days < RECOVERY_DAYS
    return not is_final(row) or row.activities is None or (recent and not row.recovery_ok)


def is_due(row: GarminDaily | None, now: datetime) -> bool:
    """True when Garmin should be asked for this day: never fetched, or not final and not fresh."""
    if row is None:
        return True
    return needs_update(row) and (now - fetched_at_utc(row)).total_seconds() >= REFRESH_AFTER_S


def reset_throttle() -> None:
    global _last_failure
    _last_failure = None


def load_days(session: Session, fetch_days: FetchDays | None, days: int = 30, today: date | None = None,
              force: bool = False) -> list[GarminDaily]:
    """Return the cached rows of the last `days` days (oldest first), fetching what is due.

    fetch_days=None means Garmin is unavailable: cached rows are returned as they are.
    force=True fetches every day in the range that is not final right now, ignoring the
    waiting time (the refresh button).
    """
    global _last_failure
    today = today or date.today()
    start = today - timedelta(days=days - 1)
    with _lock:
        cached = {r.day: r for r in session.exec(
            select(GarminDaily).where(GarminDaily.day >= start, GarminDaily.day <= today))}
        if fetch_days is None:
            return [cached[d] for d in sorted(cached)]
        now = utcnow()
        wanted = [start + timedelta(days=i) for i in range(days)]
        if force:
            due = [d for d in wanted if d not in cached or needs_update(cached[d])]
        elif _last_failure is not None and time.monotonic() - _last_failure < REFRESH_AFTER_S:
            due = []
        else:
            due = [d for d in wanted if is_due(cached.get(d), now)]
        if due:
            ok, values = fetch_days(min(due).isoformat(), max(due).isoformat())
            if not ok:
                _last_failure = time.monotonic()
            else:
                _last_failure = None
                for d in due:
                    row = cached.get(d)
                    if row is None:
                        row = cached[d] = GarminDaily(day=d)
                    for k, v in (values.get(d.isoformat()) or {}).items():
                        if k in FIELDS:
                            setattr(row, k, v)
                    row.fetched_at = now  # also for a day Garmin has nothing for, so it is not asked again at once
                    session.add(row)
                session.commit()
    return [cached[d] for d in sorted(cached)]

