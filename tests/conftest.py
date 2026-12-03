"""Shared fixtures.

The Turtle sources are loaded into the Trails kernel store once per test
session (the store is a process-wide singleton and loading is idempotent).
Trails must be installed: a missing framework is an error here, not a
skip, so a broken environment cannot pass as a green run.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

# The shared client must not be throttled while the suite hammers /api/*.
# The limiter itself is covered in test_guards.py and test_api.py.
os.environ.setdefault("WD_RATE_LIMIT", "0")
# Caller-supplied SPARQL is off by default under TRAILS_ENV=production.
os.environ.setdefault("WD_SPARQL", "on")


@pytest.fixture(scope="session")
def state():
    """The bootstrapped application state (sources loaded, documents built)."""
    import app

    return app._bootstrap()


@pytest.fixture(scope="session")
def kg(state):
    """A Trails KG handle on the loaded store."""
    import app

    return app._kg("test")


@pytest.fixture(scope="session")
def client(state):
    """HTTP client for the full application."""
    from starlette.testclient import TestClient

    import app

    with TestClient(app.create_app()) as test_client:
        yield test_client
