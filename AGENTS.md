# Agent rules for koku-mcp

## Models and agents: policy-enveloped plugin contract (hard rule, ADR-073; supersedes ADR-066)

- Core `koku-mcp` (`src/koku/`, `pyproject.toml`, `poetry.lock`, `package.json`, `launcher/`,
  `.github/scripts/`) carries **zero generative model SDK dependencies** and makes **zero direct
  HTTP model API calls** (no OpenAI, Anthropic, Google GenAI, Mistral, Cohere, OpenRouter, Groq,
  Ollama, vLLM, or llama.cpp SDK/API imports or dependencies in core).
- Built-in CLI model calls go strictly through the four user-owned CLIs in `MODEL_CLIS`, run with
  the user's own account: Claude Code (`claude -p`), Cursor (`cursor-agent -p`), GitHub Copilot
  (`copilot`), or Gemini CLI (`gemini -p`), requiring explicit `--remote` and passing the
  sensitivity gate (`personal`, `confidential`, and `sealed` never leave the machine).
- Optional external synthesis plugins (e.g., `koku-plugin-*`) must live in separate user-installed
  packages discovered via PEP 621 entry points (`koku.synthesis`) and may execute **only** through
  `ProviderMembrane` (`src/koku/services/membrane.py`), which enforces active `authz_grants`,
  `connector_registry.enabled`, `security/policy.py:plugin_locality` (`Locality x Sensitivity`),
  outbound `Redactor` scrubbing, and token budget caps.
- Data connectors (`src/koku/resolvers/mcp_caller.py`) are never model runtimes or agent CLIs
  (`NOT_CONNECTORS`).
- Local embeddings and rerankers (hashing encoder, offline ONNX FastEmbed/FlashRank, or offline
  BGE-M3) are non-generative and stay on the machine.
- Enforced in code by `MODEL_CLIS` / `require_model_cli` (`src/koku/mining/cli_provider.py`),
  `NOT_CONNECTORS` (`src/koku/resolvers/mcp_caller.py`), `security/policy.py:plugin_locality`,
  and `ProviderMembrane` (`src/koku/services/membrane.py`). Enforced in CI by
  `tests/test_engine.py`, `tests/test_m2_plugins_and_transport.py`, `tests/security/test_policy.py`,
  and `tests/test_agent_hooks.py`.
- Each agent also runs one pre-tool hook, `.claude/hooks/block-external-models.py`:
  - Claude Code, from `.claude/settings.json`;
  - Cursor, from `.cursor/hooks.json`;
  - Copilot, from `.github/hooks/model-guardrail.json`.

  The hook refuses uncontracted external model calls or SDK installs before they run.
- Do not weaken any of them.
