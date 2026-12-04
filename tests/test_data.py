"""The shipped dataset and the committed static snapshot."""
from __future__ import annotations

import csv
import importlib.util
import json

import pytest
from conftest import REPO_ROOT

import app


def _load_script(name: str):
    path = REPO_ROOT / "scripts" / name
    spec = importlib.util.spec_from_file_location(name.replace("-", "_").removesuffix(".py"), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def check():
    return _load_script("check-data.py")


@pytest.fixture(scope="module")
def graphs(check):
    return check.load_graphs()


# Gaps in the 3.0 data that the shapes report and that need a modelling
# decision, not a mechanical repair: (property, prefix of the node name).
#   hasEvidence      the DWUG ingest links its dataset with prov:wasDerivedFrom only
#   connotation      generated cluster and sketch senses carry none
#   attributesWord,  the Bundestag sketch points at wdr:word-Brandmauer and
#   attributesSense  wdr:sense-brandmauer-political, which no file defines
KNOWN_3_0_GAPS = {
    ("hasEvidence", "attrib-dwug-"),
    ("connotation", "sense-dwug-"),
    ("connotation", "sense-hn-"),
    ("attributesWord", "attrib-bundestag-"),
    ("attributesSense", "attrib-bundestag-"),
}


def _gap(violation: tuple[str, str, str]) -> tuple[str, str] | None:
    node, path = violation[0].rsplit("/", 1)[-1], violation[1].rsplit("#", 1)[-1]
    for known_path, prefix in KNOWN_3_0_GAPS:
        if path == known_path and node.startswith(prefix):
            return known_path, prefix
    return None


def test_dataset_conforms_to_the_shacl_shapes_outside_the_known_gaps(check, graphs):
    data, shapes = graphs
    violations = check.shacl_violations(data, shapes)
    unexpected = [v for v in violations if _gap(v) is None]
    assert not unexpected, f"{len(unexpected)} SHACL violations, e.g. {unexpected[:3]}"


def test_the_list_of_known_gaps_is_current(check, graphs):
    """A gap that was repaired must leave the list, so it cannot come back unseen."""
    data, shapes = graphs
    still_open = {_gap(v) for v in check.shacl_violations(data, shapes)} - {None}
    assert still_open == KNOWN_3_0_GAPS


def test_dataset_passes_the_lint_checks(check, graphs):
    findings = check.lint(graphs[0])
    assert not findings, f"{len(findings)} lint findings, e.g. {findings[:3]}"


def test_no_subject_carries_two_values_where_one_is_expected(check, graphs):
    found = check.conflicts(graphs[0])
    assert not found, f"{len(found)} conflicting values, e.g. {found[:3]}"


def test_conflict_check_reports_two_values(check):
    import rdflib

    drift = rdflib.Namespace(check.DRIFT)
    word = rdflib.URIRef("urn:test:word")
    merged = rdflib.Graph()
    merged.add((word, rdflib.RDF.type, drift.Word))
    merged.add((word, drift.writtenForm, rdflib.Literal("Aldi-[...]", lang="de")))
    merged.add((word, drift.writtenForm, rdflib.Literal("[...]-Aldi", lang="de")))
    assert check.conflicts(merged) == [("urn:test:word", "written form", ["Aldi-[...]", "[...]-Aldi"])]


def test_lint_reports_what_it_is_meant_to_catch(check, graphs, tmp_path, monkeypatch):
    import rdflib

    drift = rdflib.Namespace(check.DRIFT)
    broken = rdflib.Graph()
    broken.add((rdflib.URIRef("urn:test:hypothesis"), rdflib.RDF.type, drift.CausalHypothesis))
    broken.add((rdflib.URIRef("urn:test:trigger"), rdflib.RDF.type, drift.TriggerEvent))
    for folder in ("examples/de", "examples/en", "data"):
        (tmp_path / folder).mkdir(parents=True)
    (tmp_path / "examples/de/same.ttl").write_text('<urn:a> <urn:p> "87"^^xsd:gYear .\n')
    (tmp_path / "examples/en/same.ttl").write_text("# a comment \u2014 with an em-dash\n")
    monkeypatch.setattr(check, "ROOT", tmp_path)

    findings = "\n".join(check.lint(broken))
    assert "causal hypothesis without drift:hasSource" in findings
    assert "trigger event without drift:eventDate" in findings
    assert "gYear with fewer than four digits" in findings
    assert "em-dash" in findings
    assert "same file name" in findings


def test_download_export_matches_the_loaded_dataset(state, tmp_path):
    export = _load_script("export-downloads.py")
    counts = export.export(tmp_path)

    assert counts["triples"] == state.triples
    assert counts["words"] == state.core["meta"]["rawWordNodes"]
    assert counts["triggers"] == state.core["meta"]["triggers"]
    assert counts["hypotheses"] > 0
    assert counts["unsourced"] == 0

    with (tmp_path / "claims-ledger.csv").open(newline="", encoding="utf-8") as handle:
        ledger = list(csv.DictReader(handle))
    assert len(ledger) == counts["hypotheses"]
    assert len({row["hypothesis_id"] for row in ledger}) == len(ledger)
    assert all(row["word"] and row["proposed_trigger"] for row in ledger)

    triples = (tmp_path / "word-drift.nt").read_text(encoding="utf-8").splitlines()
    assert len(triples) == state.triples
    assert (tmp_path / "word-drift.ttl").stat().st_size > 1_000_000
    json.loads((tmp_path / "word-drift.jsonld").read_text(encoding="utf-8"))


def test_committed_snapshot_matches_a_fresh_build(state):
    """site/graph-*.json is what GitHub Pages serves; it must not lag the sources."""
    for name, fresh in app.explorer_documents().items():
        committed = (REPO_ROOT / "site" / name).read_bytes()
        assert committed == fresh, f"site/{name} is stale: run `make export` and commit"
