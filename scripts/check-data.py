#!/usr/bin/env python3
"""Check the Turtle sources: SHACL conformance, lint and conflicting values.

Three checks over ``ontology/``, ``examples/`` and ``data/`` together:

1. SHACL: the merged graph must conform to the shapes in ``shapes/``.
   A violation fails the run.
2. Lint: invariants the shapes do not express (the v1 ``lint-data.py``
   checks).  In ``examples/`` and ``data/``: years written as
   ``xsd:gYear`` have four digits, no em-dashes, no two example files
   with the same name; in the graph: every causal hypothesis has a source
   and every trigger event a date.  A finding fails the run.
3. Conflicts: properties the ontology declares functional (or that the
   explorer shows as a single value) must not carry two different values
   on one subject.  These usually mean two source entries were given the
   same IRI.  They are listed as warnings; ``--strict`` makes them fail.

Usage:
    python scripts/check-data.py            # SHACL and lint must pass, conflicts listed
    python scripts/check-data.py --strict   # conflicts fail the run too
"""
from __future__ import annotations

import argparse
import collections
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DRIFT = "https://w3id.org/word-drift/ontology#"
RDFS_LABEL = "http://www.w3.org/2000/01/rdf-schema#label"

# (class local name, property IRI, language tag or None, description)
SINGLE_VALUED = (
    ("Word", DRIFT + "writtenForm", None, "written form"),
    ("Word", DRIFT + "language", None, "language"),
    ("Sense", DRIFT + "gloss", "en", "English gloss"),
    ("Sense", DRIFT + "firstAttested", None, "first attestation year"),
    ("Sense", DRIFT + "connotation", None, "connotation"),
    ("TriggerEvent", RDFS_LABEL, "en", "English label"),
    ("TriggerEvent", DRIFT + "eventDate", None, "event date"),
    ("TriggerEvent", DRIFT + "triggerCategory", None, "category"),
    ("DriftEvent", DRIFT + "driftYear", None, "drift year"),
    ("DriftEvent", DRIFT + "affectsWord", None, "affected word"),
    ("CausalHypothesis", DRIFT + "proposedTrigger", None, "proposed trigger"),
    ("CausalHypothesis", DRIFT + "confidence", None, "confidence"),
)


def load_graphs():
    """Return ``(data, shapes)`` as rdflib graphs."""
    import rdflib

    from loader import source_files

    data = rdflib.Graph()
    for path in source_files(ROOT):
        data.parse(path, format="turtle")
    shapes = rdflib.Graph()
    for path in sorted((ROOT / "shapes").glob("*.ttl")):
        shapes.parse(path, format="turtle")
    return data, shapes


def shacl_violations(data, shapes) -> list[tuple[str, str, str]]:
    """Return ``(focus node, path, message)`` for every SHACL result."""
    import pyshacl
    import rdflib

    conforms, report, _text = pyshacl.validate(
        data, shacl_graph=shapes, inference="none", advanced=True
    )
    if conforms:
        return []
    sh = rdflib.Namespace("http://www.w3.org/ns/shacl#")
    results = []
    for result in report.subjects(rdflib.RDF.type, sh.ValidationResult):
        results.append((
            str(report.value(result, sh.focusNode)),
            str(report.value(result, sh.resultPath) or ""),
            str(report.value(result, sh.resultMessage) or ""),
        ))
    return sorted(results)


_SHORT_GYEAR = re.compile(r'"(\d{1,3})"\^\^xsd:gYear|inXSDgYear\s+"(\d{1,3})"')
_EM_DASH = "\u2014"


def lint(data) -> list[str]:
    """Return one message per finding of the lint checks (see module docstring)."""
    import rdflib

    from loader import source_files

    findings: list[str] = []
    example_names: dict[str, Path] = {}
    for path in source_files(ROOT):
        relative = path.relative_to(ROOT)
        if relative.parts[0] == "ontology":
            continue
        if relative.parts[0] == "examples":
            other = example_names.setdefault(path.stem, relative)
            if other != relative:
                findings.append(f"{relative}: same file name as {other}")
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if _SHORT_GYEAR.search(line):
                findings.append(f"{relative}:{number}: gYear with fewer than four digits")
            if _EM_DASH in line:
                findings.append(f"{relative}:{number}: em-dash")

    drift = rdflib.Namespace(DRIFT)
    for hypothesis in sorted(data.subjects(rdflib.RDF.type, drift.CausalHypothesis)):
        if (hypothesis, drift.hasSource, None) not in data:
            findings.append(f"{hypothesis}: causal hypothesis without drift:hasSource")
    for trigger in sorted(data.subjects(rdflib.RDF.type, drift.TriggerEvent)):
        if (trigger, drift.eventDate, None) not in data:
            findings.append(f"{trigger}: trigger event without drift:eventDate")
    return findings


def conflicts(data) -> list[tuple[str, str, list[str]]]:
    """Return ``(subject, description, values)`` for each conflicting property."""
    import rdflib

    found = []
    for class_name, prop, lang, description in SINGLE_VALUED:
        prop_ref = rdflib.URIRef(prop)
        for subject in set(data.subjects(rdflib.RDF.type, rdflib.URIRef(DRIFT + class_name))):
            values = {
                str(o)
                for o in data.objects(subject, prop_ref)
                if lang is None or getattr(o, "language", None) == lang
            }
            if len(values) > 1:
                found.append((str(subject), description, sorted(values)))
    return sorted(found)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--strict", action="store_true", help="conflicts fail the run")
    args = parser.parse_args()

    data, shapes = load_graphs()
    print(f"loaded {len(data)} triples, {len(shapes)} shape triples")

    violations = shacl_violations(data, shapes)
    if violations:
        by_message = collections.Counter((path, message) for _f, path, message in violations)
        print(f"SHACL: {len(violations)} violation(s)", file=sys.stderr)
        for (path, message), count in by_message.most_common():
            print(f"  {count:5}  {path}  {message}", file=sys.stderr)
        for focus, path, _message in violations[:20]:
            print(f"    e.g. {focus}  {path}", file=sys.stderr)
    else:
        print("SHACL: conforms")

    lint_findings = lint(data)
    if lint_findings:
        print(f"lint: {len(lint_findings)} finding(s)", file=sys.stderr)
        for finding in lint_findings[:50]:
            print(f"  {finding}", file=sys.stderr)
    else:
        print("lint: clean")

    found = conflicts(data)
    if found:
        print(f"conflicts: {len(found)} subject/property pair(s) with more than one value")
        for subject, description, values in found:
            print(f"  {subject.rsplit('/', 1)[-1]}: {description} = {values}")
    else:
        print("conflicts: none")

    if violations or lint_findings or (args.strict and found):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
