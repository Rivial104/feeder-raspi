"""Shared console fixtures: a real FeederService on top of a scripted fake link."""

import datetime as dt

import pytest

from feeder.console.console import Console
from feeder.core.eventlog import EventLog
from feeder.core.events import EventBus, Topic
from feeder.domain.clock import FakeClock
from feeder.domain.config_store import ConfigStore, FeederConfig
from feeder.domain.reconciler import Reconciler
from feeder.domain.service import FeederService
from feeder.domain.state import FeederState
from feeder.link.stm_link import CommandResult, LinkState, Outcome
from feeder.protocol.messages import LogicState, StatusMessage

T = dt.time
CONFIG = FeederConfig((T(8, 0), T(13, 0), T(18, 0)), 1.5)


class FakeLink:
    """StmLink surface used by the domain layer. Set `outcome`/`nack_code` per test."""

    def __init__(self, bus):
        self.bus = bus
        self.sent = []
        self.outcome = Outcome.ACK
        self.nack_code = None
        self.last_status = None
        self.state = LinkState.DISCONNECTED

    async def send(self, command):
        command.validate()
        self.sent.append(command)
        result = CommandResult(command, self.outcome, 40 + len(self.sent), 1, 0.01, self.nack_code)
        self.bus.publish(Topic.COMMAND, result)
        return result

    def snapshot(self):
        return {
            "state": self.state.value,
            "transport_open": True,
            "last_status_age_s": None if self.last_status is None else 0.4,
            "last_frame_age_s": 0.2,
            "tx_frames": 120,
            "tx_errors": 0,
            "rx_frames": 118,
            "status_rx": 100,
            "status_lost": 2,
            "status_invalid": 0,
            "stm_resets_suspected": 1,
            "acks": 15,
            "nacks": 1,
            "retries": 3,
            "timeouts": 0,
            "unexpected_frames": 0,
            "crc_errors": 4,
            "oversize_frames": 0,
            "frame_timeouts": 1,
            "discarded_bytes": 7,
        }

    def set_status(self, logic_state=LogicState.WAITING, revolution=1.5):
        self.last_status = StatusMessage(
            7, logic_state, T(14, 23, 5), CONFIG.feed_times, revolution, (142, 87, 120, 133)
        )
        self.state = LinkState.CONNECTED


class ConsoleRig:
    def __init__(self, tmp_path):
        self.bus = EventBus()
        self.clock = FakeClock(dt.datetime(2026, 5, 4, 14, 23, 5))
        self.events = EventLog(self.bus)
        self.store = ConfigStore(tmp_path / "config.json", self.bus, default=CONFIG)
        self.link = FakeLink(self.bus)
        self.reconciler = Reconciler(self.link, self.store, self.clock, self.bus)
        self.state = FeederState(
            self.bus, self.link, self.store, self.reconciler, self.clock, self.events
        )
        self.service = FeederService(
            self.link, self.store, self.reconciler, self.state, self.clock, self.events
        )
        self.console = Console(self.service)

    async def run(self, line, actor="tester"):
        return await self.console.execute(line, actor)


@pytest.fixture
def rig(tmp_path):
    return ConsoleRig(tmp_path)
