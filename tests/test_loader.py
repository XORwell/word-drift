"""Loading the Turtle sources into the kernel store."""
from __future__ import annotations

import subprocess
import sys
import textwrap

from conftest import REPO_ROOT

import loader


def test_every_source_directory_contributes_files():
    files = loader.source_files(REPO_ROOT)
    top_level = {path.relative_to(REPO_ROOT).parts[0] for path in files}
    assert top_level == set(loader.SOURCE_DIRS)
    assert files == sorted(files, key=lambda p: (loader.SOURCE_DIRS.index(p.relative_to(REPO_ROOT).parts[0]), p))


def test_second_load_is_skipped(state):
    """The sources hold blank nodes; loading them twice would duplicate triples."""
    before = loader.triple_count()
    assert before == state.triples > 0
    assert loader.load_all_ttl(data_root=REPO_ROOT) == 0
    assert loader.triple_count() == before


def _run(code: str) -> subprocess.CompletedProcess:
    """Run *code* in a fresh interpreter, i.e. against an empty kernel store."""
    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=120,
    )


def test_unparsable_file_fails_the_load_by_default(tmp_path):
    (tmp_path / "ontology").mkdir()
    (tmp_path / "ontology" / "good.ttl").write_text("<urn:a> <urn:b> <urn:c> .\n")
    (tmp_path / "ontology" / "broken.ttl").write_text("this is not turtle\n")
    result = _run(f"""
        import loader
        try:
            loader.load_all_ttl(data_root={str(tmp_path)!r})
        except loader.DataLoadError as exc:
            print("DataLoadError", "broken.ttl" in str(exc), loader.triple_count())
    """)
    assert result.stdout.split() == ["DataLoadError", "True", "1"], result.stderr[-2000:]


def test_unparsable_file_is_skipped_when_not_strict(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "good.ttl").write_text("<urn:a> <urn:b> <urn:c> .\n")
    (tmp_path / "data" / "broken.ttl").write_text("this is not turtle\n")
    result = _run(f"""
        import loader
        print(loader.load_all_ttl(data_root={str(tmp_path)!r}, strict=False), loader.triple_count())
    """)
    assert result.stdout.split() == ["1", "1"], result.stderr[-2000:]
