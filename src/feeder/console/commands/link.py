"""`link`: statistics of the serial link to the STM."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from feeder.console.base import CommandContext, ConsoleCommand, ConsoleOutput, Level, UsageError

ERROR_COUNTERS = ("crc_errors", "status_lost", "timeouts", "tx_errors", "stm_resets_suspected")

COUNTERS = (
    ("tx frames", "tx_frames"),
    ("rx frames", "rx_frames"),
    ("tx errors", "tx_errors"),
    ("STATUS received", "status_rx"),
    ("STATUS lost", "status_lost"),
    ("STATUS invalid", "status_invalid"),
    ("STM resets (susp.)", "stm_resets_suspected"),
    ("ACK", "acks"),
    ("NACK", "nacks"),
    ("retries", "retries"),
    ("timeouts", "timeouts"),
    ("unexpected frames", "unexpected_frames"),
    ("CRC errors", "crc_errors"),
    ("oversize frames", "oversize_frames"),
    ("frame timeouts", "frame_timeouts"),
    ("discarded bytes", "discarded_bytes"),
)


def _age(value: float | None) -> str:
    return "never" if value is None else f"{value:.1f} s ago"


class LinkCommand(ConsoleCommand):
    name = "link"
    summary = "show link statistics"
    usage = "link"
    help = "Show the state of the STM link and its frame, error and retry counters."

    async def execute(self, args: Sequence[str], ctx: CommandContext) -> ConsoleOutput:
        """Print the link statistics."""
        if args:
            raise UsageError("link takes no arguments")
        link: dict[str, Any] = ctx.service.state()["link"]
        out = ConsoleOutput()
        state = link["state"]
        level = {"connected": "ok", "stale": "warn"}.get(state, "error")
        out.add(Level(level), f"{'state':<20}{state}")
        out.info(f"{'transport open':<20}{'yes' if link['transport_open'] else 'no'}")
        out.info(f"{'last status':<20}{_age(link['last_status_age_s'])}")
        out.info(f"{'last frame':<20}{_age(link['last_frame_age_s'])}")
        for label, key in COUNTERS:
            line = f"{label:<20}{link.get(key, 0)}"
            if key in ERROR_COUNTERS and link.get(key, 0):
                out.warn(line)
            else:
                out.info(line)
        return out
