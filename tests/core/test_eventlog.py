import logging
import threading
from datetime import datetime

from feeder.core.eventlog import EventLog, LogEntry
from feeder.core.events import Event, EventBus, Topic


def test_capacity():
    log = EventLog(capacity=3)
    for i in range(5):
        log.info("src", f"m{i}")
    assert [e.message for e in log.recent()] == ["m2", "m3", "m4"]


def test_recent_filter_and_limit():
    log = EventLog()
    log.add("debug", "s", "d")
    log.info("s", "i")
    log.warn("s", "w")
    log.error("s", "e", actor="bob")
    assert [e.message for e in log.recent(min_level="warn")] == ["w", "e"]
    assert [e.message for e in log.recent(limit=2)] == ["w", "e"]
    assert [e.message for e in log.recent(limit=1, min_level="info")] == ["e"]
    assert log.recent()[-1].actor == "bob"


def test_add_publishes_on_bus():
    bus = EventBus()
    seen: list[Event] = []
    bus.on(Topic.LOG, seen.append)
    entry = EventLog(bus).info("s", "hello")
    assert seen[0].payload is entry


def test_logging_handler_mapping():
    bus = EventBus()
    seen: list[Event] = []
    bus.on(Topic.LOG, seen.append)
    log = EventLog(bus)
    logger = logging.getLogger("feeder.test.mapping")
    logger.setLevel(logging.DEBUG)
    handler = log.logging_handler()
    logger.addHandler(handler)
    try:
        logger.debug("no")
        logger.info("a %s", 1)
        logger.warning("b")
        logger.error("c")
        logger.critical("d")
    finally:
        logger.removeHandler(handler)
    entries = log.recent()
    assert [(e.level, e.message) for e in entries] == [
        ("info", "a 1"),
        ("warn", "b"),
        ("error", "c"),
        ("error", "d"),
    ]
    assert entries[0].source == "test.mapping"
    assert len(seen) == 4


def test_logging_handler_recursion_guard():
    bus = EventBus()
    log = EventLog(bus)
    logger = logging.getLogger("feeder.test.recursion")
    logger.setLevel(logging.INFO)
    handler = log.logging_handler()
    logger.addHandler(handler)
    bus.on(Topic.LOG, lambda ev: logger.info("while handling"))
    try:
        logger.info("first")
    finally:
        logger.removeHandler(handler)
    assert [e.message for e in log.recent()] == ["first"]


def test_handler_thread_safe():
    log = EventLog(capacity=1000)
    logger = logging.getLogger("feeder.test.threads")
    logger.setLevel(logging.INFO)
    handler = log.logging_handler()
    logger.addHandler(handler)

    def work() -> None:
        for i in range(50):
            logger.info("x%d", i)

    threads = [threading.Thread(target=work) for _ in range(4)]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        logger.removeHandler(handler)
    assert len(log.recent(limit=1000)) == 200


def test_to_dict():
    entry = LogEntry(1700000000.0, "info", "src", "msg")
    d = entry.to_dict()
    assert d["level"] == "info" and d["source"] == "src" and d["message"] == "msg"
    assert d["actor"] is None
    assert datetime.fromisoformat(d["ts"]).timestamp() == 1700000000.0
