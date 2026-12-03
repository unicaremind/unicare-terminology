"""Zitadel JWT verification for terminology write endpoints.

Self-contained on purpose: this service does not depend on ``unicare_sdk``, so it
cannot reuse ``ZitadelAuthMiddleware``. The claim contract is kept identical to
that middleware (same issuer/JWKS discovery, same tenant claims) so tokens minted
for the rest of the stack work here unchanged.

Scope decision: reads stay anonymous, writes require a token. Terminology codes
are not patient data, so read exposure inside the cluster network is acceptable,
while an unauthenticated write would let any container corrupt clinical coding.

Tenant binding: the token's org claim MUST equal the ``tenant_id`` in the URL.
Without that check a caller holding any valid token could rewrite any tenant's
terminology, which is the actual privilege-escalation risk here.
"""
from __future__ import annotations

import os
import time
from typing import Any

from fastapi import HTTPException, Request

# Writing the shared __global__ partition affects every tenant, so it is gated on
# role rather than on tenant identity. Same role vocabulary as platform_api.
GLOBAL_TENANT = "__global__"
_ADMIN_ROLES = frozenset({"admin", "system_admin", "clinical_admin"})

_JWKS_CACHE_TTL = 3600.0
_jwks_cache: dict[str, Any] | None = None
_jwks_cache_time = 0.0
_oidc_config: dict[str, Any] | None = None


def auth_enabled() -> bool:
    """Whether write endpoints require a token.

    Fail-closed in spirit but explicit: deployments must opt out deliberately
    (``TERMINOLOGY_AUTH_MODE=none``) rather than by omitting configuration, and
    the default ``zitadel`` mode refuses to start a write without ZITADEL_ISSUER.
    """
    return os.getenv("TERMINOLOGY_AUTH_MODE", "zitadel").strip().lower() != "none"


def _issuer() -> str:
    iss = os.getenv("ZITADEL_ISSUER", "").strip().rstrip("/")
    if not iss:
        raise HTTPException(503, detail="ZITADEL_ISSUER is not configured")
    return iss


async def _fetch_json(url: str) -> dict[str, Any]:
    import httpx

    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.get(url)
        r.raise_for_status()
        return r.json()


async def _jwks() -> dict[str, Any]:
    global _jwks_cache, _jwks_cache_time, _oidc_config
    now = time.time()
    if _jwks_cache and (now - _jwks_cache_time) < _JWKS_CACHE_TTL:
        return _jwks_cache
    if _oidc_config is None:
        _oidc_config = await _fetch_json(f"{_issuer()}/.well-known/openid-configuration")
    _jwks_cache = await _fetch_json(_oidc_config["jwks_uri"])
    _jwks_cache_time = now
    return _jwks_cache


def reset_jwks_cache() -> None:
    """Drop cached discovery/JWKS state (tests, or after key rotation)."""
    global _jwks_cache, _jwks_cache_time, _oidc_config
    _jwks_cache = None
    _jwks_cache_time = 0.0
    _oidc_config = None


def _bearer_token(request: Request) -> str:
    header = request.headers.get("Authorization", "")
    if not header:
        raise HTTPException(401, detail="Missing authorization header",
                            headers={"WWW-Authenticate": "Bearer"})
    parts = header.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(401, detail="Invalid authorization header format",
                            headers={"WWW-Authenticate": "Bearer"})
    return parts[1]


async def _claims(token: str) -> dict[str, Any]:
    from jose import jwt

    jwks = await _jwks()
    kid = jwt.get_unverified_header(token).get("kid")
    key = next((k for k in jwks.get("keys", ()) if k.get("kid") == kid), None)
    if key is None:
        # Possible legitimate rotation: refetch once before rejecting.
        reset_jwks_cache()
        jwks = await _jwks()
        key = next((k for k in jwks.get("keys", ()) if k.get("kid") == kid), None)
    if key is None:
        raise HTTPException(401, detail="Token signing key not found",
                            headers={"WWW-Authenticate": "Bearer"})

    audience = os.getenv("ZITADEL_AUDIENCE", "").strip() or None
    return jwt.decode(
        token, key, algorithms=["RS256"], issuer=_issuer(),
        audience=audience, options={"verify_aud": bool(audience)},
    )


def _tenant_of(claims: dict[str, Any]) -> str:
    # Same precedence as unicare_sdk ZitadelClient: resolved org context first,
    # else the user's home org (asserted when no org context is resolved).
    return (claims.get("urn:zitadel:iam:org:id")
            or claims.get("urn:zitadel:iam:user:resourceowner:id") or "")


def _roles_of(claims: dict[str, Any]) -> frozenset[str]:
    raw = claims.get("urn:zitadel:iam:org:project:roles")
    return frozenset(raw) if isinstance(raw, dict) else frozenset()


async def require_tenant_write(request: Request, tenant_id: str) -> dict[str, Any]:
    """Authorize a write scoped to ``tenant_id``.

    401 invalid/missing token, 403 valid token whose org does not match the path
    tenant (or which lacks an admin role when targeting ``__global__``).
    """
    if not auth_enabled():
        return {}

    token = _bearer_token(request)
    try:
        claims = await _claims(token)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(401, detail="Invalid or expired token",
                            headers={"WWW-Authenticate": "Bearer"})

    token_tenant = _tenant_of(claims)
    if not token_tenant:
        raise HTTPException(403, detail="Token lacks tenant organization claim")

    if tenant_id == GLOBAL_TENANT:
        if not (_roles_of(claims) & _ADMIN_ROLES):
            raise HTTPException(403, detail="Writing the global partition requires an admin role")
    elif token_tenant != tenant_id:
        raise HTTPException(403, detail="Token tenant does not match target tenant")

    return claims


async def require_admin(request: Request) -> dict[str, Any]:
    """Authorize a catalog-wide write (``/admin/*``), which has no tenant scope.

    Used via ``Depends`` so it runs before request-body validation — otherwise an
    unauthenticated caller gets a 422 describing the schema instead of a 401.
    """
    if not auth_enabled():
        return {}

    token = _bearer_token(request)
    try:
        claims = await _claims(token)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(401, detail="Invalid or expired token",
                            headers={"WWW-Authenticate": "Bearer"})

    if not _tenant_of(claims):
        raise HTTPException(403, detail="Token lacks tenant organization claim")
    if not (_roles_of(claims) & _ADMIN_ROLES):
        raise HTTPException(403, detail="Admin role required")
    return claims
