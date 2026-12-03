"""The explorer documents: contract (site/DATA-CONTRACT.md) and determinism."""
from __future__ import annotations

import json
import random

import app
import graph_builder

CORE_KEYS = {
    "meta", "driftTypes", "facets", "byDecadeType",
    "triggerImpact", "triggers", "driftEventsFlat", "words",
}
LIGHT_WORD_KEYS = {
    "id", "writtenForm", "language", "source", "quality", "sources",
    "driftTypeLabels", "yearStart", "yearEnd", "hasTrigger", "crossLingualOf",
}
DETAIL_KEYS = {"senses", "driftEvents", "frequencyObservations", "sources"}


def test_core_has_the_contract_keys(state):
    assert set(state.core) == CORE_KEYS
    assert state.core["words"], "the document should contain words"
    for word in state.core["words"]:
        assert set(word) == LIGHT_WORD_KEYS


def test_word_ids_are_unique_and_each_has_detail(state):
    ids = [w["id"] for w in state.core["words"]]
    assert len(ids) == len(set(ids)), "a word IRI must appear once"
    assert set(state.detail) == set(ids), "detail is keyed by exactly the word IRIs"
    for entry in state.detail.values():
        assert set(entry) == DETAIL_KEYS


def test_meta_counts_match_the_document(state):
    meta = state.core["meta"]
    assert meta["words"] == len(state.core["words"])
    assert meta["triggers"] == len(state.core["triggers"])
    assert meta["driftEvents"] == len(state.core["driftEventsFlat"])
    assert meta["rawWordNodes"] - meta["mergedDuplicates"] == meta["words"]
    assert sum(meta["byLanguage"].values()) == meta["words"]


def test_full_document_merges_detail_into_words(state):
    assert len(state.full["words"]) == len(state.core["words"])
    for word in state.full["words"]:
        assert LIGHT_WORD_KEYS | DETAIL_KEYS == set(word)


def test_every_trigger_has_a_category_label(state):
    unlabelled = [t["id"] for t in state.core["triggers"] if not t["category"]]
    assert not unlabelled, f"triggers without category label: {unlabelled[:5]}"


def test_drift_type_facet_uses_declared_labels(state):
    declared = {dt["label"] for dt in state.core["driftTypes"]} | {"unknown"}
    undeclared = set(state.core["facets"]["driftType"]) - declared
    assert not undeclared, f"drift types missing from the taxonomy: {undeclared}"


class _ShuffledKG:
    """A KG stand-in that returns the real rows in a different order each time."""

    def __init__(self, kg, seed: int) -> None:
        self._kg = kg
        self._random = random.Random(seed)

    def query(self, sparql: str, **params):
        rows = list(self._kg.query(sparql, **params))
        self._random.shuffle(rows)
        return rows


def test_document_does_not_depend_on_row_order(kg, state):
    """SPARQL promises no order beyond ORDER BY; the published snapshot must not vary."""
    for seed in (1, 2):
        doc = graph_builder.build_graph_document(_ShuffledKG(kg, seed))
        core, detail = graph_builder.split_document(doc)
        assert core == state.core
        assert detail == state.detail


def test_distribution_document_does_not_depend_on_row_order(kg):
    """The 3.0 document is published as a snapshot too, floats included."""
    reference = app.build_graph_distribution(kg)
    assert reference["words"], "the document should contain words"
    assert reference["cemetery"], "the document should contain cemetery rows"
    expected = json.dumps(reference)
    for seed in (1, 2, 3):
        doc = app.build_graph_distribution(_ShuffledKG(kg, seed))
        assert json.dumps(doc) == expected


def test_source_and_quality_derivation():
    base = "https://w3id.org/word-drift/resource/"
    assert graph_builder.derive_source(base + "word-gfds-wort-2020") == "GfdS"
    assert graph_builder.derive_source(base + "word-owid-chillen") == "OWID"
    assert graph_builder.derive_source(base + "word-gay") == "Curated"
    assert graph_builder.derive_quality("Curated") == "high"
    assert graph_builder.derive_quality("DWUG") == "benchmark"
    assert graph_builder.derive_quality("Frequency") == "detected"
