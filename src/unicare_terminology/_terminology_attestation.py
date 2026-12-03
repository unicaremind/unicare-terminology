"""Portable detached terminology signatures. No transport, filesystem, or authorization."""
import base64
from datetime import datetime, timezone
import hashlib
import json

PURPOSE = 'terminology-resolution'
ISSUER = 'unicare-terminology'
AUDIENCE = 'unicare-openchs'
DOMAIN = b'unicare.terminology.resolution.v1\x00'


class AttestationError(ValueError):
    """Static error codes; never include supplied codes, context or key material."""


def _json(value):
    return json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()


def _time(value):
    if not isinstance(value,str): raise AttestationError('terminology_signature_time_invalid')
    try: result=datetime.fromisoformat(value.replace('Z','+00:00'))
    except ValueError: raise AttestationError('terminology_signature_time_invalid') from None
    if result.tzinfo is None: raise AttestationError('terminology_signature_time_invalid')
    return result.astimezone(timezone.utc)


def _token(value):
    return isinstance(value,str) and 0 < len(value) <= 256 and not any(c.isspace() for c in value)


def resolution_digest(resolution):
    return hashlib.sha256(_json(resolution)).hexdigest()


def canonical(attestation):
    unsigned={key:value for key,value in attestation.items() if key!='signature'}
    unsigned['signature']={key:attestation['signature'][key] for key in ('scheme','key_id')}
    return DOMAIN+_json(unsigned)


def sign_resolution(resolution, private_key, *, key_id, environment, expires_at, now=None):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    if not isinstance(private_key,Ed25519PrivateKey) or not _token(key_id) or environment not in {'test','production'}:
        raise AttestationError('terminology_signing_config_invalid')
    current=now if now is not None else datetime.now(timezone.utc)
    expiry=_time(expires_at)
    if current.tzinfo is None or not 0 < (expiry-current).total_seconds() <= 3600:
        raise AttestationError('terminology_signature_time_invalid')
    result={'schema_version':'1','purpose':PURPOSE,'issuer':ISSUER,'audience':AUDIENCE,
            'environment':environment,'issued_at':current.isoformat(),'expires_at':expiry.isoformat(),
            'resolution_sha256':resolution_digest(resolution),'signature':{'scheme':'Ed25519','key_id':key_id}}
    result['signature']['value']=base64.b64encode(private_key.sign(canonical(result))).decode('ascii')
    return result


def verify_resolution(resolution, attestation, trust, *, now=None, expected_environment='production'):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    fields={'schema_version','purpose','issuer','audience','environment','issued_at','expires_at','resolution_sha256','signature'}
    if not isinstance(attestation,dict) or set(attestation)!=fields:
        raise AttestationError('terminology_attestation_invalid')
    if (expected_environment not in {'test','production'} or attestation['schema_version']!='1'
            or attestation['purpose']!=PURPOSE or attestation['issuer']!=ISSUER
            or attestation['audience']!=AUDIENCE or trust['audience']!=AUDIENCE
            or attestation['environment']!=expected_environment or trust['environment']!=expected_environment
            or attestation['resolution_sha256']!=resolution_digest(resolution)):
        raise AttestationError('terminology_attestation_binding_mismatch')
    current=now if now is not None else datetime.now(timezone.utc)
    issued,expires=_time(attestation['issued_at']),_time(attestation['expires_at'])
    if (current.tzinfo is None or not issued <= current < expires
            or not 0 < (expires-issued).total_seconds() <= min(3600,trust['max_lifetime_seconds'])):
        raise AttestationError('terminology_attestation_expired_or_future')
    sig=attestation['signature']
    if (not isinstance(sig,dict) or set(sig)!={'scheme','key_id','value'}
            or sig['scheme']!='Ed25519' or not _token(sig['key_id'])
            or not isinstance(sig['value'],str) or len(sig['value'])!=88):
        raise AttestationError('terminology_signature_invalid')
    item=next((entry for entry in trust['keys'] if entry['key_id']==sig['key_id']),None)
    if (item is None or item['issuer']!=ISSUER or item['purposes']!=[PURPOSE]
            or item['scheme']!='Ed25519'):
        raise AttestationError('terminology_key_untrusted')
    if item['status']!='active': raise AttestationError('terminology_key_revoked')
    if not _time(item['not_before']) <= issued < expires <= _time(item['not_after']):
        raise AttestationError('terminology_key_time_invalid')
    try:
        key=serialization.load_pem_public_key(item['public_key_pem'].encode())
        if not isinstance(key,Ed25519PublicKey): raise ValueError('key type')
        raw=base64.b64decode(sig['value'],validate=True)
        if len(raw)!=64: raise ValueError('signature length')
        key.verify(raw,canonical(attestation))
    except Exception:
        raise AttestationError('terminology_signature_invalid') from None
    return {'verified':True,'key_id':sig['key_id'],'issuer':ISSUER,'expires_at':attestation['expires_at']}
