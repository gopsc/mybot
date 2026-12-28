"""Cancellable MCP stdout, with no buffered close or executor join on a full pipe."""
from __future__ import annotations

import asyncio
from concurrent.futures import Future
from contextlib import contextmanager
import errno
import os
from queue import SimpleQueue
import sys
import threading

import anyio


def _blocking_writer(fd, requests):
    """Windows cannot use event-loop write readiness for anonymous pipes.

    This daemon alone owns the raw descriptor. Closing it from another
    thread could block on the same CRT lock as the write we need to abandon.
    """
    try:
        while (item := requests.get()) is not None:
            data, done = item
            if not done.set_running_or_notify_cancel():
                continue
            try:
                while data:
                    size = os.write(fd, data)
                    if not size:
                        raise BrokenPipeError
                    data = data[size:]
            except OSError as exc:
                # The Windows CRT also reports a closed pipe as EINVAL
                # (the same case handled by subprocess._stdin_write).
                if os.name == "nt" and exc.errno == errno.EINVAL:
                    done.set_exception(BrokenPipeError())
                else:
                    done.set_exception(exc)
            else:
                done.set_result(None)
    finally:
        os.close(fd)


class _Output:
    """The SDK owns one serial writer. stop() runs on the same event loop."""

    def __init__(self, fd, *, threaded):
        self._fd = fd
        self.on_disconnect = None
        self._pending = None
        self._stopped = False
        self._requests = None
        if threaded:
            self._requests = SimpleQueue()
            threading.Thread(target=_blocking_writer, args=(fd, self._requests),
                             name="mcp-stdout", daemon=True).start()
        else:
            os.set_blocking(fd, False)

    def stop(self):
        if self._stopped:
            return
        self._stopped = True
        if self._pending is not None:
            self._pending.cancel()
        if self._requests is not None:
            self._requests.put(None)

    async def _send(self, data):
        if self._requests is not None:
            done = Future()
            self._requests.put((data, done))
            await asyncio.wrap_future(done)
            return
        while data:
            try:
                size = os.write(self._fd, data)
            except BlockingIOError:
                # SDK 1.x supports AnyIO releases without wait_writable().
                loop = asyncio.get_running_loop()
                ready = asyncio.Event()
                loop.add_writer(self._fd, ready.set)
                try:
                    await ready.wait()
                finally:
                    loop.remove_writer(self._fd)
                continue
            if not size:
                raise BrokenPipeError
            data = data[size:]

    async def write(self, text):
        if self._stopped:
            raise anyio.ClosedResourceError
        with anyio.CancelScope() as scope:
            self._pending = scope
            try:
                await self._send(memoryview(text.encode("utf-8")))
            except (BrokenPipeError, ConnectionResetError):
                self.stop()
                if self.on_disconnect is not None:
                    self.on_disconnect()
            finally:
                self._pending = None
        if self._stopped:
            raise anyio.ClosedResourceError
        return len(text)

    async def flush(self):
        """write() already sends raw bytes without buffering."""


@contextmanager
def protocol_output():
    """Keep fd 1 pointed at stderr, including for native flushes at exit."""
    sys.stdout.flush()
    fd = os.dup(1)
    try:
        os.dup2(2, 1)
        if os.name == "nt":
            import ctypes
            import msvcrt

            # Child processes inherit the Win32 standard handle table, which
            # can diverge from the CRT descriptor table after dup2().
            if not ctypes.windll.kernel32.SetStdHandle(-11, ctypes.c_void_p(msvcrt.get_osfhandle(1))):
                raise ctypes.WinError()
            os.set_inheritable(fd, False)
            msvcrt.setmode(fd, os.O_BINARY)
            out = _Output(fd, threaded=True)
            fd = None  # Ownership passed to the daemon.
        else:
            was_blocking = os.get_blocking(fd)
            out = _Output(fd, threaded=False)
        try:
            yield out
        finally:
            out.stop()
            if fd is not None and was_blocking:
                # O_NONBLOCK is shared with any other copies of this handle.
                os.set_blocking(fd, True)
    finally:
        if fd is not None:
            os.close(fd)
