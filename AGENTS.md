# Agent rules for koku-mcp

## Models and agents: CLI only (hard rule, ADR-066)

- Every model call, by koku and by any agent working on this repository, goes through one of
  three CLIs, run with the user's own account: the Claude Code CLI (`claude -p`), the Cursor
  CLI (`cursor-agent -p`) or the GitHub Copilot CLI (`copilot`).
- Never connect to any other model or agent: no model SDK or HTTP model API (OpenAI, Anthropic
  API, Google, Mistral, Cohere, OpenRouter, Groq, ...), no local model runtime (Ollama, LM
  Studio, vLLM, llama.cpp, ...), no other agent CLI (aider, codex, gemini, goose, `llm`, ...),
  and no MCP server that is a model or an agent. Not in code, scripts, tests, hooks or commands.
- A model call koku makes is remote: it needs the user's explicit `--remote` and passes the
  sensitivity gate (`personal`, `confidential` and `sealed` never leave the machine).
- Local embeddings (the hashing encoder, or BGE-M3 loaded offline) are not model calls; they
  stay on the machine.
- Enforced in code by `MODEL_CLIS` / `require_model_cli` (`src/koku/mining/cli_provider.py`)
  and `NOT_CONNECTORS` (`src/koku/resolvers/mcp_caller.py`). In CI it is enforced by
  `tests/test_engine.py` (`test_models_only_through_the_three_clis`,
  `test_no_model_sdk_in_dependencies_or_scripts`) and `tests/test_agent_hooks.py`.
- Each agent also runs one pre-tool hook, `.claude/hooks/block-external-models.py`:
  - Claude Code, from `.claude/settings.json`;
  - Cursor, from `.cursor/hooks.json`;
  - Copilot, from `.github/hooks/model-guardrail.json`.

  The hook refuses the call before it runs.
- Do not weaken any of them.
