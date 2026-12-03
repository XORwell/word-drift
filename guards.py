"""Safeguards for the public, unauthenticated HTTP surface.

Two things live here, both independent of FastAPI so they can be unit
tested and reused by the Trails capability layer:

* :func:`run_guarded_sparql` — the only path by which a caller-supplied
  SPARQL string reaches a store.
* :class:`RateLimiter` — a per-client sliding-window limiter for ``/api/*``.

Why the SPARQL guard exists
---------------------------
The store is pyoxigraph, which evaluates ``SERVICE`` clauses by issuing
HTTP requests from the server.  An unguarded endpoint therefore lets any
visitor make the server call hosts on its own network.  The guard rejects
federation, accepts only ``SELECT`` and ``ASK``, and lets at most
``WD_SPARQL_CONCURRENCY`` caller-supplied queries run at once.

What the guard does not do
--------------------------
It cannot tell a cheap query from an expensive one, and the store can
neither interrupt a query nor limit its memory.  That bound comes from
the executor: the server passes :func:`sparql_worker.execute`, which
runs the query in a child process with a time and a memory limit.  With
:func:`in_process` there is no such bound; it is meant for tests and
trusted callers.

Even with the limits, a visitor can keep the workers busy with queries
that run into the time limit, which makes the SPARQL endpoint slow or
unavailable for others and uses ``WD_SPARQL_CONCURRENCY`` CPU cores.
The rest of the server keeps answering.  For that reason caller-supplied
SPARQL is off by default when ``TRAILS_ENV=production`` and has to be
switched on explicitly with ``WD_SPARQL=on``.
"""
from __future__ import annotations

import collections
import os
import re
import threading
import time
from typing import Any, Callable

# Runs a validated query: ``executor(query, max_rows) -> (rows, total)``.
Executor = Callable[[str, int], tuple[list[dict[str, Any]], int]]

# Prefixes a caller may use without declaring them.
DEFAULT_PREFIXES: dict[str, str] = {
    "drift": "https://w3id.org/word-drift/ontology#",
    "wdr": "https://w3id.org/word-drift/resource/",
    "ontolex": "http://www.w3.org/ns/lemon/ontolex#",
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "rdfs": "http://www.w3.org/2000/01/rdf-schema#",
    "skos": "http://www.w3.org/2004/02/skos/core#",
    "owl": "http://www.w3.org/2002/07/owl#",
    "dct": "http://purl.org/dc/terms/",
    "prov": "http://www.w3.org/ns/prov#",
    "time": "http://www.w3.org/2006/time#",
    "xsd": "http://www.w3.org/2001/XMLSchema#",
}

MAX_QUERY_CHARS = 8192

_PREFIX_DECL_RE = re.compile(r"\bPREFIX\s+([A-Za-z][\w.-]*)?\s*:", re.IGNORECASE)


def _env_int(name: str, default: int, *, minimum: int = 0) -> int:
    """Read a non-negative integer setting from the environment."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from None
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {value}")
    return value


_ON = {"1", "on", "true", "yes", "enabled"}
_OFF = {"0", "off", "false", "no", "disabled"}


def sparql_enabled() -> bool:
    """Whether caller-supplied SPARQL is accepted.

    ``WD_SPARQL=on|off`` decides.  When it is unset, SPARQL is on in
    development and off when ``TRAILS_ENV=production`` (see module docstring).
    """
    setting = os.environ.get("WD_SPARQL", "").strip().lower()
    if setting in _ON:
        return True
    if setting in _OFF:
        return False
    if setting:
        raise ValueError(f"WD_SPARQL must be 'on' or 'off', got {setting!r}")
    return os.environ.get("TRAILS_ENV", "").strip().lower() != "production"


class SparqlRejected(Exception):
    """A caller-supplied query was refused.  ``status`` is the HTTP status."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def with_default_prefixes(query: str) -> str:
    """Prepend the :data:`DEFAULT_PREFIXES` the query does not declare itself."""
    declared = {(m.group(1) or "").lower() for m in _PREFIX_DECL_RE.finditer(query)}
    header = "".join(
        f"PREFIX {name}: <{iri}>\n"
        for name, iri in DEFAULT_PREFIXES.items()
        if name.lower() not in declared
    )
    return header + query


# rdflib's SPARQL parser (pyparsing) is not thread-safe: two threads parsing
# at once can leave it in a state where every later parse fails with
# "<lambda>() missing 1 required positional argument".  Validation is cheap,
# so it is simply serialised.
_parse_lock = threading.Lock()

# Created on first use so the environment is read at run time, not import time.
_slots: threading.BoundedSemaphore | None = None
_slots_lock = threading.Lock()


def _query_slots() -> threading.BoundedSemaphore:
    global _slots
    if _slots is None:
        with _slots_lock:
            if _slots is None:
                _slots = threading.BoundedSemaphore(
                    _env_int("WD_SPARQL_CONCURRENCY", 2, minimum=1)
                )
    return _slots


def in_process(kg: Any) -> Executor:
    """Executor that runs queries on *kg* in the calling thread.

    Nothing bounds the time or memory of such a query.  The server uses
    :func:`sparql_worker.execute` instead.
    """

    def execute(query: str, max_rows: int) -> tuple[list[dict[str, Any]], int]:
        rows = kg.query(query)
        return rows[:max_rows], len(rows)

    return execute


def run_guarded_sparql(
    execute: Executor, query: str
) -> tuple[list[dict[str, Any]], int]:
    """Validate a caller-supplied query and run it with *execute*.

    Returns ``(rows, total)`` where ``rows`` holds at most
    ``WD_SPARQL_MAX_ROWS`` rows (default 5000) and ``total`` is the number
    of rows the query produced.

    Raises
    ------
    SparqlRejected
        The endpoint is switched off, the query is too long, is not a
        ``SELECT``/``ASK`` query, uses ``SERVICE`` or an update keyword,
        does not parse, all query slots are busy, or the executor stopped
        the query.
    """
    from trails.sparql_proxy import UnsafeSparqlError, validate_query

    if not sparql_enabled():
        raise SparqlRejected("the SPARQL endpoint is disabled on this server", 403)
    if not isinstance(query, str) or not query.strip():
        raise SparqlRejected("empty query")
    if len(query) > MAX_QUERY_CHARS:
        raise SparqlRejected(f"query too long (max {MAX_QUERY_CHARS} characters)", 413)

    full_query = with_default_prefixes(query)
    try:
        with _parse_lock:
            validate_query(full_query)
    except UnsafeSparqlError as exc:
        raise SparqlRejected(str(exc)) from exc

    slots = _query_slots()
    if not slots.acquire(blocking=False):
        raise SparqlRejected(
            "too many SPARQL queries are running, try again shortly", 503
        )
    try:
        return execute(full_query, _env_int("WD_SPARQL_MAX_ROWS", 5000, minimum=1))
    except SparqlRejected:
        raise
    except Exception as exc:  # noqa: BLE001 - store errors become a 400 for the caller
        raise SparqlRejected(str(exc)[:400]) from exc
    finally:
        slots.release()


class RateLimiter:
    """Sliding-window request limiter keyed by client address.

    ``max_requests`` per ``window_seconds`` per client; ``max_requests=0``
    disables limiting.  State is bounded: idle clients are dropped, and at
    most ``max_clients`` are tracked.
    """

    def __init__(
        self,
        max_requests: int,
        window_seconds: float = 60.0,
        *,
        max_clients: int = 10_000,
    ) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.max_clients = max_clients
        self._hits: dict[str, collections.deque[float]] = {}
        self._lock = threading.Lock()

    def check(self, client: str, *, now: float | None = None) -> float:
        """Record a request.  Return 0 if allowed, else seconds until retry."""
        if self.max_requests <= 0:
            return 0.0
        now = time.monotonic() if now is None else now
        horizon = now - self.window_seconds
        with self._lock:
            hits = self._hits.get(client)
            if hits is None:
                if len(self._hits) >= self.max_clients:
                    self._evict(horizon)
                hits = self._hits[client] = collections.deque()
            while hits and hits[0] <= horizon:
                hits.popleft()
            if len(hits) >= self.max_requests:
                return max(hits[0] + self.window_seconds - now, 0.001)
            hits.append(now)
            return 0.0

    def _evict(self, horizon: float) -> None:
        """Drop clients with no recent request; if all are active, the oldest."""
        stale = [c for c, hits in self._hits.items() if not hits or hits[-1] <= horizon]
        for client in stale:
            del self._hits[client]
        if len(self._hits) >= self.max_clients:
            oldest = min(self._hits, key=lambda c: self._hits[c][-1])
            del self._hits[oldest]


def rate_limit_from_env() -> int:
    """Requests per client per minute for ``/api/*`` (``WD_RATE_LIMIT``, default 60)."""
    return _env_int("WD_RATE_LIMIT", 60)
