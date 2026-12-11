"""Entry point: python -m feeder [--config PATH] [--sim] [--log-level LEVEL]."""

from __future__ import annotations

import argparse
import asyncio
import faulthandler
import signal
import sys
from pathlib import Path

from feeder.app import Application
from feeder.core.logging_setup import setup_logging
from feeder.settings import Settings, SettingsError


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="feeder", description=__doc__)
    parser.add_argument("--config", type=Path, help="settings file (TOML)")
    parser.add_argument(
        "--sim", action="store_true", help="use the STM simulator and a fake camera"
    )
    parser.add_argument(
        "--repl", action="store_true", help="also read console commands from stdin (development)"
    )
    parser.add_argument(
        "--check", action="store_true", help="run hardware self-diagnostics and exit"
    )
    parser.add_argument("--log-level", default="INFO")
    return parser.parse_args(argv)


async def _run(app: Application) -> None:
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, app.request_stop)
    await app.run()


def install_crash_handlers() -> None:
    """Stacks of all threads in the log on a hard crash, and on demand with SIGUSR1:
    sudo systemctl kill -s SIGUSR1 feeder; journalctl -u feeder -n 100"""
    try:
        faulthandler.enable(all_threads=True)
        faulthandler.register(signal.SIGUSR1, all_threads=True)
    except (AttributeError, OSError, ValueError):  # stderr without a file descriptor (tests)
        pass


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    setup_logging(args.log_level)
    install_crash_handlers()
    try:
        settings = Settings.load(args.config, simulate=args.sim)
    except SettingsError as exc:
        print(f"feeder: {exc}", file=sys.stderr)
        return 2
    if args.check:
        from feeder.doctor import Doctor

        doctor = Doctor(settings, config_path=args.config)
        results = doctor.run()
        print(doctor.report(results, color=sys.stdout.isatty()))
        return doctor.exit_code(results)
    app = Application(settings)
    if args.repl:
        from feeder.console.repl import ReplService

        app.add_service(ReplService(app.console, on_eof=app.request_stop))
    asyncio.run(_run(app))
    return 0


if __name__ == "__main__":
    sys.exit(main())
