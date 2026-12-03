"""guards.py: the SPARQL guard and the rate limiter, without HTTP."""
from __future__ import annotations

import threading

import pytest

import guards


class _RecordingKG:
    def __init__(self, rows=None) -> None:
        self.queries: list[str] = []
        self._rows = rows if rows is not None else [{"n": "1"}]

    def query(self, sparql: str):
        self.queries.append(sparql)
        return list(self._rows)


class _UnboundedKG(_RecordingKG):
    """Answers instantly and keeps no record (safe to share between threads)."""

    def query(self, sparql: str):
        return []


def test_default_prefixes_are_added_only_when_missing():
    query = "PREFIX drift: <urn:mine#>\nSELECT * WHERE { ?s a drift:Word ; rdfs:label ?l }"
    full = guards.with_default_prefixes(query)
    assert full.count("PREFIX drift:") == 1 and "<urn:mine#>" in full
    assert "PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>" in full
    assert full.endswith(query)


def test_valid_select_reaches_the_store_with_prefixes():
    kg = _RecordingKG()
    rows, total = guards.run_guarded_sparql(guards.in_process(kg), "SELECT ?w WHERE { ?w a drift:Word }")
    assert rows == [{"n": "1"}] and total == 1
    assert len(kg.queries) == 1 and "PREFIX drift:" in kg.queries[0]


@pytest.mark.parametrize("query", [
    "SELECT ?x WHERE { SERVICE <http://127.0.0.1:1/sparql> { ?x ?y ?z } }",
    "select ?x where { service silent <http://example.org/> { ?x ?y ?z } }",
    "INSERT DATA { <urn:a> <urn:b> <urn:c> }",
    "DELETE WHERE { ?s ?p ?o }",
    "LOAD <http://example.org/data.ttl>",
    "CONSTRUCT { ?s ?p ?o } WHERE { ?s ?p ?o }",
    "DESCRIBE <urn:a>",
    "not sparql at all",
    "",
    "   ",
])
def test_unsafe_or_invalid_queries_never_reach_the_store(query):
    kg = _RecordingKG()
    with pytest.raises(guards.SparqlRejected):
        guards.run_guarded_sparql(guards.in_process(kg), query)
    assert kg.queries == []


def test_overlong_query_is_rejected_with_413():
    with pytest.raises(guards.SparqlRejected) as excinfo:
        guards.run_guarded_sparql(guards.in_process(_RecordingKG()), "ASK { ?s ?p ?o } #" + "x" * guards.MAX_QUERY_CHARS)
    assert excinfo.value.status == 413


def test_rows_are_capped_and_total_reported(monkeypatch):
    monkeypatch.setenv("WD_SPARQL_MAX_ROWS", "3")
    kg = _RecordingKG(rows=[{"n": str(i)} for i in range(10)])
    rows, total = guards.run_guarded_sparql(guards.in_process(kg), "SELECT ?n WHERE { ?s ?p ?n }")
    assert len(rows) == 3 and total == 10


def test_endpoint_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("WD_SPARQL", "off")
    with pytest.raises(guards.SparqlRejected) as excinfo:
        guards.run_guarded_sparql(guards.in_process(_RecordingKG()), "ASK { ?s ?p ?o }")
    assert excinfo.value.status == 403


@pytest.mark.parametrize("setting, trails_env, expected", [
    (None, None, True),
    (None, "development", True),
    (None, "production", False),   # no timeout exists, so not on by default in production
    ("on", "production", True),
    ("off", "development", False),
])
def test_sparql_default_depends_on_environment(monkeypatch, setting, trails_env, expected):
    for name, value in (("WD_SPARQL", setting), ("TRAILS_ENV", trails_env)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    assert guards.sparql_enabled() is expected


def test_unknown_sparql_setting_is_an_error(monkeypatch):
    monkeypatch.setenv("WD_SPARQL", "maybe")
    with pytest.raises(ValueError, match="WD_SPARQL"):
        guards.sparql_enabled()


def test_validation_survives_concurrent_callers():
    """rdflib's parser breaks for good if two threads parse at once (see guards.py)."""
    queries = [
        "SELECT ?w WHERE { ?w a drift:Word } LIMIT 3",
        "ASK { ?s rdfs:label ?l FILTER(lang(?l) = 'en') }",
        "SELECT (COUNT(DISTINCT ?s) AS ?n) WHERE { ?s ?p ?o } GROUP BY ?p HAVING (COUNT(?o) > 1)",
        "SELECT ?s WHERE { { ?s a drift:Sense } UNION { ?s a drift:Word } OPTIONAL { ?s skos:note ?n } }",
    ]
    errors: list[Exception] = []
    start = threading.Barrier(8)

    def worker(index: int) -> None:
        start.wait(timeout=10)
        for round_number in range(5):
            try:
                guards.run_guarded_sparql(guards.in_process(_UnboundedKG()), queries[(index + round_number) % len(queries)])
            except Exception as exc:  # noqa: BLE001 - collected for the assertion
                errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not [e for e in errors if getattr(e, "status", None) != 503], errors[:3]
    # and the parser still works afterwards
    guards.run_guarded_sparql(guards.in_process(_RecordingKG()), "ASK { ?s ?p ?o }")


def test_store_errors_are_reported_as_rejections():
    class _FailingKG:
        def query(self, sparql):
            raise RuntimeError("store exploded")

    with pytest.raises(guards.SparqlRejected, match="store exploded"):
        guards.run_guarded_sparql(guards.in_process(_FailingKG()), "ASK { ?s ?p ?o }")
    # the slot was released: the next query runs
    guards.run_guarded_sparql(guards.in_process(_RecordingKG()), "ASK { ?s ?p ?o }")


def test_concurrent_queries_are_bounded(monkeypatch):
    """With every slot held by a running query, the next one gets a 503."""
    monkeypatch.setattr(guards, "_slots", threading.BoundedSemaphore(1))
    entered, release = threading.Event(), threading.Event()

    class _BlockingKG:
        def query(self, sparql):
            entered.set()
            assert release.wait(timeout=10)
            return []

    worker = threading.Thread(
        target=guards.run_guarded_sparql, args=(guards.in_process(_BlockingKG()), "ASK { ?s ?p ?o }")
    )
    worker.start()
    try:
        assert entered.wait(timeout=10)
        with pytest.raises(guards.SparqlRejected) as excinfo:
            guards.run_guarded_sparql(guards.in_process(_RecordingKG()), "ASK { ?s ?p ?o }")
        assert excinfo.value.status == 503
    finally:
        release.set()
        worker.join(timeout=10)
    # slot free again
    guards.run_guarded_sparql(guards.in_process(_RecordingKG()), "ASK { ?s ?p ?o }")


def test_rate_limiter_allows_then_blocks_then_recovers():
    limiter = guards.RateLimiter(max_requests=3, window_seconds=60)
    assert [limiter.check("a", now=t) for t in (0, 1, 2)] == [0, 0, 0]
    retry_after = limiter.check("a", now=3)
    assert 56 < retry_after <= 57          # the first hit leaves the window at t=60
    assert limiter.check("b", now=3) == 0  # other clients are unaffected
    assert limiter.check("a", now=60.5) == 0


def test_rate_limiter_zero_disables():
    limiter = guards.RateLimiter(max_requests=0)
    assert all(limiter.check("a", now=0) == 0 for _ in range(1000))


def test_rate_limiter_state_is_bounded():
    limiter = guards.RateLimiter(max_requests=5, window_seconds=60, max_clients=100)
    for i in range(1000):
        limiter.check(f"client-{i}", now=float(i) / 100)
    assert len(limiter._hits) <= 100


def test_bad_environment_value_is_an_error(monkeypatch):
    monkeypatch.setenv("WD_RATE_LIMIT", "lots")
    with pytest.raises(ValueError, match="WD_RATE_LIMIT"):
        guards.rate_limit_from_env()
