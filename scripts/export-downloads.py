#!/usr/bin/env python3
"""Write the downloadable files of the site into ``site/downloads/``.

* ``claims-ledger.csv``: one row per causal hypothesis with its word,
  sense shift, proposed trigger, evidence types, confidence and sources,
  so every causal claim can be audited in a spreadsheet.
* ``words.csv``, ``triggers.csv``: the words and trigger events as tables.
* ``word-drift.ttl``, ``word-drift.nt``, ``word-drift.jsonld``: the whole
  dataset including the ontology, in three RDF serialisations.

The files are build products of ``ontology/``, ``examples/`` and
``data/`` and are not committed.  The GitHub Pages workflow and
``scripts/deploy-selfhost.sh`` run this script before publishing.

Needs rdflib only, not the Trails framework.

Usage:
    python scripts/export-downloads.py              # write site/downloads/
    python scripts/export-downloads.py --out DIR    # write somewhere else
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DRIFT = "https://w3id.org/word-drift/ontology#"
ONTOLEX_SENSE = "http://www.w3.org/ns/lemon/ontolex#sense"


def load():
    """Parse all Turtle sources into one graph.  A file that fails raises."""
    import rdflib

    from loader import source_files

    graph = rdflib.Graph()
    graph.bind("drift", DRIFT)
    graph.bind("wdr", "https://w3id.org/word-drift/resource/")
    for path in source_files(ROOT):
        graph.parse(path, format="turtle")
    return graph


def local(term) -> str:
    """The part of an IRI after the last ``/`` or ``#``; empty for None."""
    return str(term).rsplit("/", 1)[-1].rsplit("#", 1)[-1] if term else ""


def values(graph, subject, predicate, lang: str | None = None) -> list[str]:
    """Sorted values of *predicate* on *subject*, optionally in one language."""
    if subject is None:
        return []
    return sorted(
        str(o)
        for o in graph.objects(subject, predicate)
        if lang is None or getattr(o, "language", None) == lang
    )


def first(graph, subject, predicate, lang: str | None = None) -> str:
    """First value in sort order (in *lang* if there is one), or ``""``.

    A few subjects carry two values where one is expected (see
    ``scripts/check-data.py``).  Sorting makes the choice repeatable.
    """
    found = values(graph, subject, predicate, lang) or values(graph, subject, predicate)
    return found[0] if found else ""


def node(graph, subject, predicate):
    """First object in sort order as an rdflib term, or None."""
    if subject is None:
        return None
    found = sorted(graph.objects(subject, predicate), key=str)
    return found[0] if found else None


def claims_ledger(graph) -> list[dict[str, str]]:
    import rdflib

    drift = rdflib.Namespace(DRIFT)
    dct = rdflib.Namespace("http://purl.org/dc/terms/")
    prov = rdflib.Namespace("http://www.w3.org/ns/prov#")
    rows = []
    for hypothesis in sorted(graph.subjects(rdflib.RDF.type, drift.CausalHypothesis), key=str):
        event = node(graph, hypothesis, drift.aboutDrift)
        trigger = node(graph, hypothesis, drift.proposedTrigger)
        word = node(graph, event, drift.affectsWord)
        sources = sorted(graph.objects(hypothesis, drift.hasSource), key=str)
        rows.append({
            "hypothesis_id": local(hypothesis),
            "word": first(graph, word, drift.writtenForm),
            "language": first(graph, word, drift.language),
            "sense_from": first(graph, node(graph, event, drift.senseFrom), drift.gloss, "en"),
            "sense_to": first(graph, node(graph, event, drift.senseTo), drift.gloss, "en"),
            "drift_type": "; ".join(sorted(local(t) for t in graph.objects(event, drift.driftType))) if event else "",
            "drift_year": first(graph, event, drift.driftYear),
            "proposed_trigger": first(graph, trigger, rdflib.RDFS.label, "en"),
            "trigger_date": first(graph, trigger, drift.eventDate),
            "trigger_category": local(node(graph, trigger, drift.triggerCategory)),
            "wikidata_qid": local(node(graph, trigger, rdflib.OWL.sameAs)),
            "evidence_types": "; ".join(sorted(local(e) for e in graph.objects(hypothesis, drift.evidenceType))),
            "confidence": first(graph, hypothesis, drift.confidence),
            "source_urls": " | ".join(u for u in (first(graph, s, drift.sourceURL) for s in sources) if u),
            "source_titles": " | ".join(t for t in (first(graph, s, dct.title) for s in sources) if t),
            "attributed_to": local(node(graph, hypothesis, prov.wasAttributedTo)),
            "date": first(graph, hypothesis, dct.date),
        })
    return rows


def words_table(graph) -> list[dict[str, str]]:
    import rdflib

    drift = rdflib.Namespace(DRIFT)
    return [
        {
            "word_id": local(word),
            "written_form": first(graph, word, drift.writtenForm),
            "language": first(graph, word, drift.language),
            "n_senses": str(len(set(graph.objects(word, rdflib.URIRef(ONTOLEX_SENSE))))),
        }
        for word in sorted(graph.subjects(rdflib.RDF.type, drift.Word), key=str)
    ]


def triggers_table(graph) -> list[dict[str, str]]:
    import rdflib

    drift = rdflib.Namespace(DRIFT)
    return [
        {
            "trigger_id": local(trigger),
            "label": first(graph, trigger, rdflib.RDFS.label, "en"),
            "event_date": first(graph, trigger, drift.eventDate),
            "category": local(node(graph, trigger, drift.triggerCategory)),
            "wikidata_qid": local(node(graph, trigger, rdflib.OWL.sameAs)),
        }
        for trigger in sorted(graph.subjects(rdflib.RDF.type, drift.TriggerEvent), key=str)
    ]


def write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    if not rows:
        raise SystemExit(f"refusing to write an empty table: {path.name}")
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def export(out: Path) -> dict[str, int]:
    """Write all download files into *out*.  Returns the row and triple counts."""
    out.mkdir(parents=True, exist_ok=True)

    # The tables list instances only, and the ontology declares none, so
    # one graph serves both the tables and the dumps.
    full = load()
    ledger = claims_ledger(full)
    words = words_table(full)
    triggers = triggers_table(full)
    write_csv(out / "claims-ledger.csv", ledger)
    write_csv(out / "words.csv", words)
    write_csv(out / "triggers.csv", triggers)

    full.serialize(destination=str(out / "word-drift.ttl"), format="turtle")
    # Sorted lines, so two exports differ only where blank node labels do.
    lines = sorted(full.serialize(format="nt").splitlines())
    (out / "word-drift.nt").write_text("\n".join(l for l in lines if l) + "\n", encoding="utf-8")
    full.serialize(destination=str(out / "word-drift.jsonld"), format="json-ld", auto_compact=True)

    unsourced = [r for r in ledger if not r["source_urls"] and not r["source_titles"]]
    return {
        "hypotheses": len(ledger),
        "unsourced": len(unsourced),
        "words": len(words),
        "triggers": len(triggers),
        "triples": len(full),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--out", type=Path, default=ROOT / "site" / "downloads")
    args = parser.parse_args()

    counts = export(args.out)
    print(f"claims-ledger.csv: {counts['hypotheses']} causal hypotheses ({counts['unsourced']} without a source)")
    print(f"words.csv: {counts['words']} | triggers.csv: {counts['triggers']}")
    print(f"word-drift.ttl / .nt / .jsonld: {counts['triples']} triples including the ontology")
    for path in sorted(args.out.iterdir()):
        print(f"  {path.stat().st_size:>10,}  {path.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
