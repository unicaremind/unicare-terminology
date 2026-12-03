# Security Policy

## Reporting a Vulnerability

Please do **not** report security vulnerabilities through public GitHub issues.

Send details to `security@unicaremind.com` with:
- Affected version / commit SHA
- Reproduction steps or proof-of-concept
- Potential impact (e.g., tenant isolation, SQL injection, auth bypass, secret leak)

## Data & Credential Hygiene

- Never commit SNOMED CT, UMLS, RxNorm, LOINC, or proprietary crosswalk files to Git.
- Never commit database credentials, `.env` files, or private network addresses.
- Always run `unicare-terminology` against a dedicated PostgreSQL database isolated from application/EHR databases.
