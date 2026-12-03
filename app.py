#!/usr/bin/env python3
"""word-drift on Trails: the HTTP application.

At startup the Turtle sources are loaded into the Trails kernel store
(in memory), the explorer documents are built once from SPARQL queries,
and everything is then served read-only:

- ``GET /graph-core.json`` / ``/graph-detail.json`` / ``/graph.json``
- ``GET /api/health``, ``/api/words``, ``/api/word/{lemma}``
- ``GET /api/cq/01`` … ``/api/cq/12`` (the competency questions)
- ``GET|POST /api/sparql`` (guarded, see ``guards.py``)
- the static explorer in ``site/`` at ``/``

The same operations are registered as Trails capabilities, so they are
also reachable through the Trails adapter (``/invoke``, ``/mcp``).

Environment
-----------
``HOST`` (default ``127.0.0.1``), ``PORT`` (default ``8080``)
    Listen address when started with ``python app.py``.
``WD_SPARQL`` (default ``on``)
    Set to ``off`` to disable caller-supplied SPARQL.
``WD_SPARQL_MAX_ROWS`` (5000), ``WD_SPARQL_CONCURRENCY`` (2)
    Bounds for caller-supplied SPARQL.
``WD_RATE_LIMIT`` (60)
    Requests per client per minute on ``/api/*``; ``0`` disables.
``TRAILS_HTTP_TOKEN``
    When set, the Trails adapter endpoints (``/invoke``, ``/mcp``,
    ``/graphql`` …) require ``Authorization: Bearer <token>``.  The
    word-drift endpoints listed above stay public: the data is public.
``TRAILS_ADMIN_TOKEN``
    The Trails operator panel at ``/admin`` answers 404 unless this or
    ``TRAILS_HTTP_TOKEN`` is set; with a token, Trails enforces it.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from fastapi import HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.middleware.gzip import GZipMiddleware
from starlette.routing import Route
from starlette.staticfiles import StaticFiles
from trails import Context, capability
from trails.http_adapter import TrailsHTTPAdapter
from trails.mcp_server import TrailsMCPServer

import guards
import sparql_worker
from loader import kg_handle
from capabilities import competency as _cq

logger = logging.getLogger("word_drift")

SITE_DIR = Path(__file__).resolve().parent / "site"


# ---------------------------------------------------------------------------
# Bootstrap: load the data and build the explorer documents once per process
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Body:
    """A JSON document serialised once, with a gzip variant and an ETag."""

    raw: bytes
    gz: bytes
    etag: str

    @classmethod
    def of(cls, document: Any) -> "_Body":
        raw = json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode()
        return cls(
            raw=raw,
            gz=gzip.compress(raw, compresslevel=6, mtime=0),
            etag='"' + hashlib.sha256(raw).hexdigest()[:20] + '"',
        )


@dataclass(frozen=True)
class _State:
    core: dict
    detail: dict
    full: dict
    bodies: dict[str, _Body]
    words_by_form: dict[str, list[dict]]
    triples: int
    drift_events: int
    load_time_s: float


_state: _State | None = None
_state_lock = threading.Lock()


def _kg(trace: str = "") -> Any:
    """Return a Trails KG handle on the shared kernel store."""
    return kg_handle(trace)


def merge_full(core: dict, detail: dict) -> dict:
    """Return the ``graph.json`` document: core with per-word detail merged in."""
    full = dict(core)
    full["words"] = [{**word, **detail.get(word["id"], {})} for word in core["words"]]
    return full


def _bootstrap() -> _State:
    """Load the sources and build the cached documents (idempotent)."""
    global _state
    if _state is not None:
        return _state
    with _state_lock:
        if _state is not None:
            return _state
        from graph_builder import build_graph_document, split_document
        from loader import load_all_ttl, triple_count

        t0 = time.monotonic()
        load_all_ttl()
        core, detail = split_document(build_graph_document(_kg("bootstrap")))
        full = merge_full(core, detail)

        words_by_form: dict[str, list[dict]] = {}
        for word in full["words"]:
            words_by_form.setdefault(word["writtenForm"].casefold(), []).append(word)

        _state = _State(
            core=core,
            detail=detail,
            full=full,
            bodies={
                "core": _Body.of(core),
                "detail": _Body.of(detail),
                "full": _Body.of(full),
            },
            words_by_form=words_by_form,
            triples=triple_count(),
            drift_events=core["meta"]["driftEvents"],
            load_time_s=round(time.monotonic() - t0, 2),
        )
        logger.info(
            "bootstrap complete in %.1fs (%d triples, %d words)",
            _state.load_time_s,
            _state.triples,
            len(core["words"]),
        )
        return _state


def explorer_documents() -> dict[str, bytes]:
    """The static explorer files, as served: ``{file name: JSON bytes}``.

    ``scripts/export-static.py`` writes these into ``site/`` so the static
    deployment (GitHub Pages) shows the same data as the live server.
    """
    bodies = _bootstrap().bodies
    return {
        "graph-core.json": bodies["core"].raw,
        "graph-detail.json": bodies["detail"].raw,
    }


def health_payload() -> dict:
    """Counts describing the loaded dataset.  No query runs per call."""
    state = _bootstrap()
    return {
        "status": "ok",
        "triples": state.triples,
        "words": len(state.core["words"]),
        "triggers": len(state.core["triggers"]),
        "drift_events": state.drift_events,
        "load_time_s": state.load_time_s,
        "sparql": guards.sparql_enabled(),
    }


def list_words(language: str | None = None) -> list[dict]:
    """Light word objects, optionally restricted to one language tag."""
    words = _bootstrap().core["words"]
    if language is None:
        return words
    wanted = language.casefold()
    return [w for w in words if (w["language"] or "").casefold() == wanted]


def find_word(lemma: str) -> list[dict]:
    """Full word objects whose written form equals *lemma*, ignoring case.

    A list, because the same form can exist in more than one language.
    """
    return _bootstrap().words_by_form.get(lemma.casefold(), [])


# ---------------------------------------------------------------------------
# Trails capabilities
# ---------------------------------------------------------------------------


@capability("graph_core")
def graph_core(ctx: Context) -> dict:
    """Return graph-core.json — the lightweight first-paint document."""
    return _bootstrap().core


@capability("graph_detail")
def graph_detail(ctx: Context) -> dict:
    """Return graph-detail.json — heavy per-word fields."""
    return _bootstrap().detail


@capability("graph_full")
def graph_full(ctx: Context) -> dict:
    """Return the full graph.json document."""
    return _bootstrap().full


@capability("health")
def health(ctx: Context) -> dict:
    """Return application health status."""
    return health_payload()


@capability("sparql_query")
def sparql_query(ctx: Context, query: str) -> list[dict] | dict:
    """Run a read-only SPARQL SELECT or ASK query against the word-drift store.

    Common prefixes (drift:, rdfs:, skos: …) are predeclared.  SERVICE and
    updates are rejected; results are capped at WD_SPARQL_MAX_ROWS rows.
    The query runs in a worker process with a time and a memory limit.
    A rejected query returns ``{"error": "..."}`` instead of raising: the
    Trails adapter turns every raised error into an opaque HTTP 500.
    """
    _bootstrap()
    try:
        rows, _total = guards.run_guarded_sparql(sparql_worker.execute, query)
    except guards.SparqlRejected as exc:
        return {"error": str(exc)}
    return rows


@capability("cq_most_reframed")
def cq_most_reframed(ctx: Context, limit: int = 10) -> list[dict]:
    """CQ01: Which trigger event reframed the most words?"""
    _bootstrap()
    return _cq.cq01_most_reframed(ctx.kg, limit=limit)


@capability("cq_hypotheses_for_word")
def cq_hypotheses_for_word(ctx: Context, word: str = "Querdenker") -> list[dict]:
    """CQ02: All causal hypotheses for a given word, with evidence type and confidence."""
    _bootstrap()
    return _cq.cq02_hypotheses_for_word(ctx.kg, word=word)


@capability("cq_triggers_in_date_range")
def cq_triggers_in_date_range(
    ctx: Context, year_from: int = 1900, year_to: int = 1999
) -> list[dict]:
    """CQ06: Trigger events in a date range."""
    _bootstrap()
    return _cq.cq06_triggers_in_date_range(ctx.kg, year_from=year_from, year_to=year_to)


# Competency questions without parameters: (number, capability, query, summary).
# One table drives both the Trails capability and the GET /api/cq/NN route.
_PLAIN_CQS: tuple[tuple[str, str, Callable[[Any], list[dict]], str], ...] = (
    ("03", "cq_drifttype_by_trigger", _cq.cq03_drifttype_by_trigger,
     "CQ03: Drift-type distribution by trigger category."),
    ("04", "cq_cross_lingual_same_direction", _cq.cq04_cross_lingual_same_direction,
     "CQ04: Same-direction drift across DE and EN."),
    ("05", "cq_connotation_reversed", _cq.cq05_connotation_reversed,
     "CQ05: Words whose connotation reversed (positive <-> negative)."),
    ("07", "cq_speculative_only", _cq.cq07_speculative_only,
     "CQ07: Hypotheses resting ONLY on speculative evidence."),
    ("08", "cq_strongest_evidence", _cq.cq08_strongest_evidence,
     "CQ08: Strongest evidence tier backing each drift event."),
    ("09", "cq_competing_hypotheses", _cq.cq09_competing_hypotheses,
     "CQ09: Drift events with competing causal hypotheses."),
    ("10", "cq_sense_timeline", _cq.cq10_sense_timeline,
     "CQ10: Per-word sense timeline with connotation, ordered by first attestation."),
    ("11", "cq_reappropriation_words", _cq.cq11_reappropriation_words,
     "CQ11: Reclaimed (reappropriated) words and their triggers."),
    ("12", "cq_provenance_completeness", _cq.cq12_provenance_completeness,
     "CQ12: Drift events provenanced to at least one source (provenance completeness)."),
)


def _register_plain_cq(name: str, query: Callable[[Any], list[dict]], summary: str) -> None:
    def handler(ctx: Context) -> list[dict]:
        _bootstrap()
        return query(ctx.kg)

    handler.__name__ = handler.__qualname__ = name
    handler.__doc__ = summary
    capability(name)(handler)


for _number, _name, _query, _summary in _PLAIN_CQS:
    _register_plain_cq(_name, _query, _summary)


# ---------------------------------------------------------------------------
# HTTP application factory
# ---------------------------------------------------------------------------


def create_app(*, bind_host: str | None = None):
    """Create the FastAPI application with all routes mounted.

    The Trails adapter supplies ``/invoke``, ``/mcp``, ``/graphql`` and the
    operational endpoints; this function adds the word-drift routes listed
    in the module docstring and mounts ``site/`` last.

    Route handlers are plain ``def`` functions on purpose: Starlette runs
    them in its thread pool, so a slow SPARQL query does not stall the
    event loop and with it every other request.
    """
    # Build the documents before accepting requests so the first one is fast.
    _bootstrap()

    token_set = bool(os.environ.get("TRAILS_HTTP_TOKEN", "").strip())
    adapter = TrailsHTTPAdapter(
        TrailsMCPServer(name="word-drift", version="0.1.0"),
        require_auth=token_set,
        bind_host=bind_host,
    )
    http_app = adapter.create_app()

    # The adapter registers its own landing page at GET /.  The explorer in
    # site/ owns that path, so drop the adapter's route.
    http_app.router.routes = [
        r for r in http_app.router.routes
        if not (isinstance(r, Route) and r.path == "/" and "GET" in (r.methods or set()))
    ]

    http_app.add_middleware(GZipMiddleware, minimum_size=1024)

    limiter = guards.RateLimiter(guards.rate_limit_from_env())

    # Trails mounts an operator panel at /admin (full CRUD over the graph)
    # whenever python-multipart happens to be installed, and serves it
    # without authentication unless a token is configured.  Whether that
    # panel is reachable must not depend on an unrelated package, so it is
    # hidden here unless the operator has set a token for it.
    admin_enabled = token_set or bool(os.environ.get("TRAILS_ADMIN_TOKEN", "").strip())

    @http_app.middleware("http")
    async def guard_requests(request: Request, call_next):
        path = request.url.path
        if not admin_enabled and (path == "/admin" or path.startswith("/admin/")):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        if path.startswith("/api/") and path != "/api/health":
            client = request.client.host if request.client else "unknown"
            retry_after = limiter.check(client)
            if retry_after:
                return JSONResponse(
                    {"error": "rate limit exceeded"},
                    status_code=429,
                    headers={"Retry-After": str(int(retry_after) + 1)},
                )
        return await call_next(request)

    # -- explorer documents ---------------------------------------------------

    def serve_body(name: str, request: Request) -> Response:
        body = _bootstrap().bodies[name]
        headers = {
            "ETag": body.etag,
            # Revalidate every time; the ETag makes that a cheap 304.
            "Cache-Control": "no-cache",
            "Vary": "Accept-Encoding",
        }
        if request.headers.get("if-none-match") == body.etag:
            return Response(status_code=304, headers=headers)
        if "gzip" in request.headers.get("accept-encoding", "").lower():
            headers["Content-Encoding"] = "gzip"
            return Response(body.gz, media_type="application/json", headers=headers)
        return Response(body.raw, media_type="application/json", headers=headers)

    @http_app.get("/graph-core.json", response_model=None)
    def serve_graph_core(request: Request):
        """Light first-paint document for the explorer."""
        return serve_body("core", request)

    @http_app.get("/graph-detail.json", response_model=None)
    def serve_graph_detail(request: Request):
        """Per-word detail, keyed by word IRI."""
        return serve_body("detail", request)

    @http_app.get("/graph.json", response_model=None)
    def serve_graph_full(request: Request):
        """Core and detail merged into one document."""
        return serve_body("full", request)

    # -- word-drift API ---------------------------------------------------------

    @http_app.get("/api/health", response_model=None)
    def api_health():
        """Dataset counts; also the container health check."""
        return health_payload()

    @http_app.get("/api/words", response_model=None)
    def api_words(language: str | None = Query(default=None, max_length=16)):
        """All words (light objects), optionally filtered by language tag."""
        return list_words(language)

    @http_app.get("/api/word/{lemma:path}", response_model=None)
    def api_word(lemma: str):
        """Full detail for every word whose written form equals *lemma*."""
        matches = find_word(lemma)
        if not matches:
            raise HTTPException(status_code=404, detail=f"no word with written form {lemma!r}")
        return matches

    def answer_sparql(query: str) -> Response:
        try:
            rows, total = guards.run_guarded_sparql(sparql_worker.execute, query)
        except guards.SparqlRejected as exc:
            return JSONResponse({"error": str(exc)}, status_code=exc.status)
        headers = {"X-Total-Rows": str(total)}
        if total > len(rows):
            headers["X-Truncated"] = "true"
        return JSONResponse(rows, headers=headers)

    @http_app.get("/api/sparql", response_model=None)
    def api_sparql_get(query: str = Query(max_length=guards.MAX_QUERY_CHARS)):
        """Run a read-only SPARQL SELECT or ASK query (``?query=``)."""
        return answer_sparql(query)

    @http_app.post("/api/sparql", response_model=None)
    async def api_sparql_post(request: Request):
        """Run a read-only SPARQL query sent as an ``application/sparql-query`` body."""
        media_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if media_type != "application/sparql-query":
            return JSONResponse(
                {"error": "send the query as an application/sparql-query body"},
                status_code=415,
            )
        raw = await request.body()
        if len(raw) > 4 * guards.MAX_QUERY_CHARS:
            return JSONResponse({"error": "query too long"}, status_code=413)
        try:
            query = raw.decode("utf-8")
        except UnicodeDecodeError:
            return JSONResponse({"error": "the query must be UTF-8"}, status_code=400)
        return await run_in_threadpool(answer_sparql, query)

    # -- competency questions ---------------------------------------------------

    @http_app.get("/api/cq/01", response_model=None, summary="CQ01: Which trigger event reframed the most words?")
    def api_cq01(limit: int = Query(default=10, ge=1, le=_cq.MAX_LIMIT)):
        return _cq.cq01_most_reframed(_kg(), limit=limit)

    @http_app.get("/api/cq/02", response_model=None, summary="CQ02: All causal hypotheses for a given word.")
    def api_cq02(word: str = Query(default="Querdenker", min_length=1, max_length=200)):
        return _cq.cq02_hypotheses_for_word(_kg(), word=word)

    @http_app.get("/api/cq/06", response_model=None, summary="CQ06: Trigger events in a date range.")
    def api_cq06(
        year_from: int = Query(default=1900, ge=_cq.YEAR_MIN, le=_cq.YEAR_MAX),
        year_to: int = Query(default=1999, ge=_cq.YEAR_MIN, le=_cq.YEAR_MAX),
    ):
        return _cq.cq06_triggers_in_date_range(_kg(), year_from=year_from, year_to=year_to)

    def add_plain_cq(number: str, query: Callable[[Any], list[dict]], summary: str) -> None:
        def endpoint():
            return query(_kg())

        endpoint.__name__ = f"api_cq{number}"
        http_app.add_api_route(
            f"/api/cq/{number}", endpoint, methods=["GET"],
            response_model=None, summary=summary,
        )

    for number, _capability_name, query, summary in _PLAIN_CQS:
        add_plain_cq(number, query, summary)

    # -- static explorer, mounted last so the routes above take precedence -------

    if SITE_DIR.is_dir():
        http_app.mount("/", StaticFiles(directory=str(SITE_DIR), html=True), name="site")
        logger.info("static site mounted at / from %s", SITE_DIR)
    else:
        logger.warning("no site/ directory at %s; the explorer is not served", SITE_DIR)

    return http_app


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import uvicorn

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s — %(message)s",
    )
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8080"))
    application = create_app(bind_host=host)
    if guards.sparql_enabled():
        # Load the SPARQL workers in the background so the first query
        # does not wait for them.
        sparql_worker.pool().start()
    uvicorn.run(application, host=host, port=port)
