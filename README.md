# Cauldron

## 60-Second Demo

https://github.com/user-attachments/assets/4f92878e-c48b-43cb-aa7d-c974d67c9755

> *End-to-end local run on Rig Arena: plain-English click-to-comment request → local Lead Dev slicing → sandboxed local Coder + automated tests → automated Review & Auto-Merge → live feature + audited power/cost telemetry.*

![Cauldron Archives Telemetry](https://github.com/user-attachments/assets/4b836d30-c39f-40db-a65c-1fb39371f355)

> *Telemetry highlighting potential savings of having coding workflows performed on local hardware using open source models Vs. Average API token costs.*

**Local-first, deterministic AI coding workbench with Scroll planning, sandboxed coding, and stateless review gates.**

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)
[![CI](https://img.shields.io/badge/CI-GitHub_Actions-lightgrey.svg)](.github/workflows/ci.yml)

---

## What Cauldron Is

Cauldron is a self-hosted, single-node AI software factory built around three focused workspaces:

- **Scroll** — Interactive planning, architecture chat, and blueprint drafting for your repositories. Turn rough ideas into structured work orders and specs before any code is modified.
- **Cauldron** — Autonomous execution board running a **Lead Dev -> Sandboxed Coder -> Stateless Reviewer** pipeline. Work orders are sliced just-in-time, implemented inside a hardened Docker container, verified by deterministic lint/test/preview gates, and reviewed against the diff before landing.
- **Archives** — Run telemetry, efficiency metrics, reviewer logs, and model trajectory leaderboards so you can measure pass rates, token/cost efficiency, and failure patterns across local and cloud models.

For a deeper technical breakdown of the pipeline and modules, see [ARCHITECTURE.md](ARCHITECTURE.md).

---

## Quick Start

### 1. Clone & Install

Requires **Python 3.11+** and **Docker**.

```bash
git clone <your-repo-url> cauldron
cd cauldron
python -m venv .venv
source .venv/bin/activate
pip install -e .
```

*(For development and running the test suite, install dev extras with `pip install -e ".[dev]"`.)*

### 2. Build the Non-Root Docker Sandbox

Build the isolated execution image used by the Coder and quality gates. **OpenCode v2.4.3** (`@opencode/cli@2.4.3`), Python 3, Node.js 22, `ruff`, and `pytest` are pre-baked into the image — **no host OpenCode installation is required**.

```bash
docker build -t cauldron-sandbox:latest factory/sandbox
```

### 3. Configure an Endpoint & Launch

Create a `.env` file from `.env.example` (or configure providers after launch via the in-app **`⚙ Connections`** modal). Cauldron works with any OpenAI-compatible `/v1` endpoint, including **Ollama, LM Studio, llama.cpp, vLLM, LiteLLM, OpenRouter, Groq, Google AI Studio (Gemini), and GitHub Models**.

```bash
cp .env.example .env
# Edit .env to set OPENAI_BASE_URL, OPENAI_API_KEY, LOCAL_MODEL, and REVIEWER_MODEL
cauldron --host 127.0.0.1 --port 8787
```

Open `http://127.0.0.1:8787` in your browser.

---

## Key Guardrails & Security

Autonomous code editing is guarded by layered isolation and deterministic checks:

- **Ephemeral Non-Root Docker Sandbox:** Coder sessions and verification gates run inside `docker run --rm` containers under your non-root host UID/GID with `--cap-drop=ALL` and `--security-opt=no-new-privileges`. Only the active project repository is mounted at `/workspace`.
- **Ephemeral `0600` Config:** OpenCode configuration is generated atomically with `0600` permissions and mounted read-only into the sandbox; host `~/.config/opencode` and `~/.opencode` are never read or mounted.
- **Deterministic Test, Lint & Preview Gates:** Every slice must pass automated verification (`ruff`, `pytest` / Node test runners, and optional headless Playwright preview checks) running with `--network none` before review.
- **Localhost-Only Binding & Zero Telemetry:** The server binds to `127.0.0.1:8787` by default, collects zero analytics or phone-home telemetry, and only makes outbound requests to endpoints you explicitly configure.

See [SECURITY.md](SECURITY.md) for the full threat model and vulnerability reporting policy.

---

## Optional Integrations

All external/homelab integrations are strictly opt-in via environment variables and degrade cleanly when unconfigured:

- **Web Search (SearXNG):** Set `SEARXNG_URL` to enable private web search during planning and error recovery.
- **Vector RAG (pgvector):** Optional retrieval of historical lessons and repository context when a pgvector store is configured; falls back cleanly to local project context otherwise.
- **Voice (STT / TTS):** Optional speech-to-text and text-to-speech endpoints for Scroll; hidden/disabled when unconfigured.
- **GPU & Worker Telemetry:** Optional `DCGM_URLS` and Wake-on-LAN (`WOL_MAC`) hooks for multi-node local rigs.

---

## Known Limitations (v0.1)

- **8B–35B Local Models on Large Refactors:** Small and mid-sized local models perform well on focused, single-concern slices, but still struggle with sprawling multi-file refactors or ambiguous specs. Keep work orders tightly scoped or pair a local Coder with a stronger Reviewer model.
- **Windows Support:** v0.1 requires **WSL2 + Docker Desktop** on Windows; native Windows Docker bind-mount semantics are not supported yet.
- **Coder Harness:** **OpenCode v2.4.3** (baked into `factory/sandbox/Dockerfile`) is the sole Coder harness in v0.1. Additional pluggable Coder harnesses are planned for v0.2.

---

## License

Licensed under the [Apache License 2.0](LICENSE).
