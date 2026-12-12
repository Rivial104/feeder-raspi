"""`stats`: bird-visit statistics from the motion photos."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from feeder.console.base import (
    CommandContext,
    ConsoleCommand,
    ConsoleOutput,
    Level,
    UsageError,
    cmd,
)
from feeder.vision.visit_stats import visit_stats

DEFAULT_DAYS = 14
MAX_DAYS = 90
BAR_WIDTH = 30
BLOCK = "\u2588"


def _bar(value: int, peak: int) -> str:
    if value <= 0 or peak <= 0:
        return ""
    return BLOCK * max(1, round(value * BAR_WIDTH / peak))


class StatsCommand(ConsoleCommand):
    name = "stats"
    summary = "bird visits per hour and per day"
    usage = "stats [DAYS]"
    help = (
        "Show how often birds visited: an hourly histogram (feed times marked) and a daily list.\n"
        "A visit is one motion event with at least one bird photo. DAYS is 1-90 (default 14)."
    )

    async def execute(self, args: Sequence[str], ctx: CommandContext) -> ConsoleOutput:
        """Print the visit histogram and the daily counts."""
        days = DEFAULT_DAYS
        if len(args) > 1 or (args and not args[0].isdigit()):
            raise UsageError(f"expected an optional number of days from 1 to {MAX_DAYS}")
        if args:
            days = int(args[0])
            if not 1 <= days <= MAX_DAYS:
                raise UsageError(f"DAYS must be a number from 1 to {MAX_DAYS}")
        out = ConsoleOutput()
        if ctx.captures is None:
            return out.info("captures are disabled")
        data = visit_stats(
            ctx.captures.store,
            days,
            ["bird"],
            label="bird",
            feed_times=ctx.service.config.feed_times,
        )
        if not data["total_visits"]:
            return out.info("no bird visits yet")
        feed_hours = {t.hour for t in ctx.service.config.feed_times}
        out.info(
            f"bird visits, last {days} days: total {data['total_visits']}, "
            f"today {data['today']}, busiest hour {data['busiest_hour']:02d}:00"
        )
        peak = max(h["visits"] for h in data["hourly"])
        for row in data["hourly"]:
            hour, count = row["hour"], row["visits"]
            text = f"{hour:02d} {_bar(count, peak)} {count}"
            if hour in feed_hours:
                text += " \u2190 feed"
            out.add(Level.INFO, text)
        out.info("")
        day_peak = max(d["visits"] for d in data["daily"])
        for row in data["daily"]:
            day = date.fromisoformat(row["date"])
            out.info(f"{day:%a %d.%m} {_bar(row['visits'], day_peak)} {row['visits']}")
        return out.parts(Level.INFO, "see the photos with ", cmd("captures birds"))
