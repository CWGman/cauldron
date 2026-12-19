# Changelog

All notable changes to Cauldron will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - Unreleased

### Added
- Standalone PEP 621 package (`cauldron-factory`) with `cauldron` CLI entry point.
- Scroll planning workspace, blueprint authoring, and JIT work-order slicing.
- Hardened non-root Docker sandbox (`factory/sandbox/Dockerfile`) with baked-in `@opencode/cli@2.4.3`, Node 22, Python 3, `ruff`, and `pytest`.
- Stateless Reviewer loop, failure recovery circuit breakers, and Archives telemetry/analytics.
- GitHub Actions CI covering Ruff (`C901`), hygiene audit, JS syntax checks, pytest, gitleaks, and Docker sandbox build.
