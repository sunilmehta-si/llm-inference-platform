# Changelog

All notable changes to this project. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Changed
- pydantic 2.14.4 with pydantic-core 2.50.5, the version it pins (was 2.14.2 and 2.50.2), both 17 days old.
- Dependabot moves pydantic and pydantic-core in one pull request; ignoring pydantic-core had left its pydantic
  update unable to install.

## [0.2.0] - 2026-12-03

Security fixes in the image, a pinned base image, and a CI check of the dependency versions against known
vulnerabilities.

### Security
- certifi 2026.10.23 (was 2026.7.22, which bundles emSign root CAs whose intermediate keys were compromised,
  GHSA-6q48-6c7w-9gw2, critical) and opentelemetry-api 1.45.2 (GHSA-mf5v-w3w3-f6cg, medium). `requirements-tested.txt`
  sets the versions the image installs, so both fixes ship in it.
- CI scans `requirements-tested.txt` with osv-scanner v2.7.1, downloaded by checksum, and fails the build on a known
  vulnerability; it finds none today.

### Changed
- The image starts from `python:3.13-slim` pinned by digest, where every build took whatever the tag pointed at that
  day; `tests/test_dockerfile.py` holds the pin, the non-root user and the install from `requirements-tested.txt`.
- The Helm chart is 0.2.0 and runs image 0.2.0; the chart's templates are unchanged.
- CI checks the chart with Helm v3.22.1 (was v3.17.2, from March 2025).
- Dependency updates, each release at least 14 days old: fastapi, pydantic with pydantic-core, starlette, pytest,
  pytest-asyncio, ruff, pluggy, typing-inspection and iniconfig, and the actions.
- Dependabot waits 14 days after a release before proposing it, security updates excepted, moves pydantic-core only
  with pydantic, and no longer proposes a Python 3.15 base image, which `pyproject.toml` does not support.

### Added
- A CI badge, a security policy and links to related projects.

## [0.1.0] - 2026-10-10

First tagged release.
