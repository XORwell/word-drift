"""The SPARQL worker processes: answers, limits and recovery.

These tests start real worker processes, each of which loads the dataset
(a few seconds), so the pools are shared per module where possible.
"""
from __future__ import annotations

import os
import signal
import threading
import time

import pytest

import guards
import sparql_worker

# Joins every triple with every other one: billions of rows.
CROSS_PRODUCT = "?a ?b ?c . ?d ?e ?f . ?g ?h ?i"
COUNT_ALL = "SELECT (COUNT(*) AS ?n) WHERE { ?s ?p ?o }"


@pytest.fixture(scope="module")
def pool():
    worker_pool = sparql_worker.WorkerPool(1, timeout_s=2, memory_mb=256)
    yield worker_pool
    worker_pool.close()


def _pid(worker_pool) -> int:
    return worker_pool._workers[0]._process.pid


def test_worker_answers_from_its_own_copy_of_the_dataset(pool, state):
    rows, total = pool.execute(COUNT_ALL, 10)
    assert total == 1
    assert int(rows[0]["n"]) == state.triples
    assert _pid(pool) != os.getpid()


def test_rows_are_capped_inside_the_worker(pool):
    rows, total = pool.execute(
        "SELECT ?s WHERE { ?s a <https://w3id.org/word-drift/ontology#Word> }", 7
    )
    assert len(rows) == 7
    assert total > 1000


def test_store_errors_come_back_as_rejections(pool):
    with pytest.raises(guards.SparqlRejected) as excinfo:
        pool.execute("SELECT ?s WHERE { ?s ?p }", 10)
    assert excinfo.value.status == 400
    rows, _total = pool.execute("ASK { ?s ?p ?o }", 10)
    assert rows == [{"_boolean": True}]


def test_a_worker_that_died_is_replaced(pool):
    pool.execute("ASK { ?s ?p ?o }", 10)
    old_pid = _pid(pool)
    os.kill(old_pid, signal.SIGKILL)
    pool._workers[0]._process.join(timeout=5)
    rows, _total = pool.execute("ASK { ?s ?p ?o }", 10)
    assert rows == [{"_boolean": True}]
    assert _pid(pool) != old_pid


def test_runaway_query_is_stopped_at_the_time_limit(pool):
    pool.execute("ASK { ?s ?p ?o }", 10)
    old_pid = _pid(pool)
    outcome: dict = {}

    def run_forever():
        started = time.monotonic()
        try:
            pool.execute(f"SELECT (COUNT(*) AS ?n) WHERE {{ {CROSS_PRODUCT} }}", 10)
        except guards.SparqlRejected as exc:
            outcome["status"] = exc.status
        outcome["seconds"] = time.monotonic() - started

    thread = threading.Thread(target=run_forever)
    thread.start()
    time.sleep(0.3)
    # The only worker is busy: a second caller is turned away, not queued.
    with pytest.raises(guards.SparqlRejected) as excinfo:
        pool.execute("ASK { ?s ?p ?o }", 10)
    assert excinfo.value.status == 503
    thread.join(timeout=30)

    assert outcome["status"] == 504
    assert outcome["seconds"] < 10
    # The stopped worker was replaced and answers again.
    rows, _total = pool.execute("ASK { ?s ?p ?o }", 10)
    assert rows == [{"_boolean": True}]
    assert _pid(pool) != old_pid


@pytest.mark.skipif(
    not os.path.exists("/proc/self/statm"), reason="memory limit needs /proc"
)
def test_query_that_outgrows_the_memory_limit_is_stopped():
    small = sparql_worker.WorkerPool(1, timeout_s=60, memory_mb=32)
    try:
        rows, _total = small.execute(COUNT_ALL, 10)
        assert rows
        with pytest.raises(guards.SparqlRejected) as excinfo:
            small.execute("SELECT * WHERE { ?a ?b ?c . ?d ?e ?f }", 10)
        assert excinfo.value.status == 422
        assert "32 MiB" in str(excinfo.value)
        rows, _total = small.execute("ASK { ?s ?p ?o }", 10)
        assert rows == [{"_boolean": True}]
    finally:
        small.close()


def test_closed_pool_rejects_queries():
    closed = sparql_worker.WorkerPool(1, timeout_s=1, memory_mb=64)
    closed.close()
    with pytest.raises(guards.SparqlRejected) as excinfo:
        closed.execute("ASK { ?s ?p ?o }", 10)
    assert excinfo.value.status == 503


def test_settings_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("WD_SPARQL_TIMEOUT", "3")
    monkeypatch.setenv("WD_SPARQL_MEMORY_MB", "128")
    assert sparql_worker.timeout_from_env() == 3
    assert sparql_worker.memory_from_env() == 128
    monkeypatch.setenv("WD_SPARQL_TIMEOUT", "0")
    with pytest.raises(ValueError):
        sparql_worker.timeout_from_env()
