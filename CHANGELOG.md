# Changelog

## [Unreleased]
### Changed
- Open-source sanitization: removed hardcoded server paths and private IP addresses from CLI importers, docs, and tests.
- Added neutral `TERMINOLOGY_CROSSWALK_PATH` (preserving `UCV_CROSSWALK_PATH` as a backwards-compatible fallback) and configurable `TERMINOLOGY_FORBIDDEN_DATABASES`.
- Added Apache-2.0 `LICENSE`, vocabulary licensing `NOTICE`, `SECURITY.md`, `CONTRIBUTING.md`, and GitHub Actions CI workflow with automated restricted-data and private-IP guards.
