"""Shared test configuration.

Write endpoints require a Zitadel token in production (see auth.py). Tests that
exercise unrelated behaviour — tenant isolation, payload validation — must not
have to mint tokens, so authorization is disabled by default here and re-enabled
explicitly by tests/test_auth.py.
"""
import pytest


@pytest.fixture(autouse=True)
def _disable_terminology_auth(monkeypatch):
    monkeypatch.setenv("TERMINOLOGY_AUTH_MODE", "none")


@pytest.fixture(autouse=True)
def _isolate_catalog(monkeypatch, tmp_path):
    """Keep catalog writes out of the working tree.

    ``catalog`` is instantiated at import time, so setting TERMINOLOGY_CATALOG_PATH
    is too late — the path is already bound. Patch the live instance instead, or
    tests hitting /admin/resources leave a data/catalog.json in the repo.
    """
    from unicare_terminology.catalog import catalog
    monkeypatch.setattr(catalog, "path", tmp_path / "catalog.json")
