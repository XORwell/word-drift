# WORD-DRIFT

<p align="center">
  <img src="docs/logo.png" alt="WORD-DRIFT Logo" width="300"/>
</p>

**A knowledge graph for lexical semantic change: words, senses, typed drift events, datable triggers and evidence-graded causal hypotheses. Served as a live API by an application built on [Trails](https://github.com/XORwell/trails).**

Explorer (static snapshot): <https://xorwell.github.io/word-drift>

---

## What is WORD-DRIFT?

WORD-DRIFT is an open knowledge graph modelling how words shift meaning over time — *Querdenker* from praise to slur, *funk* from bad smell to musical style. It documents typed drift events (pejoration, amelioration, broadening, narrowing, reappropriation …) and, uniquely, the **real-world trigger events** that caused each shift. These shifts are not mere lexicographic curiosities: if the words available in a language actively shape what speakers can think and perceive, then each drift event is a datable moment at which the shared cognitive scaffold of a community changes. The Tower of Babel is the mythological limit case — a shared vocabulary fractures and coordination collapses. Drift events are the small, localised Babel-moments that accumulate in living languages.

This repository is version 2: the dataset plus a [Trails](https://github.com/XORwell/trails) application that serves it. Version 1 (tag `v1.0`) was a static pipeline that exported JSON for the browser explorer and validated the RDF offline.

At startup the application

- loads the Turtle sources (`ontology/`, `examples/`, `data/`, about 50,000 triples) into an in-memory Oxigraph store through Trails, which takes about 5 seconds,
- builds the explorer documents once with SPARQL queries and serves them from memory,
- exposes the twelve competency questions, a word lookup and a guarded SPARQL endpoint under `/api/`,
- registers the same operations as Trails capabilities, so they are also available as MCP tools,
- serves the static explorer in `site/`.

The store is read-only at run time. The data changes by editing the Turtle files and restarting.

---

## Version 1 and version 2

| | v1 (`v1.0` tag) | v2 (this branch) |
|---|---|---|
| Storage | rdflib, in memory, at export time | Oxigraph, in memory, through the Trails kernel store |
| Server | static files | FastAPI application created by the Trails HTTP adapter |
| Explorer data | JSON files written by `viz/export.py` | built from SPARQL at startup; `site/graph-*.json` is a committed snapshot for GitHub Pages |
| SPARQL | none | `GET`/`POST /api/sparql`, `SELECT` and `ASK` only |
| Competency questions | `.rq` files | `GET /api/cq/01` to `/api/cq/12`, and MCP tools |
| Rate limiting | none | `/api/*`: 60 requests per client per minute (configurable) |
| Authentication | none | optional bearer token for the Trails adapter endpoints; the dataset endpoints are public |
| SHACL | offline script | offline script (`make validate`), also run by the tests |

---

## Layout

```
app.py                  Application: capabilities, routes, startup
loader.py               Loads the Turtle sources into the Trails kernel store
graph_builder.py        SPARQL queries that build the explorer documents
guards.py               SPARQL guard and rate limiter for the public endpoints
sparql_worker.py        Worker processes that run caller-supplied SPARQL under a time and memory limit
capabilities/           The twelve competency questions
models.py               Trails node types and shapes (schema declaration, see Limits)
ontology/               Seven Turtle modules (the drift: vocabulary)
shapes/                 SHACL shapes
examples/               Curated words with drift events and causal hypotheses
data/                   Imported data (GfdS, OWID, DWUG, SemEval, DWDS frequencies, Wikidata links)
site/                   Static explorer (D3) and its data snapshot
scripts/                Snapshot export, data checks, deployment helpers
tests/                  pytest suite
```

---

## Install

Requires Python 3.11 or newer.

word-drift needs the Trails framework, which is not on PyPI and is installed from its git repository. That repository is currently private, so the install only works with read access to it.

```bash
git clone https://github.com/XORwell/word-drift
cd word-drift
python -m venv .venv && . .venv/bin/activate

make install-dev                              # Trails from git, then the requirements
make install-dev TRAILS=../trails/python      # or: Trails from a local checkout

make run                                      # http://127.0.0.1:8080
```

Without Trails you can still browse the explorer, because `site/` is self-contained:

```bash
python -m http.server 8000 -d site            # http://127.0.0.1:8000
```

### Docker

```bash
GIT_TOKEN=<token with read access to Trails> docker compose build
docker compose up -d                          # http://127.0.0.1:8080
```

The token is passed as a BuildKit secret. It reaches git through a credential helper, so it ends up neither in an image layer nor in the build output. Once the Trails repository is public, an empty `GIT_TOKEN=` is enough.

The container runs as a non-root user with a read-only file system and is published on the loopback interface only.

---

## API

| Method | Path | Description |
|--------|------|-------------|
| GET | `/` | Static explorer |
| GET | `/graph-core.json` | Light first-paint document for the explorer |
| GET | `/graph-detail.json` | Per-word detail, keyed by word IRI |
| GET | `/graph.json` | Both merged into one document |
| GET | `/api/health` | `{"status":"ok","triples":N,"words":N,"triggers":N,"drift_events":N,"sparql":true}` |
| GET | `/api/words?language=de` | All words as light objects, optionally by language |
| GET | `/api/word/{lemma}` | Full detail for the word or words with that written form |
| GET | `/api/cq/01` to `/api/cq/12` | The competency questions (`01`: `limit`, `02`: `word`, `06`: `year_from`, `year_to`) |
| GET | `/api/sparql?query=…` | Read-only SPARQL, `SELECT` and `ASK` |
| POST | `/api/sparql` | The same, with the query as an `application/sparql-query` body |

The document shapes are described in [`site/DATA-CONTRACT.md`](site/DATA-CONTRACT.md). The three graph documents are served gzip-compressed with an `ETag`.

The Trails adapter adds its own endpoints, among them `/capabilities`, `POST /invoke/{capability}`, `POST /mcp`, `/graphql`, `/health` and `/metrics`.

### SPARQL

```bash
curl 'http://127.0.0.1:8080/api/sparql?query=SELECT+%3Fw+WHERE+%7B+%3Fw+a+drift%3AWord+%7D+LIMIT+10'
```

Common prefixes (`drift:`, `wdr:`, `ontolex:`, `rdfs:`, `skos:`, `owl:`, `dct:`, `prov:`, `time:`, `xsd:`) are predeclared. Rows come back as a JSON list of objects with plain string values. Results are cut off at 5,000 rows; `X-Total-Rows` and `X-Truncated` report the cut.

The endpoint rejects `SERVICE` (federation), updates, `CONSTRUCT` and `DESCRIBE`. A query is stopped after 10 seconds or when it needs more than 256 MiB. A variable named like a rejected keyword, for example `?service`, is rejected as well.

---

## Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `HOST` | `127.0.0.1` | Listen address for `python app.py` (the Docker image sets `0.0.0.0`) |
| `PORT` | `8080` | Listen port |
| `TRAILS_ENV` | `development` | `production` in the Docker image |
| `WD_SPARQL` | `on`, but `off` when `TRAILS_ENV=production` | Accept caller-supplied SPARQL |
| `WD_SPARQL_MAX_ROWS` | `5000` | Row limit per SPARQL answer |
| `WD_SPARQL_CONCURRENCY` | `2` | Caller-supplied queries that may run at the same time. Each one is a worker process with its own copy of the dataset (about 130 MB) |
| `WD_SPARQL_TIMEOUT` | `10` | Seconds after which a caller-supplied query is stopped |
| `WD_SPARQL_MEMORY_MB` | `256` | Memory a caller-supplied query may use before it is stopped (Linux) |
| `WD_RATE_LIMIT` | `60` | `/api/*` requests per client per minute, `0` disables |
| `TRAILS_HTTP_TOKEN` | unset | If set, the Trails adapter endpoints require `Authorization: Bearer <token>` |
| `TRAILS_ADMIN_TOKEN` | unset | Enables the Trails operator panel at `/admin`, protected by this token. Without a token `/admin` answers 404 |

### Running it on a public host

- Put a reverse proxy with TLS in front and keep the application on a private interface.
- The rate limiter keys on the client address. Behind a proxy, set `FORWARDED_ALLOW_IPS` to the proxy's address so uvicorn takes the client address from `X-Forwarded-For`. Otherwise all visitors share one limit.
- `WD_SPARQL` is off under `TRAILS_ENV=production` until you switch it on. Caller-supplied queries run in separate worker processes. A query that exceeds `WD_SPARQL_TIMEOUT` or `WD_SPARQL_MEMORY_MB` is stopped and answered with 504 or 422, and its worker is replaced, which takes a few seconds. A visitor can still keep the workers busy with such queries: that slows the SPARQL endpoint for others and uses up to `WD_SPARQL_CONCURRENCY` CPU cores, while the rest of the server keeps answering.
- Set `TRAILS_HTTP_TOKEN` if `/invoke`, `/mcp` and `/graphql` should not be public.

---

## Working on the data

```bash
make validate         # SHACL conformance and lint of all sources, plus a list of conflicting values
make test             # pytest (needs Trails)
make export           # rebuild site/graph-core.json and site/graph-detail.json
make check-snapshot   # fail if that snapshot is out of date
make downloads        # write the CSV and RDF files of the downloads page into site/downloads/
```

GitHub Pages serves `site/` as plain files and nothing rebuilds the snapshot on deploy. After a change to `ontology/`, `examples/`, `data/` or `graph_builder.py`, run `make export` and commit the result. The test suite fails while the snapshot is stale.

The files behind the downloads page (`site/downloads/`) are different: they are not committed. The Pages workflow and `scripts/deploy-selfhost.sh` build them from the Turtle sources on each deploy, which needs rdflib only.

---

## Ontology modules

The `drift:` vocabulary (in `ontology/`) covers:

1. **Lexical**: Word and Sense, aligned with OntoLex-Lemon
2. **Sense over time**: attestation intervals, connotation, frequency observations
3. **Drift event**: reified change event and a SKOS type taxonomy (valence, scope, mechanism, social pattern, neologism)
4. **Causation**: `drift:TriggerEvent`, datable and linkable to Wikidata, with a SKOS category scheme
5. **Provenance**: PROV-O based; SHACL requires a source on drift events and hypotheses
6. **Causal evidence**: `drift:CausalHypothesis`, causality as a graded, evidenced hypothesis rather than an asserted fact
7. **Annotations**: additional labels and comments for terms of the other modules, no new axioms

---

## Limits

- **Trails models are not connected to the data.** `models.py` declares node types and shapes, but Trails mints their class IRIs from the project name (`trails://word-drift/Word`) while the dataset uses `drift:Word`. The Trails ORM, the `/graphql` types and shape validation on write therefore see none of the loaded data. All reads go through SPARQL.
- **No writes, no persistence.** The store lives in memory and is rebuilt from the Turtle files at each start. Trails features that concern writes (validation on write, provenance of changes, time travel) are not exercised by this application.
- **SPARQL limits work per process, not per query plan.** The store cannot interrupt a query, so the limits are enforced by stopping a worker process, see "Running it on a public host". The competency questions and the explorer documents do not go through the workers.
- **The OWID import is coarser than the curated layer.** 339 of the 672 triggers come from the OWID import. Their labels were generated during the import ("1990s slang", "fashion trends"), they have no Wikidata link, and their date is the midpoint of the decade the dictionary assigns to the neologism (1995, 2004 or 2014), not the date of an event.
- **Conflicting values in the OWID import.** The import built IRIs from the lemma and from the generated trigger label. Two dictionary entries for one word, or two entries with the same trigger label, therefore became one node. `make validate` lists the 39 resulting cases of two values where one is expected. The explorer and the download tables show the first value in sort order.

---

## Background

word-drift is developed together with the Trails framework and serves as one of its example applications.

- Trails framework: <https://github.com/XORwell/trails>
- Version 1 of WORD-DRIFT: tag [`v1.0`](https://github.com/XORwell/word-drift/tree/v1.0)

---

## License

Code: MIT, see [`LICENSE`](LICENSE). Ontology, shapes and data: Creative Commons BY 4.0, see [`LICENSE-DATA`](LICENSE-DATA). Data derived from third-party sources (`data/`) remains subject to the terms of those sources, which `LICENSE-DATA` lists per file.

---

## Acknowledgements

The core idea for WORD-DRIFT — modelling not just *that* words shift but *why*, with causal triggers as first-class entities — was inspired by Lera Boroditsky's TED talk [*How Language Shapes the Way We Think*](https://www.youtube.com/watch?v=RKK7wGAYP6k), which vividly illustrates how deeply language and thought co-evolve over time and across cultures. The talk makes a second point equally central to this project: the words a language makes *available* actively shape what speakers can think and perceive. Tracking when a word enters or leaves a lexicon, gains or loses a sense, or shifts connotation is therefore not just lexicography — it is a record of changing cognitive possibility.

