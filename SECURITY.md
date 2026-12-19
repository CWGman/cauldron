# Security Policy & Threat Model

## Threat Model & Isolation Controls

Cauldron executes autonomous LLM-generated code edits and verification commands. The runtime enforces layered isolation by default:

1. **Hardened Non-Root Docker Sandbox**
   - Coder sessions and quality gates run inside an ephemeral container (`docker run --rm`) using the host user's non-root UID/GID (`--user <uid>:<gid>`).
   - Linux capabilities are dropped (`--cap-drop=ALL`) and privilege escalation is blocked (`--security-opt=no-new-privileges`).
   - Quality gates and acceptance tests execute with `--network none`.

2. **Strict `/workspace` Mount**
   - Only the active project repository root is bind-mounted into the container at `/workspace`.
   - Host home directories, SSH keys, and sibling repositories are not mounted.

3. **Ephemeral `0600` OpenCode Configuration**
   - Cauldron generates `work_orders/meta/opencode.generated.json` atomically with `0600` file permissions and mounts it read-only at `/home/coder/.config/opencode/opencode.json`.
   - Host `~/.config/opencode` and `~/.opencode` are never read or mounted into the sandbox; the OpenCode CLI (`@opencode/cli@2.4.3`) is baked into the sandbox image.

4. **Filesystem Traversal & Secret Blocks**
   - File tree, preview, diff, and project cleanup endpoints resolve canonical paths via `Path.resolve()` and reject directory traversal, symlinks escaping project boundaries, protected repository roots, and sensitive files (such as `.env`, `.git`, keys, and credential files).
   - API keys are masked in UI responses and redacted from error messages.

5. **Localhost-Only Default Bind**
   - The HTTP server binds to `127.0.0.1:8787` by default. Do not expose Cauldron directly to untrusted networks without an authenticating reverse proxy.

6. **Zero Telemetry & Explicit Outbound Network Calls**
   - Cauldron collects zero analytics or phone-home telemetry.
   - Outbound network requests occur strictly to URLs explicitly configured by the user:
     - Configured OpenAI-compatible inference endpoints (`OPENAI_BASE_URL` / `LITELLM_BASE_URL` and any user-enabled cloud providers in `work_orders/meta/providers.json`)
     - Optional user-configured DCGM metrics URLs (`DCGM_URLS`), private SearXNG (`SEARXNG_URL`), and remote worker health/Wake-on-LAN (`INFERENCE_HEALTH_URL` / `WOL_MAC`)

## Reporting a Vulnerability

Please do **not** open a public GitHub issue for security vulnerabilities.

- Use GitHub's private **Security Advisories** ("Report a vulnerability") on this repository, or contact the maintainers directly with reproduction steps, affected versions, and impact.
- We aim to acknowledge reports within 72 hours and coordinate a fix and disclosure timeline with you.
