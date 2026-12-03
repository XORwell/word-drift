"""Load the word-drift Turtle sources into the Trails kernel store.

Usage
-----
    from loader import load_all_ttl

    load_all_ttl()   # populates the Trails kernel store, once per process

Loading order is intentional: ontology modules first (vocabulary and
RDFS/OWL axioms), then examples (hand-curated data), then the bulk
``data/`` tree (benchmark, frequency, alignment data).  Files within each
directory are loaded in sorted order.

After :func:`load_all_ttl` returns, every Trails ``Context`` shares the
same kernel store, so ``ctx.kg.query(...)`` sees the loaded triples.

Loading is idempotent.  The sources contain blank nodes (time intervals),
and a blank node gets a fresh identity on every insert, so loading the
same file twice would silently duplicate those triples.  The loader
therefore refuses to load into a store that already holds triples unless
``force=True`` is passed.
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger("word_drift.loader")

# The TTL sources (``ontology/``, ``examples/``, ``data/``) ship inside this
# repo, so the default root is the directory holding this module, which is
# also where the Docker image copies them.
_DEFAULT_DATA_ROOT = Path(__file__).resolve().parent

# Directories below the data root, in load order.
SOURCE_DIRS = ("ontology", "examples", "data")

_COUNT_QUERY = "SELECT (COUNT(*) AS ?n) WHERE { ?s ?p ?o }"
_LOAD_LOCK = threading.Lock()


class DataLoadError(RuntimeError):
    """One or more Turtle source files could not be loaded."""


def source_files(data_root: Path | str | None = None) -> list[Path]:
    """Return every Turtle source file below *data_root*, in load order."""
    root = Path(data_root) if data_root is not None else _DEFAULT_DATA_ROOT
    files: list[Path] = []
    for name in SOURCE_DIRS:
        directory = root / name
        if directory.is_dir():
            files.extend(sorted(directory.rglob("*.ttl")))
        else:
            logger.debug("skipping missing directory: %s", directory)
    return files


def load_all_ttl(
    *,
    data_root: Path | str | None = None,
    strict: bool = True,
    force: bool = False,
) -> int:
    """Load all word-drift Turtle files into the Trails kernel store.

    Parameters
    ----------
    data_root:
        Root of the word-drift source tree.  Defaults to the directory
        that contains this module.
    strict:
        When true (the default), a file that fails to parse raises
        :class:`DataLoadError` after all files were attempted.  The
        dataset is published, so a source file must not disappear from it
        without anyone noticing.  Pass ``False`` to log and skip instead.
    force:
        Load even if the store already holds triples.  Blank nodes in
        the sources are duplicated by a second load, so only use this on
        a store that holds unrelated data.

    Returns
    -------
    int
        Number of files loaded by this call; ``0`` when the store was
        already populated and the load was skipped.
    """
    import rdflib  # deferred so the module is importable without it

    from trails.runtime import _kernel_store

    root = Path(data_root) if data_root is not None else _DEFAULT_DATA_ROOT
    store = _kernel_store()

    with _LOAD_LOCK:
        existing = triple_count()
        if existing and not force:
            logger.info(
                "kernel store already holds %d triples; skipping load", existing
            )
            return 0

        loaded = 0
        failures: list[tuple[Path, Exception]] = []

        for ttl in source_files(root):
            try:
                # Parse with rdflib, then insert the triples into the default
                # graph via SPARQL INSERT DATA.  N-Triples is a valid triples
                # block inside INSERT DATA and uses absolute IRIs only, so no
                # prefix declarations are needed.
                graph = rdflib.Graph()
                graph.parse(str(ttl), format="turtle")
                if len(graph) == 0:
                    logger.debug("empty graph, skipping %s", ttl.relative_to(root))
                    continue
                store.update(
                    "INSERT DATA {\n" + graph.serialize(format="nt") + "\n}",
                    "word-drift-load",
                )
                logger.debug(
                    "loaded %s (%d triples)", ttl.relative_to(root), len(graph)
                )
                loaded += 1
            except Exception as exc:  # noqa: BLE001 - reported per file below
                logger.warning("failed to load %s: %s", ttl, exc)
                failures.append((ttl, exc))

        logger.info(
            "loaded %d TTL file(s) into the Trails kernel store (%d failed)",
            loaded,
            len(failures),
        )
        if failures and strict:
            listing = "; ".join(
                f"{path.relative_to(root)}: {exc}" for path, exc in failures
            )
            raise DataLoadError(
                f"{len(failures)} Turtle file(s) failed to load: {listing}"
            )
        return loaded


def kg_handle(trace_id: str = "") -> Any:
    """Return a Trails KG handle on the kernel store, for read-only use."""
    import uuid

    from trails import Context
    from trails.runtime import _kernel_store

    context = Context(
        trace_id=trace_id or uuid.uuid4().hex,
        principal="anonymous",
        store=_kernel_store(),
    )
    return context.kg


def triple_count() -> int:
    """Return the number of triples in the default graph of the kernel store."""
    from trails.runtime import _kernel_store

    # The store returns SELECT bindings as plain strings: ``[{"n": "123"}]``.
    for row in _kernel_store().query(_COUNT_QUERY, "word-drift-count"):
        value = row.get("n")
        if value is not None:
            return int(value)
    return 0
