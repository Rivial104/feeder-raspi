import asyncio
import threading

from feeder.core.events import Event, EventBus, Topic


async def test_callback_and_unsubscribe():
    bus = EventBus()
    seen: list[Event] = []
    off = bus.on(Topic.STATUS, seen.append)
    bus.publish("status", 1)
    bus.publish("link", 2)
    off()
    bus.publish("status", 3)
    assert [e.payload for e in seen] == [1]
    assert seen[0].topic == "status" and seen[0].ts > 0


async def test_callback_exception_isolated():
    bus = EventBus()
    seen: list[int] = []

    def bad(ev: Event) -> None:
        raise RuntimeError("boom")

    bus.on("status", bad)
    bus.on("status", lambda ev: seen.append(ev.payload))
    bus.publish("status", 7)
    assert seen == [7]


def test_sync_delivery_without_loop():
    bus = EventBus()
    seen: list[int] = []
    bus.on("status", lambda ev: seen.append(ev.payload))
    bus.publish("status", 1)
    assert seen == [1]


async def test_subscribe_filtering():
    bus = EventBus()
    only = bus.subscribe(Topic.STATUS)
    everything = bus.subscribe()
    bus.publish("status", 1)
    bus.publish("link", 2)
    assert (await only.get()).payload == 1
    assert (await everything.get()).payload == 1
    assert (await everything.get()).payload == 2
    assert not only._queue


async def test_async_iteration_and_close():
    bus = EventBus()
    got: list[int] = []
    sub = bus.subscribe()

    async def consume() -> None:
        async for ev in sub:
            got.append(ev.payload)

    task = asyncio.create_task(consume())
    bus.publish("status", 1)
    bus.publish("status", 2)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    sub.close()
    await asyncio.wait_for(task, 1)
    assert got == [1, 2]
    bus.publish("status", 3)
    assert not sub._queue


async def test_context_manager_closes():
    bus = EventBus()
    with bus.subscribe() as sub:
        pass
    assert sub.closed
    assert sub not in bus._subs


async def test_overflow_drops_oldest():
    bus = EventBus()
    sub = bus.subscribe(maxsize=2)
    other = bus.subscribe()
    for i in range(5):
        bus.publish("status", i)
    assert sub.dropped == 3
    assert [(await sub.get()).payload for _ in range(2)] == [3, 4]
    assert other.dropped == 0


async def test_publish_from_thread_delivered_on_loop_thread():
    bus = EventBus()
    loop_thread = threading.get_ident()
    seen: list[tuple[int, int]] = []
    done = asyncio.Event()

    def cb(ev: Event) -> None:
        seen.append((threading.get_ident(), ev.payload))
        done.set()

    bus.on("status", cb)
    sub = bus.subscribe("status")
    t = threading.Thread(target=lambda: bus.publish("status", 42))
    t.start()
    await asyncio.wait_for(done.wait(), 1)
    t.join()
    assert seen == [(loop_thread, 42)]
    assert (await asyncio.wait_for(sub.get(), 1)).payload == 42
