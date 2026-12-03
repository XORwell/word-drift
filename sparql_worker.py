"""Run caller-supplied SPARQL in worker processes that can be stopped.

The store (pyoxigraph, through Trails) can neither interrupt a running
query nor limit what it allocates, and Trails collects every result row
in a list before it returns.  Inside the server process a single query
such as a sorted cross product would therefore hold a CPU core
indefinitely or grow until the operating system ends the whole server.

A process boundary is the only place where both can be enforced.  Each
worker is a child process with its own read-only copy of the dataset:

* the parent waits ``WD_SPARQL_TIMEOUT`` seconds for the answer and
  kills the worker when the time is up;
* the worker caps its own address space at what it holds after loading
  plus ``WD_SPARQL_MEMORY_MB``, so a query that allocates more ends the
  worker and nothing else.

A stopped worker is replaced at once.  Loading the dataset takes a few
seconds, during which that worker answers 503.

Cost: every worker holds a second copy of the dataset in memory, and
``WD_SPARQL_CONCURRENCY`` workers are kept (default 2).  Workers are
started on first use, so a server with ``WD_SPARQL=off`` starts none.

The memory limit relies on ``/proc`` and ``resource`` (Linux).  Where
they are missing the worker runs without it and says so in the log; the
time limit works everywhere.
"""
from __future__ import annotations

import atexit
import logging
import multiprocessing
import os
import queue
import threading
import time
from typing import Any

from guards import SparqlRejected, _env_int

logger = logging.getLogger("word_drift.sparql_worker")

# How long a caller waits for a worker that is still loading the dataset.
STARTUP_WAIT_S = 30.0

_MB = 1024 * 1024


def timeout_from_env() -> int:
    """Seconds a caller-supplied query may run (``WD_SPARQL_TIMEOUT``, default 10)."""
    return _env_int("WD_SPARQL_TIMEOUT", 10, minimum=1)


def memory_from_env() -> int:
    """MiB a query may allocate on top of the loaded dataset (``WD_SPARQL_MEMORY_MB``)."""
    return _env_int("WD_SPARQL_MEMORY_MB", 256, minimum=16)


# ---------------------------------------------------------------------------
# Child process
# ---------------------------------------------------------------------------


def _address_space_bytes() -> int | None:
    """Current size of this process's address space, or None if unknown."""
    try:
        with open("/proc/self/statm", encoding="ascii") as handle:
            pages = int(handle.read().split()[0])
        return pages * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError):
        return None


def _limit_memory(extra_mb: int) -> bool:
    """Cap the address space at the current size plus *extra_mb*.

    Returns False where the platform offers no way to do it.
    """
    try:
        import resource
    except ImportError:
        return False
    current = _address_space_bytes()
    if current is None:
        return False
    limit = current + extra_mb * _MB
    # A worker that hits the limit aborts.  Writing a core dump of it would
    # only delay the moment the parent notices.
    _soft, hard_core = resource.getrlimit(resource.RLIMIT_CORE)
    resource.setrlimit(resource.RLIMIT_CORE, (0, hard_core))
    _soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    if hard != resource.RLIM_INFINITY:
        limit = min(limit, hard)
    resource.setrlimit(resource.RLIMIT_AS, (limit, hard))
    return True


def _serve(conn: Any, memory_mb: int) -> None:
    """Worker main loop: load the dataset, then answer queries until EOF."""
    import signal

    # Ctrl-C in a terminal reaches the whole process group.  The parent
    # decides when a worker stops; closing the pipe ends this loop.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        import loader

        loader.load_all_ttl()
        kg = loader.kg_handle("sparql-worker")
        limited = _limit_memory(memory_mb)
        conn.send(("ready", limited))
    except BaseException as exc:  # noqa: BLE001 - reported to the parent, then exit
        try:
            conn.send(("failed", f"{type(exc).__name__}: {exc}"[:400]))
        finally:
            os._exit(1)

    while True:
        try:
            query, max_rows = conn.recv()
        except (EOFError, OSError):
            return
        try:
            rows = kg.query(query)
            reply = ("ok", rows[:max_rows], len(rows))
        except MemoryError:
            # The heap is in an unknown state; the parent starts a fresh worker.
            os._exit(1)
        except Exception as exc:  # noqa: BLE001 - store errors go back to the caller
            reply = ("error", str(exc)[:400])
        try:
            conn.send(reply)
        except MemoryError:
            os._exit(1)
        except (OSError, ValueError):
            return


# ---------------------------------------------------------------------------
# Parent side
# ---------------------------------------------------------------------------


class _Worker:
    """One child process and the pipe to it.  Used by one caller at a time."""

    def __init__(self, context: Any, memory_mb: int, name: str) -> None:
        self._context = context
        self._memory_mb = memory_mb
        self._name = name
        self._process: Any = None
        self._conn: Any = None
        self._ready = False

    def start(self) -> None:
        """Start the child unless it is running.  Does not wait for it."""
        if self._process is not None and self._process.is_alive():
            return
        self._discard()
        parent_conn, child_conn = self._context.Pipe()
        process = self._context.Process(
            target=_serve,
            args=(child_conn, self._memory_mb),
            name=self._name,
            daemon=True,
        )
        process.start()
        child_conn.close()
        self._process, self._conn, self._ready = process, parent_conn, False
        logger.info("started %s (pid %s)", self._name, process.pid)

    def stop(self) -> None:
        self._discard()

    def _discard(self) -> None:
        process, conn = self._process, self._conn
        self._process = self._conn = None
        self._ready = False
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass
        if process is not None:
            if process.is_alive():
                process.kill()
            process.join(timeout=5)

    def _wait_until_ready(self, wait_s: float) -> None:
        if self._ready:
            return
        try:
            if not self._conn.poll(wait_s):
                raise SparqlRejected(
                    "the SPARQL service is starting, try again shortly", 503
                )
            kind, detail = self._conn.recv()
        except (EOFError, OSError):
            kind, detail = "failed", "worker exited while loading the dataset"
        if kind != "ready":
            logger.error("%s could not start: %s", self._name, detail)
            self._discard()
            raise SparqlRejected("the SPARQL service is unavailable", 503)
        if not detail:
            logger.warning(
                "%s runs without a memory limit (not supported on this platform)",
                self._name,
            )
        self._ready = True

    def _gone(self) -> bool:
        """Whether an idle worker has exited.

        An idle worker sends nothing, so a readable pipe means end of file.
        """
        try:
            return bool(self._conn.poll(0))
        except (EOFError, OSError):
            return True

    def execute(
        self, query: str, max_rows: int, timeout_s: float, startup_wait_s: float
    ) -> tuple[list[dict[str, Any]], int]:
        self.start()
        self._wait_until_ready(startup_wait_s)
        if self._gone():
            # Died while idle (ended by the system, for example).  That is
            # not this caller's doing, so the query gets a fresh worker.
            logger.warning("%s died while idle; replacing it", self._name)
            self._discard()
            self.start()
            self._wait_until_ready(startup_wait_s)
        try:
            self._conn.send((query, max_rows))
            answered = self._conn.poll(timeout_s)
            reply = self._conn.recv() if answered else None
        except (EOFError, OSError):
            # The child is gone: ended by its memory limit or by the system.
            logger.warning("%s died while running a query; replacing it", self._name)
            self._discard()
            self.start()
            raise SparqlRejected(
                "the query was stopped, most likely because it needed more "
                f"than the {self._memory_mb} MiB a query may use",
                422,
            ) from None
        if reply is None:
            logger.warning(
                "%s exceeded %.0f s on a query; replacing it", self._name, timeout_s
            )
            self._discard()
            self.start()
            raise SparqlRejected(
                f"the query was stopped after the time limit of {timeout_s:g} s", 504
            )
        if reply[0] == "ok":
            return reply[1], reply[2]
        raise SparqlRejected(reply[1])


class WorkerPool:
    """A fixed set of SPARQL workers.

    :meth:`execute` has the signature :func:`guards.run_guarded_sparql`
    expects from an executor.
    """

    def __init__(
        self,
        size: int,
        *,
        timeout_s: float,
        memory_mb: int,
        startup_wait_s: float = STARTUP_WAIT_S,
    ) -> None:
        if size < 1:
            raise ValueError("a worker pool needs at least one worker")
        # "spawn" starts each worker from a fresh interpreter.  Forking the
        # server would copy the loaded store for free, but a fork of a
        # multi-threaded process inherits locks held by threads that do not
        # exist in the child.
        context = multiprocessing.get_context("spawn")
        self.timeout_s = timeout_s
        self.memory_mb = memory_mb
        self.startup_wait_s = startup_wait_s
        self._workers = [
            _Worker(context, memory_mb, f"word-drift-sparql-{index + 1}")
            for index in range(size)
        ]
        self._idle: queue.LifoQueue[_Worker] = queue.LifoQueue()
        for worker in self._workers:
            self._idle.put(worker)
        self._closed = False

    def start(self) -> None:
        """Start all workers now instead of on first use.  Does not wait."""
        idle: list[_Worker] = []
        try:
            while True:
                idle.append(self._idle.get_nowait())
        except queue.Empty:
            pass
        try:
            for worker in idle:
                worker.start()
        finally:
            for worker in idle:
                self._idle.put(worker)

    def execute(self, query: str, max_rows: int) -> tuple[list[dict[str, Any]], int]:
        """Run *query* in an idle worker.  Returns ``(rows, total)``."""
        if self._closed:
            raise SparqlRejected("the SPARQL service is shutting down", 503)
        try:
            worker = self._idle.get_nowait()
        except queue.Empty:
            raise SparqlRejected(
                "too many SPARQL queries are running, try again shortly", 503
            ) from None
        started = time.monotonic()
        try:
            return worker.execute(query, max_rows, self.timeout_s, self.startup_wait_s)
        finally:
            logger.debug("query took %.3f s", time.monotonic() - started)
            self._idle.put(worker)

    def close(self) -> None:
        """Stop all workers.  Workers that are busy are stopped as well."""
        self._closed = True
        for worker in self._workers:
            worker.stop()


_pool: WorkerPool | None = None
_pool_lock = threading.Lock()


def pool() -> WorkerPool:
    """The process-wide pool, created from the environment on first use."""
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = WorkerPool(
                    _env_int("WD_SPARQL_CONCURRENCY", 2, minimum=1),
                    timeout_s=timeout_from_env(),
                    memory_mb=memory_from_env(),
                )
                atexit.register(_pool.close)
    return _pool


def execute(query: str, max_rows: int) -> tuple[list[dict[str, Any]], int]:
    """Executor for :func:`guards.run_guarded_sparql` backed by :func:`pool`."""
    return pool().execute(query, max_rows)
