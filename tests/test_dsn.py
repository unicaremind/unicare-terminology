"""The terminology database target must be named, and must not be Vault's.

These tests pin the rule that ops/deploy/.env — Vault's node2 credentials — is not
an acceptable terminology target. That file being the de-facto default is how a
multi-day backfill landed on an instance the service never read from.
"""
import argparse

import pytest

from unicare_terminology.cli import dsn

TERM_DSN = "postgresql://unicare_terminology:pw@unicare-terminology-pg:5432/unicare_terminology"


def test_explicit_dsn_wins():
    assert dsn.resolve(dsn=TERM_DSN, env={"TERMINOLOGY_DATABASE_URL": "postgresql://x@y/z"}) == {
        "dsn": TERM_DSN}


def test_env_file_dsn_keys_in_precedence_order():
    env = {"DATABASE_URL": "postgresql://a@b/second", "TERMINOLOGY_DATABASE_URL": TERM_DSN}
    assert dsn.resolve(env=env)["dsn"] == TERM_DSN
    assert dsn.resolve(env={"DATABASE_URL": TERM_DSN})["dsn"] == TERM_DSN


def test_process_environment_beats_env_file(monkeypatch):
    monkeypatch.setenv("TERMINOLOGY_DATABASE_URL", TERM_DSN)
    assert dsn.resolve(env={"DATABASE_URL": "postgresql://a@b/other"})["dsn"] == TERM_DSN


def test_discrete_terminology_keys():
    assert dsn.resolve(env={
        "TERMINOLOGY_POSTGRES_HOST": "unicare-terminology-pg",
        "TERMINOLOGY_POSTGRES_PASSWORD": "pw",
    }) == {"host": "unicare-terminology-pg", "port": 5432, "user": "unicare_terminology",
           "password": "pw", "database": "unicare_terminology"}


def test_shared_env_file_is_refused_by_name():
    """Shared non-terminology POSTGRES_* env files must be rejected."""
    with pytest.raises(dsn.DsnError) as exc:
        dsn.resolve(
            env={
                "NODE2_IP": "192.0.2.10",
                "POSTGRES_USER": "appuser",
                "POSTGRES_PASSWORD": "pw",
                "POSTGRES_DB_TERMINOLOGY": "unicare_terminology",
            },
            env_path="deploy/shared.env",
        )
    assert "shared database" in str(exc.value)
    assert "TERMINOLOGY_DATABASE_URL" in str(exc.value)


def test_nothing_configured():
    with pytest.raises(dsn.DsnError, match="no terminology database configured"):
        dsn.resolve(env={})


@pytest.mark.parametrize("target", [
    "postgresql://appuser:pw@db.example.internal:5432/unicarevault",
    "postgresql://appuser:pw@db.example.internal:5432/shared_app_db",
    "postgresql://appuser:pw@db.example.internal:5432/custom_forbidden_db",
])
def test_forbidden_database_is_refused_even_when_named_explicitly(target):
    """Terminology scripts never write to forbidden/shared databases."""
    with pytest.raises(dsn.DsnError, match="is forbidden"):
        dsn.resolve(
            dsn=target,
            env={
                "VAULT_POSTGRES_DB": "shared_app_db",
                "TERMINOLOGY_FORBIDDEN_DATABASES": "custom_forbidden_db",
            },
        )


def test_database_override_rewrites_the_dsn_path():
    resolved = dsn.resolve(dsn=TERM_DSN, database="unicare_terminology_hl7")
    assert resolved["dsn"].endswith("/unicare_terminology_hl7")
    assert dsn.resolve(env={"TERMINOLOGY_POSTGRES_HOST": "h", "TERMINOLOGY_POSTGRES_PASSWORD": "p"},
                       database="other")["database"] == "other"


def test_label_never_leaks_the_password():
    assert dsn.label({"dsn": TERM_DSN}) == \
        "unicare_terminology@unicare-terminology-pg:5432/unicare_terminology"
    assert "pw" not in dsn.label({"dsn": TERM_DSN})
    assert dsn.label({"host": "h", "port": 5432, "user": "u", "password": "pw",
                      "database": "d"}) == "u@h:5432/d"


def test_load_env_skips_comments_and_strips_quotes(tmp_path):
    path = tmp_path / ".env"
    path.write_text('# comment\nA="one"\nB=two\nnot_a_pair\n')
    assert dsn.load_env(path) == {"A": "one", "B": "two"}
    assert dsn.load_env(tmp_path / "missing") == {}


def test_load_env_rejects_a_directory(tmp_path):
    """`docker run -v <nonexistent>:/env` creates /env as a directory."""
    (tmp_path / "env").mkdir()
    with pytest.raises(dsn.DsnError, match="is a directory, not an env file"):
        dsn.load_env(tmp_path / "env")


def test_require_rejects_an_unnamed_target(monkeypatch):
    monkeypatch.delenv("TERMINOLOGY_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    parser = argparse.ArgumentParser()
    dsn.add_arguments(parser)
    with pytest.raises(SystemExit):
        dsn.require(parser, parser.parse_args([]))
    assert dsn.require(parser, parser.parse_args(["--dsn", TERM_DSN])).dsn == TERM_DSN
