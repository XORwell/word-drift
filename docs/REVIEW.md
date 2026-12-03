# Peer-reviewer guide

This is a short guide for reviewers and reusers of WORD-DRIFT. It explains how
to audit a single causal claim, run the queries locally, check the quality
gates, find the per-claim provenance, and cite the resource. It is honest about
what the dataset does and does not establish.

WORD-DRIFT models lexical semantic change as RDF. Its novel layer is causal: a
reified `drift:CausalHypothesis` links a `drift:DriftEvent` to a real-world
`drift:TriggerEvent`, carrying a confidence and a typed evidence tier. A
hypothesis is a claim, not a fact; the whole point of this guide is that you can
check each one.

## 1. Audit a single causal claim

The fastest audit path is the claims ledger.

1. Open `site/downloads/claims-ledger.csv` (build it with `make downloads`, or
   download it from the site).
   One row is one `drift:CausalHypothesis`. Columns:
   `hypothesis_id, word, language, sense_from, sense_to, drift_type, drift_year,
   proposed_trigger, trigger_date, trigger_category, wikidata_qid,
   evidence_types, confidence, source_urls, source_titles, attributed_to, date`.
2. Pick a row. Read `sense_from` and `sense_to`: is this actually the shift the
   claim describes?
3. Follow every URL in `source_urls`. The sources are the evidence. Check that
   they support the claimed shift and the claimed trigger.
4. Read `evidence_types` against the five-rung ladder (weakest to strongest):
   Speculative, FrequencyCorrelation, ChangeSignalAlignment, LexicographicNote,
   ScholarlyAttestation. A LexicographicNote means a dictionary records the
   shift; it does not by itself establish the trigger as the cause.
5. Sanity-check `confidence` (0.0 to 1.0) against the evidence tier. A high
   confidence on a Speculative tier is a smell; flag it.
6. If `wikidata_qid` is present, confirm the trigger entity is the right one
   (the QID gate already filters categories, disambiguation pages, and deleted
   items; see below).

You can do the same audit directly in the graph. With the application running,
`/api/cq/02?word=<written form>` returns all hypotheses for one word, and
`/api/sparql` answers your own `SELECT` queries. The curated claims of version 1
are also available as nanopublications at tag `v1.0`
(`data/nanopub/word-drift-nanopubs.trig`).

## 2. Curated layer vs backbone layer

Two layers coexist and they pull in different directions; do not conflate them.

- **Curated causal layer.** Hand-annotated words chosen for sharp, datable
  triggers (eponyms, toponyms, brand-to-generic, event-driven pejoration). This
  is the layer the claims ledger and the paper are about. It is deliberately
  high-precision, not representative, and it is English-leaning.
- **Backbone / detected layer.** Words and drift events imported from DWUG,
  SemEval, DWDS, the OWID neologism dictionary and the words-of-the-year lists.
  These provide breadth and the gold-standard change signal, but most do not
  carry a curated causal hypothesis. The backbone is German-leaning.

In the data, curated entries carry richer provenance and a `quality` of `high`;
backbone entries are `benchmark` or `detected`. When you compute aggregate
statistics, separate the two layers or your numbers will average across two
different sampling regimes.

## 3. Run the competency questions

The 12 competency questions encode what the graph should be able to answer.
They live in `capabilities/competency.py`. With the application running
(`make run`), each one is a request:

```sh
curl http://127.0.0.1:8080/api/cq/01            # which event reframed the most words
curl "http://127.0.0.1:8080/api/cq/02?word=Querdenker"   # all causal hypotheses for one word
curl http://127.0.0.1:8080/api/cq/09            # drift events with more than one hypothesis
```

These three are the causal joins that pure detection datasets cannot answer.
`make test` runs all twelve against the loaded data.

Without the application you can load `site/downloads/word-drift.ttl` into rdflib
or any SPARQL endpoint. The original query files of version 1 are at tag `v1.0`
under `queries/competency/`.

## 4. Check the quality gates

```sh
make validate         # SHACL over shapes/*.ttl, data lint, no conflicting values
make test             # pytest: API, competency questions, data, limits
make check-snapshot   # the explorer data on the site matches the sources
make downloads        # rebuild claims-ledger.csv, the CSV tables and the RDF dumps
```

What the gates enforce:

- **SHACL** (`shapes/causal-hypothesis-shape.ttl`, `shapes/drift-event-shape.ttl`,
  `shapes/word-sense-shape.ttl`): every drift claim must cite a source; every
  hypothesis must carry a confidence and a typed evidence tier; drift types and
  trigger categories must be declared concepts. This is structural, not by
  convention.
- **Lint** (`scripts/check-data.py`): four-digit years, a source on every
  hypothesis, a date on every trigger, no two example files with the same name.
- **Conflicts**: the same script fails on a subject that carries two values
  where one is expected (two written forms, two event dates). This catches
  source entries that were given the same IRI.

The Wikidata link audit of version 1 (`scripts/audit-trigger-qids.py`) is not
part of the current build. It is available at tag `v1.0`.

## 5. Where per-claim provenance lives

- `site/downloads/claims-ledger.csv`: one auditable row per hypothesis with its
  source URLs.
- In the graph: `drift:hasSource` on every drift event and hypothesis, with
  `drift:sourceURL` and `dct:title` on the source.
- At tag `v1.0`: the manual verification notes (`data/reports/verify-chunk*.md`),
  the Wikidata audit (`data/reports/wikidata-audit.md`), the change-signal and
  recall checks, the data card (`docs/data-card.md`) and the inter-annotator
  agreement materials (`eval/iaa/`, summarised in `data/reports/iaa-pilot.md`).
  They describe the dataset as of version 1. Read the caveat on LLM annotation
  in section 6 before quoting an agreement number.

## 6. Limitations (read before reusing)

The data card of version 1 (`docs/data-card.md` at tag `v1.0`, section "Known
biases and limitations") states these in full. The short version:

- **Selection bias.** The curated layer favours words with sharp, datable
  triggers. It is a high-precision choice, not a representative sample. Roughly
  half the curated hypotheses are origin-type drifts (metonymization,
  broadening) because those carry the crispest triggers, and the set
  concentrates in 1500 to 1949.
- **Language imbalance.** The curated layer is English-leaning; the full dataset
  is German-leaning. Aggregate cross-lingual claims must account for this.
- **Evidence-tier imbalance.** LexicographicNote dominates the curated layer;
  the strongest reproducible tiers are sparse.
- **LLM annotation caveat.** Inter-annotator agreement was measured with LLM
  annotators as a reliability baseline, not human ground truth. A human round is
  the documented next step.
- **OWID import.** About half of the trigger events come from the import of the
  OWID neologism dictionary. Their labels were generated during the import, they
  carry no Wikidata link, and their date is the midpoint of the decade the
  dictionary assigns to the word (1995, 2004 or 2014), not the date of an event.
  Entries of different decades can share one trigger; it then carries the
  earliest of those decades.
- **Coarse old dates.** Very old senses use zero-padded `gYear` approximations
  and are coarse by design.

A causal hypothesis here is a structured, sourced claim with a confidence. It is
not a proof of causation. Treat the confidence and the evidence tier as part of
the claim, never as a guarantee.

## 7. How to cite

```bibtex
@misc{worddrift2026,
  title  = {{WORD-DRIFT}: A Knowledge Graph for Evidenced Causal
            Hypotheses in Lexical Semantic Change},
  author = {Nennemann, Christian},
  year   = {2026},
  url    = {https://github.com/XORwell/word-drift},
  note   = {Data: CC-BY 4.0; Code: MIT.}
}
```

Ontology, shapes and data are CC-BY 4.0 (`LICENSE-DATA`); code is MIT
(`LICENSE`). Source datasets keep their own terms, which `LICENSE-DATA` lists
per file.
