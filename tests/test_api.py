"""The HTTP surface: explorer documents, word API, SPARQL endpoint, CQ routes."""
from __future__ import annotations

import gzip
import json

import pytest
from starlette.testclient import TestClient

import app


def test_health_reports_dataset_counts(client, state):
    body = client.get("/api/health").json()
    assert body["status"] == "ok"
    assert body["triples"] == state.triples > 0
    assert body["words"] == len(state.core["words"])
    assert body["triggers"] == len(state.core["triggers"])
    assert body["drift_events"] == state.core["meta"]["driftEvents"] > 0


@pytest.mark.parametrize("path, key", [
    ("/graph-core.json", "core"), ("/graph-detail.json", "detail"), ("/graph.json", "full"),
])
def test_explorer_documents_are_served_compressed_with_validators(client, state, path, key):
    response = client.get(path, headers={"Accept-Encoding": "gzip"})
    assert response.status_code == 200
    assert response.headers["content-encoding"] == "gzip"
    assert response.headers["cache-control"] == "no-cache"
    assert response.json() == getattr(state, key)

    plain = client.get(path, headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in plain.headers
    assert plain.content == state.bodies[key].raw
    assert gzip.decompress(state.bodies[key].gz) == plain.content

    cached = client.get(path, headers={"If-None-Match": response.headers["etag"]})
    assert cached.status_code == 304 and cached.content == b""


def test_static_site_is_served_at_root(client):
    response = client.get("/")
    assert response.status_code == 200 and "<html" in response.text.lower()


def test_words_lists_light_objects_and_filters_by_language(client, state):
    everything = client.get("/api/words").json()
    assert everything == state.core["words"]
    german = client.get("/api/words", params={"language": "DE"}).json()
    assert german and {w["language"] for w in german} == {"de"}
    assert client.get("/api/words", params={"language": "xx"}).json() == []


def test_word_returns_full_detail_ignoring_case(client):
    matches = client.get("/api/word/QUERDENKER").json()
    assert [m["writtenForm"] for m in matches] == ["Querdenker"]
    assert matches[0]["senses"] and matches[0]["driftEvents"]


def test_word_unknown_is_404(client):
    assert client.get("/api/word/no-such-word-here").status_code == 404


def test_sparql_runs_the_readme_example_without_prefix_declarations(client):
    response = client.get(
        "/api/sparql", params={"query": "SELECT ?w WHERE { ?w a drift:Word } LIMIT 10"}
    )
    assert response.status_code == 200
    assert len(response.json()) == 10
    assert response.headers["x-total-rows"] == "10"


def test_sparql_post_accepts_a_query_body(client):
    response = client.post(
        "/api/sparql", content="ASK { ?w a drift:Word }",
        headers={"Content-Type": "application/sparql-query; charset=utf-8"},
    )
    assert response.status_code == 200 and response.json() == [{"_boolean": True}]
    wrong_type = client.post("/api/sparql", content="ASK { ?s ?p ?o }",
                             headers={"Content-Type": "text/plain"})
    assert wrong_type.status_code == 415


@pytest.mark.parametrize("query", [
    "SELECT ?x WHERE { SERVICE <http://127.0.0.1:1/sparql> { ?x ?y ?z } }",
    "INSERT DATA { <urn:a> <urn:b> <urn:c> }",
    "CONSTRUCT { ?s ?p ?o } WHERE { ?s ?p ?o } LIMIT 1",
    "SELEKT nonsense",
])
def test_sparql_rejects_federation_updates_and_garbage(client, state, query):
    response = client.get("/api/sparql", params={"query": query})
    assert response.status_code == 400 and "error" in response.json()
    assert client.get("/api/health").json()["triples"] == state.triples


def test_sparql_truncates_large_results(client):
    response = client.get("/api/sparql", params={"query": "SELECT ?s WHERE { ?s ?p ?o }"})
    assert response.status_code == 200
    assert response.headers["x-truncated"] == "true"
    assert len(response.json()) == 5000 < int(response.headers["x-total-rows"])


def test_sparql_can_be_disabled(client, monkeypatch):
    monkeypatch.setenv("WD_SPARQL", "off")
    assert client.get("/api/sparql", params={"query": "ASK { ?s ?p ?o }"}).status_code == 403


def test_sparql_capability_is_guarded_too(client):
    """/invoke reaches the same store; it must not bypass the guard."""
    response = client.post("/invoke/sparql_query", json={
        "query": "SELECT ?x WHERE { SERVICE <http://127.0.0.1:1/sparql> { ?x ?y ?z } }",
    })
    assert response.status_code == 200
    payload = json.loads(response.json()["content"][0]["text"])
    assert "SERVICE" in payload["error"]

    ok = client.post("/invoke/sparql_query", json={"query": "ASK { ?w a drift:Word }"})
    assert json.loads(ok.json()["content"][0]["text"]) == [{"_boolean": True}]


@pytest.mark.parametrize("number", [f"{n:02d}" for n in range(1, 13)])
def test_every_competency_route_answers(client, number):
    response = client.get(f"/api/cq/{number}")
    assert response.status_code == 200
    assert isinstance(response.json(), list) and response.json()


def test_competency_route_validates_parameters(client):
    assert client.get("/api/cq/01", params={"limit": -1}).status_code == 422
    assert client.get("/api/cq/01", params={"limit": 100000}).status_code == 422
    assert client.get("/api/cq/06", params={"year_from": 1, "year_to": 99999}).status_code == 422
    assert client.get("/api/cq/02", params={"word": 'a"b'}).json() == []
    assert client.get("/api/cq/13", params={"year": 5}).status_code == 422
    assert client.get("/api/cq/15", params={"threshold": 2}).status_code == 422
    assert client.get("/api/cq/16").status_code == 404


def test_competency_questions_are_capabilities_too(client):
    names = {c["name"] for c in client.get("/capabilities").json()}
    expected = {name for _n, name, _q, _s in app._PLAIN_CQS} | {
        "cq_most_reframed", "cq_hypotheses_for_word", "cq_triggers_in_date_range",
        "graph_core", "graph_detail", "graph_full", "health", "sparql_query",
        "cq_groups_attributing_word", "cq_region_distribution", "cq_semantic_cemetery",
        "metric_semantic_entropy", "metric_semantic_fragmentation",
        "metric_group_divergence", "metric_platform_divergence",
        "metric_emotional_drift", "metric_timeline",
    }
    assert expected <= names
    response = client.post("/invoke/cq_most_reframed", json={"limit": 2})
    assert len(json.loads(response.json()["content"][0]["text"])) == 2


def test_api_is_rate_limited_per_client_but_health_is_not(state, monkeypatch):
    monkeypatch.setenv("WD_RATE_LIMIT", "3")
    with TestClient(app.create_app()) as limited:
        statuses = [limited.get("/api/cq/02").status_code for _ in range(5)]
        assert statuses == [200, 200, 200, 429, 429]
        blocked = limited.get("/api/cq/02")
        assert int(blocked.headers["retry-after"]) >= 1
        assert all(limited.get("/api/health").status_code == 200 for _ in range(10))
        assert limited.get("/graph-core.json").status_code == 200


def test_trails_adapter_requires_the_token_when_one_is_set(state, monkeypatch):
    """With TRAILS_HTTP_TOKEN set, /invoke needs it; the public API does not."""
    monkeypatch.setenv("TRAILS_HTTP_TOKEN", "test-token-0123456789")
    with TestClient(app.create_app()) as secured:
        assert secured.post("/invoke/health", json={}).status_code == 401
        authorised = secured.post(
            "/invoke/health", json={}, headers={"Authorization": "Bearer test-token-0123456789"}
        )
        assert authorised.status_code == 200
        assert secured.get("/api/health").status_code == 200
        assert secured.get("/graph-core.json").status_code == 200


@pytest.mark.parametrize("path", ["/admin", "/admin/", "/admin/capabilities", "/admin/meta/whoami"])
def test_admin_panel_is_hidden_without_a_token(client, path):
    """Trails serves /admin unauthenticated when no token is set; we must not."""
    assert client.get(path).status_code == 404
    assert client.post(path, json={}).status_code == 404


def test_admin_panel_is_token_protected_when_enabled(state, monkeypatch):
    monkeypatch.setenv("TRAILS_ADMIN_TOKEN", "admin-token-0123456789")
    with TestClient(app.create_app()) as enabled:
        # Reaches Trails now. Whether the panel is mounted depends on
        # python-multipart, but it must never answer 200 without credentials.
        assert enabled.get("/admin/").status_code in {401, 403, 404}
        assert enabled.get("/api/health").status_code == 200
