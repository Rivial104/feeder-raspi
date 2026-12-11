"""`status`: a compact picture of the feeder."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from feeder.console.base import CommandContext, ConsoleCommand, ConsoleOutput, Level, UsageError


def format_wait(seconds: int) -> str:
    """Format a wait as 'Xh Ym', 'Ym' or '<1m'."""
    minutes = max(seconds, 0) // 60
    if minutes < 1:
        return "<1m"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m" if hours else f"{minutes}m"


def _row(out: ConsoleOutput, level: str, label: str, value: str) -> None:
    out.add(Level(level), f"{label:<11}{value}")


def _link_line(out: ConsoleOutput, link: dict[str, Any]) -> None:
    state = link["state"]
    age = link.get("last_status_age_s")
    last = "no STATUS yet" if age is None else f"last status {age:.1f} s ago"
    level = {"connected": "ok", "stale": "warn"}.get(state, "error")
    _row(out, level, "link", f"{state} ({last})")


class StatusCommand(ConsoleCommand):
    name = "status"
    aliases = ("st",)
    summary = "show the state of the feeder"
    usage = "status"
    help = "Show the STM state, clocks, feeding times, portion, sensors, link and sync state."

    async def execute(self, args: Sequence[str], ctx: CommandContext) -> ConsoleOutput:
        """Print the current state."""
        if args:
            raise UsageError("status takes no arguments")
        data = ctx.service.state()
        stm = data["stm"]
        out = ConsoleOutput()
        if stm is None:
            out.warn("no STATUS received from the STM yet")
            _link_line(out, data["link"])
            return out

        state = stm["logic_state"]
        _row(out, "warn" if state in ("NO_HB", "EMPTY") else "ok", "state", state)

        clock = data["clock"]
        synced = clock["ntp_synchronized"]
        clocks = f"{'stm clock':<11}{stm['time']}   pi clock {clock['raspi']}   "
        out.add(
            *(("info", clocks + "ntp synced") if synced else ("warn", clocks + "ntp NOT synced"))
        )

        times = stm["feed_times"]
        nxt = data["next_feeding"]
        line = f"{' '.join(times)}   next {nxt['time']} in {format_wait(nxt['in_s'])}"
        _row(out, "info", "feed times", line)
        want = data["config"]["feed_times"]
        if want != times:
            _row(out, "warn", "desired", " ".join(want))

        _row(out, "info", "portion", f"{stm['revolution']:.2f} rev")
        _row(out, "info", "sensors", " ".join(str(s) for s in stm["sensors_mm"]) + " mm")
        _link_line(out, data["link"])

        sync = data["sync"]
        if sync.get("in_sync"):
            _row(out, "ok", "sync", "ok")
        else:
            bad = [f"{k}={v}" for k, v in sync.items() if k != "in_sync" and v != "ok"]
            _row(out, "warn", "sync", " ".join(bad) or "not in sync")
        return out
