"""Operator-configured response signing; no key generation or arbitrary signing API."""
from datetime import datetime, timedelta, timezone
import os
import stat

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from ._terminology_attestation import sign_resolution


def signing_config():
    path=os.environ.get('TERMINOLOGY_SIGNING_KEY_FILE','')
    key_id=os.environ.get('TERMINOLOGY_SIGNING_KEY_ID','')
    environment=os.environ.get('TERMINOLOGY_SIGNING_ENVIRONMENT','')
    ttl=int(os.environ.get('TERMINOLOGY_SIGNING_TTL_SECONDS','300'))
    if not path or not key_id or environment not in {'test','production'} or not 1 <= ttl <= 3600:
        raise ValueError('terminology signing is not configured')
    flags=os.O_RDONLY|getattr(os,'O_NOFOLLOW',0)|getattr(os,'O_NONBLOCK',0)
    with os.fdopen(os.open(path,flags),'rb') as stream:
        info=os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size>16384: raise ValueError('invalid signing key')
        raw=stream.read(16385)
    if len(raw)>16384: raise ValueError('invalid signing key')
    key=serialization.load_pem_private_key(raw,password=None)
    if not isinstance(key,Ed25519PrivateKey): raise ValueError('invalid signing key')
    return key,key_id,environment,ttl


def attest(resolution, config):
    key,key_id,environment,ttl=config
    now=datetime.now(timezone.utc)
    return {'resolution':resolution,'attestation':sign_resolution(resolution,key,key_id=key_id,
            environment=environment,expires_at=(now+timedelta(seconds=ttl)).isoformat(),now=now)}
