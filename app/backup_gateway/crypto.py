"""Streaming age encryption through the maintained pyrage implementation.

pyrage.encrypt_io is the established Rust age implementation with streaming
readers/writers. A bounded asyncio queue bridges its blocking writer to the
HTTP response iterator without loading the backup into memory.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading
from typing import AsyncIterator, BinaryIO

import pyrage
from pyrage import x25519

from app.backup_gateway.keys import validate_age_recipient


class EncryptionError(Exception):
    """Safe, path-free encryption failure."""


class _Aborted(Exception):
    pass


class AgeEncryptStream:
    def __init__(
        self,
        source: BinaryIO,
        public_key: str,
        *,
        close_source: bool = True,
        max_queue: int = 4,
    ) -> None:
        recipient = validate_age_recipient(public_key)
        self._source = source
        self._recipient = x25519.Recipient.from_str(recipient)
        self._close_source = close_source
        self._max_queue = max(1, max_queue)
        self._queue: asyncio.Queue[object] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._started = False
        self.closed = False

    def _put_sync(self, item: object) -> None:
        if self._stop.is_set():
            raise _Aborted()
        assert self._loop is not None and self._queue is not None
        try:
            future = asyncio.run_coroutine_threadsafe(
                self._queue.put(item), self._loop
            )
        except RuntimeError as exc:
            raise _Aborted() from exc
        while True:
            if self._stop.is_set():
                future.cancel()
                raise _Aborted()
            try:
                future.result(timeout=0.05)
                return
            except concurrent.futures.TimeoutError:
                continue
            except concurrent.futures.CancelledError as exc:
                raise _Aborted() from exc
            except Exception as exc:
                raise _Aborted() from exc

    def _deliver_outcome(self, outcome: tuple[object, ...]) -> None:
        if self._stop.is_set():
            return
        try:
            self._put_sync(outcome)
        except _Aborted:
            return
        except Exception:
            return

    def _run_worker(self) -> None:
        class _Writer:
            def __init__(inner_self) -> None:
                pass

            def write(inner_self, data: object) -> int:
                if not isinstance(data, (bytes, bytearray, memoryview)):
                    raise TypeError("writer expects bytes")
                chunk = bytes(data)
                if not chunk:
                    return 0
                if self._stop.is_set():
                    raise _Aborted()
                self._put_sync(("data", chunk))
                return len(chunk)

            def flush(inner_self) -> None:
                return None

        self._writer = _Writer()
        outcome: tuple[object, ...]
        try:
            pyrage.encrypt_io(self._source, self._writer, [self._recipient])
            outcome = ("done",)
        except _Aborted:
            outcome = ("aborted",)
        except BaseException as exc:  # noqa: BLE001 - mapped to safe error below
            outcome = ("error", exc)
        try:
            self._deliver_outcome(outcome)
        finally:
            if self._close_source:
                try:
                    self._source.close()
                except Exception:
                    pass

    async def start(self) -> bytes:
        if self._started or self.closed:
            raise RuntimeError("stream already started")
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue(maxsize=self._max_queue)
        self._thread = threading.Thread(
            target=self._run_worker, name="backup-age-encrypt", daemon=True
        )
        self._thread.start()
        try:
            item = await self._queue.get()
        except BaseException:
            await self.aclose()
            raise
        if isinstance(item, tuple) and item and item[0] == "data":
            self._started = True
            return item[1]  # type: ignore[return-value]
        await self.aclose()
        if isinstance(item, tuple) and item and item[0] == "error":
            raise EncryptionError("encryption failed") from None
        if isinstance(item, tuple) and item and item[0] == "aborted":
            raise EncryptionError("encryption aborted")
        raise EncryptionError("encryption produced no output")

    async def iter_chunks(self) -> AsyncIterator[bytes]:
        if not self._started:
            raise RuntimeError("stream not started")
        assert self._queue is not None
        try:
            while True:
                item = await self._queue.get()
                if isinstance(item, tuple) and item:
                    kind = item[0]
                    if kind == "data":
                        yield item[1]  # type: ignore[misc]
                        continue
                    if kind == "error":
                        raise EncryptionError("encryption failed") from None
                    if kind == "aborted":
                        raise EncryptionError("encryption aborted")
                    if kind == "done":
                        return
                raise EncryptionError("encryption failed")
        finally:
            await self.aclose()

    async def aclose(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            if self._close_source:
                try:
                    self._source.close()
                except Exception:
                    pass
            try:
                await asyncio.to_thread(thread.join, 2.0)
            except Exception:
                pass
        elif self._close_source:
            try:
                self._source.close()
            except Exception:
                pass
