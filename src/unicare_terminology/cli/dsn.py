"""Resolve the terminology database connection for importers and ops scripts.

Every importer used to connect the same way: ``NODE2_IP`` plus the shared
``POSTGRES_USER`` / ``POSTGRES_PASSWORD`` out of ``ops/deploy/.env``. Those
credentials are Vault's, and that host is node2 — a different PostgreSQL instance
from the production terminology container. DATABASE.md forbids the reuse, and the
practical cost was real: a multi-day backfill (LOINC designations, MeSH, WHO
ICD-10, the ontology-relation migration) landed on node2 while the service kept
reading an instance that never saw any of it. Nothing failed; the writes simply
went somewhere nobody was reading.

So the target now has to be named. Precedence:

1. ``--dsn``
2. ``TERMINOLOGY_DATABASE_URL`` or ``DATABASE_URL`` in the process environment
3. those same two keys in the ``--env`` file
4. ``TERMINOLOGY_POSTGRES_HOST`` / ``_PORT`` / ``_USER`` / ``_PASSWORD`` / ``_DB``
   in the ``--env`` file

The legacy ``NODE2_IP`` + ``POSTGRES_*`` pair is deliberately not a fallback. An
env file carrying only those raises :class:`DsnError` naming what to set instead,
which is what makes the old silent-wrong-instance run impossible rather than
merely discouraged.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit

import asyncpg


class DsnError(RuntimeError):
    """The terminology connection target could not be resolved, or is not allowed."""


def load_env(path):
    """Parse ``KEY=value`` lines from an env file. Missing file yields ``{}``.

    A path that exists but is not a file raises: ``docker run -v`` silently creates
    a directory when its source path does not exist, so a mistyped bind mount
    arrives here as a directory rather than as the env file it was meant to be.
    """
    if path and Path(path).is_dir():
        raise DsnError(f"{path} is a directory, not an env file; "
                       "a docker -v source path that does not exist is created as one")
    out = {}
    if path and Path(path).is_file():
        for line in Path(path).read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                out[key] = value.strip().strip('"').strip("'")
    return out

# Checked in order, in both the process environment and the env file.
DSN_KEYS = ("TERMINOLOGY_DATABASE_URL", "DATABASE_URL")

# Discrete keys, used when no DSN is set. Deliberately all TERMINOLOGY_-prefixed:
# a terminology script has no business reading the unprefixed Vault ones.
PART_KEYS = {
    "host": "TERMINOLOGY_POSTGRES_HOST",
    "port": "TERMINOLOGY_POSTGRES_PORT",
    "user": "TERMINOLOGY_POSTGRES_USER",
    "password": "TERMINOLOGY_POSTGRES_PASSWORD",
    "database": "TERMINOLOGY_POSTGRES_DB",
}

# Databases terminology scripts must never target. Configurable via
# TERMINOLOGY_FORBIDDEN_DATABASES (comma-separated); defaults to legacy
# isolation guard plus any VAULT_POSTGRES_DB present in env.
FORBIDDEN_DATABASES = {"unicarevault"}

HELP = (
    "set --dsn, or export TERMINOLOGY_DATABASE_URL, or put TERMINOLOGY_DATABASE_URL "
    "(or TERMINOLOGY_POSTGRES_HOST/_USER/_PASSWORD/_DB) in the --env file. "
    "Shared non-terminology POSTGRES_* env files are not valid terminology targets."
)


def _database_of(kwargs):
    """The database name a connect() kwargs dict will land in, or None if opaque."""
    if "database" in kwargs:
        return kwargs["database"]
    path = urlsplit(kwargs.get("dsn", "")).path
    return unquote(path.lstrip("/")) or None


def label(kwargs):
    """``user@host:port/db`` for logs. Never includes the password."""
    if "dsn" in kwargs:
        parts = urlsplit(kwargs["dsn"])
        user = unquote(parts.username or "")
        host = parts.hostname or ""
        port = parts.port or 5432
    else:
        user, host, port = kwargs.get("user") or "", kwargs.get("host") or "", kwargs.get("port")
    return f"{user}@{host}:{port}/{_database_of(kwargs) or '?'}"


def resolve(dsn=None, env_path=None, env=None, database=None):
    """Keyword arguments for ``asyncpg.connect``, or raise :class:`DsnError`.

    ``database`` overrides the resolved database name, for the one importer that
    takes a ``--database`` flag. ``env`` short-circuits reading ``env_path``; it
    exists for tests.
    """
    if env is None:
        env = load_env(env_path) if env_path else {}
    if dsn:
        resolved = {"dsn": dsn}
    else:
        from_process = next((os.environ[k] for k in DSN_KEYS if os.environ.get(k)), None)
        from_file = next((env[k] for k in DSN_KEYS if env.get(k)), None)
        if from_process or from_file:
            resolved = {"dsn": from_process or from_file}
        elif env.get(PART_KEYS["password"]) and env.get(PART_KEYS["host"]):
            resolved = {
                "host": env[PART_KEYS["host"]],
                "port": int(env.get(PART_KEYS["port"], "5432")),
                "user": env.get(PART_KEYS["user"], "unicare_terminology"),
                "password": env[PART_KEYS["password"]],
                "database": env.get(PART_KEYS["database"], "unicare_terminology"),
            }
        elif env.get("NODE2_IP") or env.get("POSTGRES_PASSWORD"):
            # Refuse shared non-terminology env files rather than silently writing
            # to the wrong PostgreSQL instance.
            raise DsnError(
                f"{env_path} configures only a shared database (POSTGRES_*); "
                f"it is not a dedicated terminology instance. " + HELP)
        else:
            raise DsnError("no terminology database configured: " + HELP)

    if database:
        if "dsn" in resolved:
            parts = urlsplit(resolved["dsn"])
            resolved["dsn"] = urlunsplit(parts._replace(path="/" + quote(database)))
        else:
            resolved["database"] = database

    database = _database_of(resolved)
    extra_forbidden = {
        db.strip()
        for db in (
            os.environ.get("TERMINOLOGY_FORBIDDEN_DATABASES", "")
            + ","
            + env.get("TERMINOLOGY_FORBIDDEN_DATABASES", "")
        ).split(",")
        if db.strip()
    }
    forbidden = (
        FORBIDDEN_DATABASES
        | extra_forbidden
        | ({env["VAULT_POSTGRES_DB"]} if env.get("VAULT_POSTGRES_DB") else set())
    )
    if database in forbidden:
        raise DsnError(
            f"refusing to connect: database {database!r} is forbidden for terminology writes. "
            "Use a dedicated terminology database, user, and password.")
    return resolved


async def connect(dsn=None, env_path=None, env=None, database=None, timeout=60, announce=True):
    """Connect to the terminology database, reporting the target on stderr.

    The target is announced because the failure this module addresses was not an
    error — it was a successful run against an instance nobody was reading. A line
    naming ``user@host/db`` before the work starts makes that visible at the time.
    """
    kwargs = resolve(dsn=dsn, env_path=env_path, env=env, database=database)
    if announce:
        print(f"terminology database: {label(kwargs)}", file=sys.stderr)
    return await asyncpg.connect(timeout=timeout, **kwargs)


def add_arguments(parser, env_required=False):
    """Register ``--dsn`` and ``--env`` on an importer's parser."""
    parser.add_argument("--dsn", help="terminology database DSN; overrides --env")
    parser.add_argument("--env", required=env_required,
                        help="env file carrying TERMINOLOGY_DATABASE_URL or TERMINOLOGY_POSTGRES_*")
    return parser


def require(parser, args):
    """``parser.error`` unless a target was named. For scripts that always write."""
    if not (getattr(args, "dsn", None) or getattr(args, "env", None)
            or any(os.environ.get(k) for k in DSN_KEYS)):
        parser.error("--dsn or --env is required")
    return args

