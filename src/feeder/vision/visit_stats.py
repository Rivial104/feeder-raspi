"""Bird-visit statistics, shared by GET /api/stats and the `stats` console command.

A visit is one motion event with at least one photo of the wanted label(s); it counts at the
local time of its first such photo.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from datetime import date, datetime, time, timedelta
from typing import Any

from feeder.vision.store import CaptureStore


def visit_stats(
    store: CaptureStore,
    days: int,
    labels: Iterable[str],
    *,
    label: str,
    feed_times: Sequence[time],
    today: date | None = None,
) -> dict[str, Any]:
    """Daily and hourly visit counts for the last ``days`` days (today included)."""
    today = today or datetime.now().date()
    first_day = today - timedelta(days=days - 1)
    since = datetime.combine(first_day, time.min).timestamp()
    visits = store.visits(since, list(labels))
    per_day: Counter[date] = Counter()
    photos: Counter[date] = Counter()
    per_hour: Counter[int] = Counter()
    for _event, ts, count in visits:
        local = datetime.fromtimestamp(ts)
        per_day[local.date()] += 1
        photos[local.date()] += count
        per_hour[local.hour] += 1
    days_list = [first_day + timedelta(days=offset) for offset in range(days)]
    return {
        "label": label,
        "days": days,
        "daily": [
            {"date": d.isoformat(), "visits": per_day[d], "photos": photos[d]} for d in days_list
        ],
        "hourly": [{"hour": h, "visits": per_hour[h]} for h in range(24)],
        "total_visits": len(visits),
        "today": per_day[today],
        # most visits; ties go to the earliest hour; None without visits
        "busiest_hour": max(range(24), key=lambda h: (per_hour[h], -h)) if visits else None,
        "feed_times": [t.strftime("%H:%M") for t in feed_times],
    }
