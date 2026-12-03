# Contributing to `unicare-terminology`

## Development Setup

```bash
pip install -e '.[postgres,nats]'
pytest -q
```

## Mandatory Pull Request Rules

1. **Zero Restricted Vocabulary Files**: Never commit SNOMED CT (`snomed-*`), UMLS/RxNorm (`*.rrf`), WHO ICD-11, or proprietary crosswalk datasets into Git.
2. **Zero Internal Environment Leaks**: Never hardcode private IP addresses (RFC 1918), server paths (`/home/...`), or internal hostnames in code, docs, or tests.
3. **Explicit Terminology Versioning**: FHIR `$lookup` / `$expand` / `$translate` changes must preserve explicit version pinning (never silently substitute `latest` or `active`).
4. **Tests Required**: Add or update unit tests under `tests/` and confirm `pytest` passes cleanly.
