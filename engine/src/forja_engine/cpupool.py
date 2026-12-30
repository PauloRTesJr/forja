"""The processes built-in CPU stages run in, one stage at a time each.

A process pool cannot stop work it has started, and replacing a shared one ends every other
stage in it. So each process gets a pool of its own: a stage that is cancelled, or runs past its
limit, loses its process and whatever that started (Blender), and the others never notice.
"""

from __future__ import annotations

import asyncio
import contextlib
import multiprocessing
import os
import sys
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from multiprocessing.context import BaseContext
from typing import Any

import psutil


def _context() -> BaseContext:
    """How processes start: never as a copy of the engine, whose threads may hold locks that
    nothing in the copy would ever release."""
    if sys.platform != "linux":
        return multiprocessing.get_context("spawn")
    context = multiprocessing.get_context("forkserver")
    # Imported once for all of them; each process then starts in milliseconds.
    context.set_forkserver_preload(["forja_engine.scheduler"])
    return context


class Overran(Exception):
    """The work was stopped because it ran past its limit."""


class _Slot:
    def __init__(self) -> None:
        self.executor = ProcessPoolExecutor(max_workers=1, mp_context=_context())
        self.process: psutil.Process | None = None

    async def call(self, fn: Callable[..., Any], *args: Any) -> Any:
        loop = asyncio.get_running_loop()
        if self.process is None:
            pid = await loop.run_in_executor(self.executor, os.getpid)
            try:
                self.process = psutil.Process(pid)
            except psutil.Error:
                raise BrokenProcessPool("the process ended as it started") from None
        return await loop.run_in_executor(self.executor, fn, *args)

    def alive(self) -> bool:
        with contextlib.suppress(psutil.Error):
            return self.process is not None and self.process.status() != psutil.STATUS_ZOMBIE
        return False

    def kill(self) -> None:
        if self.process is not None:
            doomed = [self.process]
            with contextlib.suppress(psutil.Error):
                doomed += self.process.children(recursive=True)
            for process in doomed:
                with contextlib.suppress(psutil.Error):
                    process.kill()
        self.executor.shutdown(wait=False, cancel_futures=True)


class CpuPool:
    def __init__(self, size: int) -> None:
        self._turn = asyncio.Semaphore(size)
        self._idle: list[_Slot] = []
        self._busy: set[_Slot] = set()
        self._closed = False

    async def run(self, fn: Callable[..., Any], *args: Any, limit: float | None = None) -> Any:
        """Calls `fn` in a process, for at most `limit` seconds. Cancelling it ends that process.

        Raises BrokenProcessPool when the process dies and Overran at the limit.
        """
        async with self._turn:
            if self._closed:
                raise RuntimeError("the CPU pool is shut down")
            slot = self._take()
            self._busy.add(slot)
            reusable = False
            try:
                async with asyncio.timeout(limit) as clock:
                    result = await slot.call(fn, *args)
                reusable = True
                return result
            except Exception as e:
                if clock.expired():
                    raise Overran from None
                reusable = not isinstance(e, BrokenProcessPool)
                raise
            finally:
                self._busy.discard(slot)
                if reusable and not self._closed:
                    self._idle.append(slot)
                else:
                    slot.kill()

    def _take(self) -> _Slot:
        """The process used last, which still has the libraries it imported, or a new one."""
        while self._idle:
            slot = self._idle.pop()
            if slot.alive():
                return slot
            slot.kill()
        return _Slot()

    def shutdown(self) -> None:
        self._closed = True
        for slot in (*self._idle, *self._busy):
            slot.kill()
        self._idle.clear()
