# Cauldron Architecture

Cauldron (`cauldron-factory`) is a local-first AI software factory written in Python 3.11+ with a lightweight vanilla HTML/JS/CSS frontend. It separates interactive planning, autonomous sandboxed execution, and empirical run telemetry into a single localhost web application (`factory/ui.py`).

---

## 1. The 3-Tab Shell

The web UI (`factory/static/` backed by `factory/ui.py`, `factory/ui_routes.py`, `factory/scroll_api.py`, and `factory/archives_api.py`) is organized into three tabs:

| Tab | Role | Key Modules |
| --- | --- | --- |
| **Scroll** | Interactive chat, blueprint authoring, and spec compilation. Lets you explore a repo, refine requirements, attach context, and stamp structured work orders onto the board. | `scroll.py`, `scroll_api.py`, `scroll_turn.py`, `scroll_context.py`, `scroll_stamp.py`, `blueprint.py`, `blueprint_spec.py` |
| **Cauldron** | Autonomous execution board (`draft` -> `in_progress` -> `review` -> `complete` / `failed`). Manages per-project queues, live coder logs, diffs, checkpoints, and recovery. | `board.py`, `runner.py`, `runner_jit.py`, `runner_coder.py`, `runner_gates.py`, `runner_review.py`, `ui_checkpoints.py` |
| **Archives** | Post-run analytics, model leaderboards, token/cost efficiency tracking, and reviewer rejection logs across completed trajectories. | `archives_api.py`, `archives_analytics.py`, `archives_efficiency.py`, `archives_leaderboard.py`, `archives_reviewer_logs.py` |

---

## 2. Lead Dev -> Coder -> Reviewer Loop

Each work order progresses through a deterministic three-role pipeline orchestrated by `factory/runner.py`:

```mermaid
flowchart LR
    S["Scroll / Blueprint"] --> Q["Per-Project Serial Queue"]
    Q --> LD["Lead Dev (JIT Slicer)"]
    LD --> C["Sandboxed Coder (OpenCode v2.4.3)"]
    C --> G["Deterministic Gates (runner_gates.py)"]
    G -->|Fail + Failure Digest| C
    G -->|Pass| R["Stateless Reviewer (reviewer.py)"]
    R -->|REJECT + Scar Rule| C
    R -->|APPROVE| CP["Auto-Checkpoint / Complete"]
```

1. **Lead Dev (`lead_dev.py`, `runner_jit.py`):** Compiles the work order and project blueprint into a compact sequence of focused `WorkOrderSlice` steps with explicit target files and acceptance criteria.
2. **Sandboxed Coder (`runner_coder.py`, `sandbox.py`, `opencode_config.py`):** Runs OpenCode v2.4.3 inside an ephemeral non-root Docker container (`cauldron-sandbox:latest`) with only the target repo mounted at `/workspace` and an ephemeral `0600` config mounted read-only. Stall detection (`coder_stall.py`), thrash tracking (`thrash_tracker.py`), and timeouts (`coder_timeout.py`) bound each attempt.
3. **Deterministic Gates (`runner_gates.py`):** Runs automated lint, test, and preview checks before any LLM review. Failures are compressed into a concise `failure_digest.py` packet and fed back to the Coder.
4. **Stateless Reviewer (`reviewer.py`, `runner_review.py`):** Inspects the git diff, slice requirements, and gate output without inheriting the Coder's conversation history. Returns a structured `APPROVE` or `REJECT` verdict with actionable issues and a lesson learned.

---

## 3. Per-Project Serial Queue, JIT Slicing & Auto-Checkpointing

- **Per-Project Serial Queue (`queue_lock.py`, `queue_order.py`):** At most one active work order executes per project at a time. Any work order in `in_progress`, `review`, `failed`, `complete` (pending merge/clear), or an error-parked `draft` blocks subsequent queued work orders for that same project, preventing branch conflicts and overlapping edits.
- **Just-in-Time (JIT) Slicing (`runner_jit.py`):** Queued orders are sliced by the Lead Dev only when they reach the front of their project's queue, ensuring the slice plan reflects the latest repository state and previous commits rather than a stale snapshot.
- **Auto-Checkpointing (`ui_checkpoints.py`, `git_branch.py`, `merge_guard.py`):** Work executes on isolated branches (`git_branch.py`). When auto-checkpointing is enabled for a project, approved orders are cleanly merged back to the main branch with merge guards so queued orders immediately build on verified commits.

---

## 4. Symbol Skeleton Map (`factory/repo_map.py`)

To give local models (8B–35B) accurate structural awareness without blowing up context budgets, `factory/repo_map.py` builds a deterministic, zero-LLM **Symbol Skeleton Map** (capped at 3,500 chars by default):

- Parses Python files via `ast`, JS/TS modules via regex symbol extraction, and HTML files for element `id` anchors.
- Automatically skips noise directories (`.git`, `node_modules`, `.venv`, `dist`, `.cauldron`, caches) and lockfiles.
- Injected into Lead Dev and Coder context packets (`coder_context.py`, `scroll_context.py`) so models reference real paths, classes, and functions instead of hallucinating filenames.

---

## 5. Project Scar Tissue (`.cauldron/scars.md`)

`factory/scars.py` implements lightweight, project-local negative memory:

- Whenever the Stateless Reviewer emits a `REJECT` verdict, `extract_scar_rule()` distills the core issue and lesson into a concise one-line anti-pattern rule (redacted via `redact.py`).
- Rules are appended to `<project_root>/.cauldron/scars.md` (capped at 20 entries on disk, with the most recent 5 injected into prompts) and automatically added to `.git/info/exclude` so scar tissue never pollutes project git status.
- This prevents local models from repeating the same project-specific mistakes across subsequent slices and work orders.

---

## 6. Deterministic Gates (`factory/runner_gates.py`)

Before the Stateless Reviewer is invoked, `factory/runner_gates.py` enforces objective verification inside the `--network none` sandbox:

- **Lint & Type Checks:** Runs `ruff check --isolated` on changed Python files (and optional `ty` type checking when available).
- **Automated Tests:** Runs `pytest` for Python projects or Node test runners (`npm test` / `node --test`) for JS/TS projects, plus target-test-file coverage checks (`gate_helpers.py`).
- **Playwright Preview Gate (`preview_gate.py`, `preview_check.py`, `preview_adapters.py`):** For web/UI projects, launches a headless browser check to verify the rendered page is non-blank and free of runtime errors.
- **No-Progress & Auto-Recovery (`guards.py`, `recovery.py`, `recovery_breaker.py`):** Detects repeated identical failure signatures (`error_signature.py`) and triggers bounded recovery or parks the order cleanly instead of looping infinitely.

---

## 7. Directory Layout

```text
cauldron/
├── factory/                 # Core Python backend, pipeline runner, and web UI
│   ├── sandbox/             # Hardened non-root Docker image (Dockerfile with OpenCode v2.4.3)
│   ├── static/              # Vanilla HTML/JS/CSS frontend for Scroll, Cauldron, and Archives
│   ├── tests/               # Pytest unit, integration, and Playwright UI browser tests
│   ├── ui.py / ui_routes.py # Localhost HTTP server and REST/SSE endpoints
│   ├── runner*.py           # Pipeline orchestrator, JIT slicer, coder, gates, review, telemetry
│   ├── scroll*.py           # Scroll chat, context budgeting, blueprint stamping, voice/media
│   ├── archives*.py         # Run analytics, efficiency, and model leaderboards
│   ├── repo_map.py          # Deterministic Symbol Skeleton Map extractor
│   └── scars.py             # Project-local .cauldron/scars.md negative memory
├── scripts/                 # Repo hygiene & portability audit scripts
│   ├── hygiene_audit.py     # Zero-dependency code, portability, and complexity audit
│   └── hygiene_checks.py    # AST, import-cycle, nesting, and unused-symbol checks
├── notebooks/               # Per-project Scroll chat histories and blueprint state (runtime data)
├── work_orders/             # Board stages (draft/in_progress/review/complete/failed) & meta config
├── pyproject.toml           # Package metadata, CLI entrypoint (`cauldron`), and ruff config
├── SECURITY.md              # Threat model, sandbox controls, and vulnerability disclosure
└── .env.example             # Portable single-node environment template
```
