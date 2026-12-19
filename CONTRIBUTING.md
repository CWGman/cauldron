# Contributing to Cauldron

Thanks for your interest in contributing! Cauldron is designed around small, readable, well-tested modules with strict hygiene checks.

## Local Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
python -m playwright install chromium
```

Build the sandbox image locally if you are testing Coder or sandboxed gates:

```bash
docker build -t cauldron-sandbox:latest factory/sandbox
```

## Code Standards

- **File size**: Keep every file under `factory/` at or below **200 lines**.
- **Nesting & complexity**: Maximum Python AST block nesting depth of **3**, and Ruff McCabe complexity (`C901`) of **10**.
- **Portability**: Never commit hardcoded LAN IPs, local usernames/home paths, or secrets.
- **UI tests**: Whenever adding, renaming, or removing interactive UI controls in `factory/static/`, update `factory/tests/test_ui_browser.py` to cover them.

## Verification Before Opening a PR

Run the full local verification suite from `cauldron/`:

```bash
ruff check factory/
ruff check --select C901 factory/
PYTHONPATH=. python scripts/hygiene_audit.py
for f in $(find factory/static -name '*.js'); do node --check "$f"; done
PYTHONPATH=. pytest factory/tests/ -q
```

All checks must pass with zero violations.
