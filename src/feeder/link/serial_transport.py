"""UART transport built on pyserial with a dedicated reader thread."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time

import serial

from feeder.link.transport import BytesCallback, Transport, TransportError

log = logging.getLogger(__name__)


class SerialTransport(Transport):
    """Reads in a thread (blocking pyserial), hands bytes to the loop, reopens after errors.

    The arrival time is taken in the reader thread so that event loop latency does not
    distort the parser's 50 ms inter-byte timeout.
    """

    name = "serial"

    def __init__(
        self,
        port: str,
        baudrate: int = 57600,
        *,
        read_timeout: float = 0.02,
        reopen_delay: float = 2.0,
    ) -> None:
        self._port_name = port
        self._baudrate = baudrate
        self._read_timeout = read_timeout
        self._reopen_delay = reopen_delay
        self._serial: serial.Serial | None = None
        self._write_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._on_bytes: BytesCallback | None = None

    @property
    def is_open(self) -> bool:
        ser = self._serial
        return ser is not None and ser.is_open

    async def open(self, on_bytes: BytesCallback) -> None:
        self._loop = asyncio.get_running_loop()
        self._on_bytes = on_bytes
        self._stop.clear()
        try:
            self._open_port()
        except serial.SerialException as exc:
            # Keep running: the reader thread retries, the UI shows the link as down.
            log.error("cannot open %s: %s (will retry)", self._port_name, exc)
        self._thread = threading.Thread(target=self._reader, name="uart-reader", daemon=True)
        self._thread.start()

    async def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            await asyncio.to_thread(self._thread.join, 2.0)
            self._thread = None
        self._close_port()
        self._on_bytes = None

    async def write(self, data: bytes) -> None:
        # A frame is at most 38 bytes; write() only copies it to the kernel buffer.
        with self._write_lock:
            ser = self._serial
            if ser is None or not ser.is_open:
                raise TransportError(f"{self._port_name} is not open")
            try:
                ser.write(data)
            except serial.SerialException as exc:
                raise TransportError(str(exc)) from exc

    def _open_port(self) -> None:
        ser = serial.Serial(
            self._port_name,
            self._baudrate,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE,
            timeout=self._read_timeout,
            write_timeout=0.5,
            exclusive=True,
        )
        ser.reset_input_buffer()
        with self._write_lock:
            self._serial = ser
        log.info("opened %s at %d baud", self._port_name, self._baudrate)

    def _close_port(self) -> None:
        with self._write_lock:
            ser, self._serial = self._serial, None
        if ser is not None:
            with contextlib.suppress(serial.SerialException):
                ser.close()

    def _reader(self) -> None:
        while not self._stop.is_set():
            ser = self._serial
            if ser is None:
                if self._stop.wait(self._reopen_delay):
                    break
                try:
                    self._open_port()
                except serial.SerialException as exc:
                    log.debug("reopen %s failed: %s", self._port_name, exc)
                continue
            try:
                data = ser.read(ser.in_waiting or 1)
            except (serial.SerialException, OSError, TypeError) as exc:
                if self._stop.is_set():
                    break
                log.error("read error on %s: %s (reopening)", self._port_name, exc)
                self._close_port()
                continue
            if data:
                self._deliver(data, time.monotonic())

    def _deliver(self, data: bytes, ts: float) -> None:
        loop, callback = self._loop, self._on_bytes
        if loop is None or callback is None or loop.is_closed():
            return
        with contextlib.suppress(RuntimeError):  # loop closed during shutdown
            loop.call_soon_threadsafe(callback, data, ts)
