# ADR-073: Policy-Enveloped Plugin Contract (Superseding ADR-066)

**Status:** Accepted (supersedes `ADR-066-models-only-through-three-clis.md`).

## Context

`ADR-066` locked all model calls in `koku-mcp` to three user-authenticated CLIs (`claude`,
`cursor-agent`, `copilot`) and forbade all other model runtimes, CLIs, or SDKs. With Koku
re-scoped as a standalone, cross-agent **Intelligent Workspace, Hive Mind, and Project Logistics
Orchestrator** serving 4 local MCP hosts (Claude Code, Cursor, Gemini CLI, Antigravity; Copilot
removed temporarily per owner decision 2026-12-26) on Linux, macOS, and Windows:

1. Users running **Gemini CLI** (`gemini -p`) should have the same zero-SDK user-account CLI path
   as Claude Code, Cursor, and Copilot.
2. Users who explicitly install third-party synthesis plugins (for example, `koku-plugin-ollama` or
   `koku-plugin-openai`) need a safe, policy-enforced extension seam **without** adding any model
   SDK dependency to core `koku-mcp` or weakening sensitivity, redaction, or budget guarantees.

## Decision

1. **Core `koku-mcp` remains strictly zero-model-SDK and zero-HTTP-model-API:**
   - Core source (`src/koku/`), core dependencies (`pyproject.toml`, `poetry.lock`, `package.json`),
     `launcher/`, and `.github/scripts/` NEVER import or depend on any generative model SDK
     (`openai`, `anthropic`, `google-genai`, `ollama`, `litellm`, `langchain*`, etc.) and NEVER
     contact any model API host directly.
   - Retrieval and workspace sensing stay 100% model-free and local (hashing encoder or offline
     ONNX embeddings / FlashRank reranking).
2. **Built-in CLI Synthesis Providers (3 user-owned CLIs):**
   - Built-in CLI model calls go strictly through `MODEL_CLIS` (`claude`, `cursor-agent`,
     `gemini`; Copilot removed temporarily per owner decision 2026-12-26), enforced by
     `require_model_cli` (`src/koku/mining/cli_provider.py`),
     with prompts piped on stdin inside an isolated throwaway working directory and gated by
     `remote_gate.authorize_remote` (`--remote` + sensitivity label check).
3. **Optional External Synthesis Plugins via `ProviderMembrane`:**
   - Third-party packages installed out-of-band by the user register via PEP 621 entry points
     (`koku.synthesis`) and implement `koku.contracts.providers.SynthesisProvider`.
   - Every invocation MUST pass through `ProviderMembrane` (`src/koku/services/membrane.py`), which
     enforces:
     1. Active `authz_grants` entry + explicit `connector_registry.enabled = True`,
     2. Single-decision-point fail-closed `Locality x Sensitivity` (`security/policy.py:plugin_locality`):
        - `SEALED` denied for all synthesis/connector plugins regardless of locality;
        - `CONFIDENTIAL` / `PERSONAL` allowed only for local localities (`LOCAL_IN_PROCESS`,
          `LOCAL_SUBPROCESS`, `LOCAL_LOOPBACK`), hard-denied (`CTX-SEC-061`) on `REMOTE_NETWORK`;
        - `PUBLIC` / `INTERNAL` allowed on `REMOTE_NETWORK` only with explicit user approval;
     3. Pre-flight outbound redaction via `PolicyService.redactor()`,
     4. Daily/per-run token budget caps (`CTX-MEM-BUDGET`) and counts-only audit tally.
4. **Data Connectors Stay Strictly Non-Model (`NOT_CONNECTORS`):**
   - `NOT_CONNECTORS` (`src/koku/resolvers/mcp_caller.py`) continues to refuse every model runtime
     and agent CLI (including all four `MODEL_CLIS`) as a data connector (`CTX-SEC-062`).

## Enforcement

- **Code:** `MODEL_CLIS` / `require_model_cli` (`src/koku/mining/cli_provider.py`),
  `NOT_CONNECTORS` (`src/koku/resolvers/mcp_caller.py`), `security/policy.py:plugin_locality`, and
  `ProviderMembrane` (`src/koku/services/membrane.py`).
- **CI:**
  - `tests/test_engine.py` (`test_models_only_through_the_three_clis` / core zero-SDK & 4-CLI checks,
    `test_no_model_sdk_in_dependencies_or_scripts`);
  - `tests/test_m2_plugins_and_transport.py` (full `Locality x Sensitivity` matrix + AST boundary
    proving zero direct plugin imports outside `services/plugins.py` and `services/membrane.py`);
  - `tests/security/test_policy.py` (single decision point + `MODEL_CLIS` sync);
  - `tests/test_agent_hooks.py` (pre-tool guardrail sync across Claude Code and Cursor; Copilot parity retained while paused).
- **Pre-tool Agent Hook:** `.claude/hooks/block-external-models.py` stays active across Claude Code
  and Cursor (Copilot hook retained in repo for guardrail parity when re-enabled), blocking
  uncontracted direct model API calls, local model ports, model SDK installs into `koku-mcp`, model
  containers, and model/agent MCP servers while permitting the 3 built-in user CLIs (`claude`,
  `cursor-agent`, `gemini`).
