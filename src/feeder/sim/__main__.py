"""``python -m feeder.sim``: run the STM simulator on a pseudo-terminal."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import signal

from feeder.sim.pty_runner import PtySimulator
from feeder.sim.stm_simulator import StmSimulator


async def _run(time_scale: float) -> None:
    runner = PtySimulator(StmSimulator(time_scale=time_scale))
    path = await runner.start()
    print(f"STM simulator on {path}", flush=True)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    try:
        await stop.wait()
    finally:
        await runner.stop()


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m feeder.sim", description=__doc__)
    parser.add_argument("--time-scale", type=float, default=1.0, help="speed of the STM clock")
    args = parser.parse_args()
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_run(args.time_scale))


if __name__ == "__main__":
    main()
