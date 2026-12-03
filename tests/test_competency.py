"""The twelve competency questions answer against the shipped dataset."""
from __future__ import annotations

import pytest

from capabilities import competency as cq

# (query function, keys every row may carry, minimum rows on the shipped data)
PLAIN = [
    (cq.cq03_drifttype_by_trigger, {"category", "driftType", "n"}),
    (cq.cq04_cross_lingual_same_direction,
     {"driftTypeLabel", "word1", "lang1", "year1", "word2", "lang2", "year2"}),
    (cq.cq05_connotation_reversed, {"word", "fromConn", "toConn", "year"}),
    (cq.cq07_speculative_only, {"hypothesis", "word", "confidence"}),
    (cq.cq08_strongest_evidence, {"word", "strongestTier"}),
    (cq.cq09_competing_hypotheses, {"word", "nTriggers", "minConf", "maxConf"}),
    (cq.cq10_sense_timeline, {"word", "year", "connotation", "gloss"}),
    (cq.cq11_reappropriation_words, {"word", "year", "triggerLabel", "confidence"}),
    (cq.cq12_provenance_completeness, {"word", "nSources", "sources"}),
]


@pytest.mark.parametrize("query, keys", PLAIN, ids=lambda v: getattr(v, "__name__", ""))
def test_plain_question_returns_rows_with_documented_keys(kg, query, keys):
    rows = query(kg)
    assert rows, "the shipped dataset should answer every competency question"
    for row in rows:
        assert set(row) <= keys


def test_cq01_ranks_triggers_and_honours_the_limit(kg):
    rows = cq.cq01_most_reframed(kg, limit=5)
    assert len(rows) == 5
    counts = [int(r["wordCount"]) for r in rows]
    assert counts == sorted(counts, reverse=True)
    assert len(cq.cq01_most_reframed(kg, limit=1)) == 1


@pytest.mark.parametrize("limit", [0, -1, cq.MAX_LIMIT + 1, "ten", None, True])
def test_cq01_rejects_out_of_range_limits(kg, limit):
    with pytest.raises(ValueError):
        cq.cq01_most_reframed(kg, limit=limit)


def test_cq02_finds_the_hypotheses_for_a_word(kg):
    rows = cq.cq02_hypotheses_for_word(kg, word="Querdenker")
    assert rows and {r["word"] for r in rows} == {"Querdenker"}
    assert all(0.0 <= float(r["confidence"]) <= 1.0 for r in rows)


@pytest.mark.parametrize("word", [
    'a"b',
    "back\\slash",
    'x") } UNION { ?w ?p ?word } #',
    "line\nbreak",
    "$word",
    "'; DROP ALL #",
])
def test_cq02_treats_the_word_as_data(kg, word):
    """Quotes and SPARQL syntax in the word are matched literally: no rows, no error."""
    assert cq.cq02_hypotheses_for_word(kg, word=word) == []


def test_cq06_filters_by_year_range(kg):
    rows = cq.cq06_triggers_in_date_range(kg, year_from=1960, year_to=1969)
    assert rows
    assert all(1960 <= int(r["year"]) <= 1969 for r in rows)


@pytest.mark.parametrize("years", [(999, 2000), (1900, 2201), ("1900 } #", 2000)])
def test_cq06_rejects_out_of_range_years(kg, years):
    with pytest.raises(ValueError):
        cq.cq06_triggers_in_date_range(kg, year_from=years[0], year_to=years[1])
