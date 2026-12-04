#!/usr/bin/env python3
"""word-drift on Trails: the HTTP application.

At startup the Turtle sources are loaded into the Trails kernel store
(in memory), the explorer documents are built once from SPARQL queries,
and everything is then served read-only:

- ``GET /graph-core.json`` / ``/graph-detail.json`` / ``/graph.json``
- ``GET /graph-distribution.json`` (per-word meaning distribution, 3.0)
- ``GET /api/health``, ``/api/version``, ``/api/words``, ``/api/word/{lemma}``
- ``GET /api/cq/01`` … ``/api/cq/15`` (the competency questions)
- ``GET /api/metrics/…`` (multi-group metrics, 3.0)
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
``WD_RATE_LIMIT`` (60), ``WD_RATE_LIMIT_WINDOW_S`` (60)
    Requests per client per window on ``/api/*``; ``0`` disables.
    Enforced in ``security_middleware.py`` together with the security
    headers.
``WD_DEV_ADMIN_TOKEN``
    Enables ``/graph-distribution.json?refresh=1&token=…``.
``WD_VERSION_EXPOSE_COMMIT``
    Set to ``1`` to include the git commit in ``/api/version``.
``WD_SPARQL_TRACE``
    Query trace log, see ``sparql_trace.py``.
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
import hmac
import json
import logging
import os
import subprocess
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
from trails.sdk import Context, HTTPAdapter, MCPServer, capability

import guards
import security_middleware
import sparql_worker
from loader import kg_handle
from capabilities import competency as _cq
from capabilities import metrics_multi_group as _m3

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

# The meaning-distribution document (3.0).  Kept outside the frozen state
# because an operator can rebuild it at run time (``?refresh=1``).
_DISTRIBUTION_META = {"version": "3.0-M8"}
_distribution: _Body | None = None
_distribution_lock = threading.Lock()


def _kg(trace: str = "") -> Any:
    """Return a Trails KG handle on the shared kernel store."""
    return kg_handle(trace)


def merge_full(core: dict, detail: dict) -> dict:
    """Return the ``graph.json`` document: core with per-word detail merged in."""
    full = dict(core)
    full["words"] = [{**word, **detail.get(word["id"], {})} for word in core["words"]]
    return full


def build_graph_distribution(kg: Any) -> dict:
    """Build the per-word meaning-distribution document.

    W5 (W9): cached at bootstrap so the endpoint never re-runs ~50 SPARQL
    queries per request. The body that previously lived inside the
    ``serve_graph_distribution`` route handler now executes ONCE during
    ``_bootstrap()`` and can be re-built on demand via the admin-gated
    ``?refresh=1`` query parameter.

    Parameters
    ----------
    kg
        A Trails KG handle on the loaded kernel store.
    """
    from capabilities import metrics_multi_group as _m3
    from capabilities.competency import cq15_semantic_cemetery, stable_rows

    # Every result is put into a fixed order before it is read.  The lists
    # below keep the first label they see and follow the row order, and the
    # document is published as a snapshot that must not change between builds.
    # Discover all words that have any attribution OR any memetic event.
    # Memetic events (M8) attach drift:affectsWord; without this fork,
    # words like 'based' would carry an event but never surface here.
    word_rows = stable_rows(kg.query("""
PREFIX drift: <https://w3id.org/word-drift/ontology#>
SELECT DISTINCT ?wordIri ?writtenForm
WHERE {
  ?wordIri drift:writtenForm ?writtenForm .
  {
    ?ma a drift:MeaningAttribution ;
        drift:attributesWord ?wordIri .
  } UNION {
    VALUES ?evType {
      drift:MemeticMutation drift:IronicAppropriation
      drift:CopypastaCrystallisation drift:SignallingCollapse
      drift:AlgorithmicAmplification
    }
    ?ev a ?evType ;
        drift:affectsWord ?wordIri .
  }
}
"""))

    doc: dict = {
        "words": {},
        "meta": dict(_DISTRIBUTION_META),
        "cemetery": cq15_semantic_cemetery(kg, threshold=0.30),
    }

    def _maybe_float(v: Any) -> float | None:
        try:
            return float(v) if v not in (None, "") else None
        except (TypeError, ValueError):
            return None

    for w_row in word_rows:
        word_iri = w_row.get("wordIri")
        written = str(w_row.get("writtenForm") or "")
        if not word_iri or not written:
            continue

        # Pull all attributions for this word. Region/platform are OPTIONAL.
        attr_rows = stable_rows(kg.query(f"""
PREFIX drift: <https://w3id.org/word-drift/ontology#>
PREFIX rdfs:  <http://www.w3.org/2000/01/rdf-schema#>
PREFIX skos:  <http://www.w3.org/2004/02/skos/core#>

SELECT ?ma ?senseIri ?senseGloss ?groupIri ?groupLabel ?groupKindLabel
       ?atYear ?weight ?regionIri ?regionLabel ?regionLat ?regionLon
       ?platformIri ?platformLabel ?platformKindLabel
WHERE {{
  ?ma a drift:MeaningAttribution ;
      drift:attributesWord <{word_iri}> ;
      drift:attributesSense ?senseIri ;
      drift:byGroup ?groupIri .
  OPTIONAL {{
    ?groupIri rdfs:label ?groupLabel .
    FILTER(LANG(?groupLabel) = "en" || LANG(?groupLabel) = "")
  }}
  OPTIONAL {{
    ?groupIri drift:groupKind ?gk .
    ?gk skos:prefLabel ?groupKindLabel .
    FILTER(LANG(?groupKindLabel) = "en" || LANG(?groupKindLabel) = "")
  }}
  OPTIONAL {{
    ?senseIri drift:gloss ?senseGloss .
    FILTER(LANG(?senseGloss) = "en" || LANG(?senseGloss) = "")
  }}
  OPTIONAL {{ ?ma drift:atYear ?atYear . }}
  OPTIONAL {{ ?ma drift:attributionWeight ?weight . }}
  OPTIONAL {{
    ?ma drift:inRegion ?regionIri .
    OPTIONAL {{
      ?regionIri rdfs:label ?regionLabel .
      FILTER(LANG(?regionLabel) = "en" || LANG(?regionLabel) = "")
    }}
    OPTIONAL {{ ?regionIri drift:regionLat ?regionLat . }}
    OPTIONAL {{ ?regionIri drift:regionLon ?regionLon . }}
  }}
  OPTIONAL {{
    ?ma drift:onPlatform ?platformIri .
    OPTIONAL {{
      ?platformIri rdfs:label ?platformLabel .
      FILTER(LANG(?platformLabel) = "en" || LANG(?platformLabel) = "")
    }}
    OPTIONAL {{
      ?platformIri drift:platformKind ?pk .
      ?pk skos:prefLabel ?platformKindLabel .
      FILTER(LANG(?platformKindLabel) = "en" || LANG(?platformKindLabel) = "")
    }}
  }}
}}
"""))

        senses_by_id: dict = {}
        groups_by_id: dict = {}
        regions_by_id: dict = {}
        platforms_by_id: dict = {}
        attributions: list = []

        for r in attr_rows:
            s_id = r.get("senseIri")
            g_id = r.get("groupIri")
            if not s_id or not g_id:
                continue
            senses_by_id.setdefault(s_id, {
                "id": s_id,
                "gloss": r.get("senseGloss") or "",
            })
            groups_by_id.setdefault(g_id, {
                "id": g_id,
                "label": r.get("groupLabel") or "",
                "kind": r.get("groupKindLabel") or "",
            })
            region_id = r.get("regionIri") or None
            if region_id:
                regions_by_id.setdefault(region_id, {
                    "id": region_id,
                    "label": r.get("regionLabel") or "",
                    "lat": _maybe_float(r.get("regionLat")),
                    "lon": _maybe_float(r.get("regionLon")),
                })
            platform_id = r.get("platformIri") or None
            if platform_id:
                platforms_by_id.setdefault(platform_id, {
                    "id": platform_id,
                    "label": r.get("platformLabel") or "",
                    "kind": r.get("platformKindLabel") or "",
                })
            y_raw = r.get("atYear")
            try:
                year = int(str(y_raw)[:4]) if y_raw else None
            except (TypeError, ValueError):
                year = None
            try:
                weight = float(r.get("weight")) if r.get("weight") else 1.0
            except (TypeError, ValueError):
                weight = 1.0
            attributions.append({
                "sense": s_id,
                "group": g_id,
                "region": region_id,
                "platform": platform_id,
                "year": year,
                "weight": weight,
            })

        # Memetic events for this word (M8).
        memetic_rows = stable_rows(kg.query(f"""
PREFIX drift: <https://w3id.org/word-drift/ontology#>
PREFIX rdfs:  <http://www.w3.org/2000/01/rdf-schema#>

SELECT ?ev ?evType ?year ?platformIri ?platformLabel ?artefact ?signal
WHERE {{
  VALUES ?evType {{
    drift:MemeticMutation drift:IronicAppropriation
    drift:CopypastaCrystallisation drift:SignallingCollapse
    drift:AlgorithmicAmplification
  }}
  ?ev a ?evType ;
      drift:affectsWord <{word_iri}> .
  OPTIONAL {{ ?ev drift:driftYear ?year . }}
  OPTIONAL {{
    ?ev drift:originPlatform ?platformIri .
    OPTIONAL {{
      ?platformIri rdfs:label ?platformLabel .
      FILTER(LANG(?platformLabel) = "en" || LANG(?platformLabel) = "")
    }}
  }}
  OPTIONAL {{ ?ev drift:sourceArtefact ?artefact . }}
  OPTIONAL {{ ?ev drift:amplificationSignal ?signal . }}
}}
"""))
        memetic_events = []
        seen_events: set = set()
        for mr in memetic_rows:
            ev_id = mr.get("ev")
            if not ev_id or ev_id in seen_events:
                continue
            seen_events.add(ev_id)
            y_raw = mr.get("year")
            try:
                ev_year = int(str(y_raw)[:4]) if y_raw else None
            except (TypeError, ValueError):
                ev_year = None
            ev_type = (mr.get("evType") or "").split("#")[-1]
            memetic_events.append({
                "id": ev_id,
                "type": ev_type,
                "year": ev_year,
                "originPlatform": mr.get("platformIri") or None,
                "originPlatformLabel": mr.get("platformLabel") or "",
                "sourceArtefact": mr.get("artefact") or None,
                "amplificationSignal": mr.get("signal") or None,
            })
        memetic_events.sort(key=lambda e: (e["year"] is None, e["year"] or 0, e["id"]))

        doc["words"][word_iri] = {
            "id": word_iri,
            "writtenForm": written,
            "senses": list(senses_by_id.values()),
            "groups": list(groups_by_id.values()),
            "regions": list(regions_by_id.values()),
            "platforms": list(platforms_by_id.values()),
            "attributions": attributions,
            "metrics": _m3.metric_timeline(kg, word=written),
            "emotional_drift": _m3.emotional_drift(kg, word=written),
            "memetic_events": memetic_events,
        }

    return doc


def rebuild_distribution() -> _Body:
    """Build the meaning-distribution document and cache its serialised form."""
    global _distribution
    with _distribution_lock:
        _distribution = _Body.of(build_graph_distribution(_kg("distribution")))
        return _distribution


def _prepare_runtime() -> None:
    """Checks and hooks that must be in place before the first query runs."""
    # A Trails version outside the declared range stops a production start;
    # in development it is logged and the start continues (trails_compat.py).
    from trails_compat import enforce

    enforce()

    # Query trace, switched on by WD_SPARQL_TRACE; a no-op otherwise.  A
    # trace that cannot be installed must not keep the server from starting.
    try:
        from sparql_trace import install

        install()
    except Exception as exc:  # noqa: BLE001
        logger.warning("sparql_trace install skipped: %s", exc)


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
        _prepare_runtime()
        load_all_ttl()
        core, detail = split_document(build_graph_document(_kg("bootstrap")))
        full = merge_full(core, detail)

        words_by_form: dict[str, list[dict]] = {}
        for word in full["words"]:
            words_by_form.setdefault(word["writtenForm"].casefold(), []).append(word)

        # Built once here so the endpoint never runs its queries per request.
        # The explorer works without it, so a failure is logged, not fatal.
        try:
            rebuild_distribution()
        except Exception as exc:  # noqa: BLE001
            global _distribution
            logger.warning("graph-distribution bootstrap failed: %s", exc)
            _distribution = _Body.of(
                {"words": {}, "meta": dict(_DISTRIBUTION_META), "cemetery": []}
            )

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
        # Built here, not taken from the cache: a start-up failure leaves an
        # empty document in the cache, and that must not become the snapshot.
        "graph-distribution.json": _Body.of(
            build_graph_distribution(_kg("export"))
        ).raw,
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


def _git(*args: str) -> str:
    """Output of a git command in the source tree, or "" (no git, no checkout)."""
    try:
        return subprocess.check_output(
            ["git", *args],
            cwd=Path(__file__).resolve().parent,
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=5,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def version_payload() -> dict:
    """Version strings for the site footers and citation blocks.

    The ontology version comes from ``owl:versionInfo`` in the loaded data,
    the release tag from git when the server runs from a checkout.
    """
    _bootstrap()
    ontology_version = ""
    try:
        rows = _kg("version").query(
            "SELECT ?v WHERE { "
            "<https://w3id.org/word-drift/ontology#> "
            "<http://www.w3.org/2002/07/owl#versionInfo> ?v }"
        )
        for row in rows:
            if row.get("v"):
                ontology_version = str(row["v"])
                break
    except Exception as exc:  # noqa: BLE001 - the version is informational
        logger.warning("ontology version not readable: %s", exc)

    release_tag = _git("describe", "--tags", "--abbrev=0", "--always")
    try:
        from trails_compat import check_trails

        trails_compat = check_trails().as_dict()
    except Exception as exc:  # noqa: BLE001
        trails_compat = {
            "required": "",
            "installed": "<unknown>",
            "satisfied": False,
            "note": str(exc)[:200],
        }

    payload = {
        "ontology": ontology_version,
        "release": release_tag,
        "schemaLabel": "Schema v" + ontology_version if ontology_version else "Schema",
        "releaseLabel": release_tag or "unreleased",
        "citationVersion": release_tag
        or ("ontology " + ontology_version if ontology_version else "untagged"),
        "trails": trails_compat,
    }
    # The commit hash tells a visitor exactly which build runs; opt in.
    if os.environ.get("WD_VERSION_EXPOSE_COMMIT", "").strip().lower() in {"1", "true", "yes", "on"}:
        payload["commit"] = _git("rev-parse", "--short", "HEAD")
    return payload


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


# -- 3.0: multi-group questions and metrics -----------------------------------


@capability("cq_groups_attributing_word")
def cq_groups_attributing_word(
    ctx: Context, word: str = "Querdenker", year: int | None = None,
) -> list[dict]:
    """CQ13 (3.0): Per-group sense attributions for a word."""
    _bootstrap()
    return _cq.cq13_groups_attributing_word(ctx.kg, word=word, year=year)


@capability("cq_region_distribution")
def cq_region_distribution(
    ctx: Context, word: str = "woke", year: int | None = None,
) -> list[dict]:
    """CQ14 (3.0/M5): Per-region sense weights for a word."""
    _bootstrap()
    return _cq.cq14_region_distribution(ctx.kg, word=word, year=year)


@capability("cq_semantic_cemetery")
def cq_semantic_cemetery(ctx: Context, threshold: float = 0.30) -> list[dict]:
    """CQ15 (3.0/M8): Words whose historical primary sense is now marginal."""
    _bootstrap()
    return _cq.cq15_semantic_cemetery(ctx.kg, threshold=threshold)


@capability("metric_semantic_entropy")
def metric_semantic_entropy(
    ctx: Context, word: str = "Querdenker", year: int | None = None,
) -> dict:
    """Shannon entropy of the sense distribution for a word."""
    _bootstrap()
    return _m3.semantic_entropy(ctx.kg, word=word, year=year)


@capability("metric_semantic_fragmentation")
def metric_semantic_fragmentation(
    ctx: Context, word: str = "Querdenker", year: int | None = None,
) -> dict:
    """Gini-Simpson fragmentation over the (group, sense) grid."""
    _bootstrap()
    return _m3.semantic_fragmentation_index(ctx.kg, word=word, year=year)


@capability("metric_group_divergence")
def metric_group_divergence(
    ctx: Context, word: str = "Querdenker", year: int | None = None,
) -> dict:
    """Pairwise JSD between group sense-distributions for a word."""
    _bootstrap()
    return _m3.group_divergence(ctx.kg, word=word, year=year)


@capability("metric_platform_divergence")
def metric_platform_divergence(
    ctx: Context, word: str = "Querdenker", year: int | None = None,
) -> dict:
    """Pairwise JSD between platform sense-distributions for a word (M6)."""
    _bootstrap()
    return _m3.cross_platform_distance(ctx.kg, word=word, year=year)


@capability("metric_emotional_drift")
def metric_emotional_drift(ctx: Context, word: str = "Querdenker") -> dict:
    """Per-group, per-year (weighted) mean valence + deltas (M7)."""
    _bootstrap()
    return _m3.emotional_drift(ctx.kg, word=word)


@capability("metric_timeline")
def metric_timeline(ctx: Context, word: str = "Querdenker") -> list[dict]:
    """Per-year snapshot of all three M3 metrics for a word."""
    _bootstrap()
    return _m3.metric_timeline(ctx.kg, word=word)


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
    adapter = HTTPAdapter(
        MCPServer(name="word-drift", version="0.1.0"),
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

    # Security headers, CORS strip, asset caching and the /api/* rate limit.
    # Installed before the routes so it also wraps the adapter's own routes
    # and the static mount.  Not optional: without it the server would run
    # unthrottled and without a content security policy.
    security_middleware.install(http_app)

    http_app.add_middleware(GZipMiddleware, minimum_size=1024)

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
        return await call_next(request)

    # -- explorer documents ---------------------------------------------------

    def serve_body(name: str, request: Request) -> Response:
        return respond(_bootstrap().bodies[name], request)

    def respond(body: _Body, request: Request) -> Response:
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

    @http_app.get("/graph-distribution.json", response_model=None)
    def serve_graph_distribution(
        request: Request,
        refresh: int = Query(default=0, ge=0, le=1),
        token: str = Query(default="", max_length=256),
    ):
        """Per-word meaning distribution (3.0), served from the cache built at start.

        ``?refresh=1&token=<WD_DEV_ADMIN_TOKEN>`` rebuilds it without a
        restart.  Without ``WD_DEV_ADMIN_TOKEN`` in the environment a
        refresh is refused.
        """
        if refresh:
            admin_token = os.environ.get("WD_DEV_ADMIN_TOKEN", "").strip()
            if not admin_token:
                return JSONResponse(
                    {"error": "refresh disabled: WD_DEV_ADMIN_TOKEN is not set"},
                    status_code=403,
                )
            if not hmac.compare_digest(token.encode(), admin_token.encode()):
                return JSONResponse({"error": "invalid admin token"}, status_code=403)
            return respond(rebuild_distribution(), request)
        _bootstrap()
        return respond(_distribution or rebuild_distribution(), request)

    # -- word-drift API ---------------------------------------------------------

    # Computed once per application: it shells out to git.
    version_cache: dict = {}

    @http_app.get("/api/version", response_model=None)
    def api_version():
        """Version strings for the site footers and citation blocks."""
        if not version_cache:
            version_cache.update(version_payload())
        return version_cache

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

    # -- 3.0: multi-group questions and metrics ----------------------------------

    def word_param(default: str):
        return Query(default=default, min_length=1, max_length=200)

    def year_param():
        return Query(default=None, ge=_cq.YEAR_MIN, le=_cq.YEAR_MAX)

    @http_app.get("/api/cq/13", response_model=None, summary="CQ13: Per-group sense attributions for a word.")
    def api_cq13(word: str = word_param("Querdenker"), year: int | None = year_param()):
        return _cq.cq13_groups_attributing_word(_kg(), word=word, year=year)

    @http_app.get("/api/cq/14", response_model=None, summary="CQ14: Per-region sense weights for a word.")
    def api_cq14(word: str = word_param("woke"), year: int | None = year_param()):
        return _cq.cq14_region_distribution(_kg(), word=word, year=year)

    @http_app.get("/api/cq/15", response_model=None, summary="CQ15: Words whose historical primary sense is now marginal.")
    def api_cq15(threshold: float = Query(default=0.30, ge=0.0, le=1.0)):
        return _cq.cq15_semantic_cemetery(_kg(), threshold=threshold)

    @http_app.get("/api/metrics/entropy", response_model=None)
    def api_metric_entropy(word: str = word_param("Querdenker"), year: int | None = year_param()):
        """Semantic entropy of the sense distribution for a word."""
        return _m3.semantic_entropy(_kg(), word=word, year=year)

    @http_app.get("/api/metrics/fragmentation", response_model=None)
    def api_metric_fragmentation(word: str = word_param("Querdenker"), year: int | None = year_param()):
        """Gini-Simpson fragmentation over the (group, sense) grid."""
        return _m3.semantic_fragmentation_index(_kg(), word=word, year=year)

    @http_app.get("/api/metrics/divergence", response_model=None)
    def api_metric_divergence(word: str = word_param("Querdenker"), year: int | None = year_param()):
        """Pairwise Jensen-Shannon divergence between group sense-distributions."""
        return _m3.group_divergence(_kg(), word=word, year=year)

    @http_app.get("/api/metrics/platform-divergence", response_model=None)
    def api_metric_platform_divergence(word: str = word_param("Querdenker"), year: int | None = year_param()):
        """Pairwise Jensen-Shannon divergence between platform sense-distributions."""
        return _m3.cross_platform_distance(_kg(), word=word, year=year)

    @http_app.get("/api/metrics/emotional-drift", response_model=None)
    def api_metric_emotional_drift(word: str = word_param("Querdenker")):
        """Per-group, per-year valence trajectory and deltas."""
        return _m3.emotional_drift(_kg(), word=word)

    @http_app.get("/api/metrics/timeline", response_model=None)
    def api_metric_timeline(word: str = word_param("Querdenker")):
        """Per-year snapshot of entropy, fragmentation and divergence for a word."""
        return _m3.metric_timeline(_kg(), word=word)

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
