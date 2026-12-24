# [AI-DRAFT] ADR-066: Models only through the Claude Code, Cursor or Copilot CLI; no other model or agent

**Status:** Superseded by `ADR-073-policy-enveloped-plugin-contract.md` (originally accepted
2026-11-12; extended ADR-064 with the GitHub Copilot CLI).

## Decision
- Every model call koku makes, and every model call an agent working on this repository makes,
  goes through one of three CLIs with the user's own account: `claude -p`, `cursor-agent -p` or
  `copilot`. Providers and pointer tiers are `claude`, `cursor` and `copilot`.
- Nothing connects to any other model or agent: no model SDK or HTTP model API, no local model
  runtime (Ollama and the like), no other agent CLI, and no MCP connector that is a model or an
  agent.
- Copilot runs non-interactively with the prompt on stdin, `-s`, `--no-ask-user`,
  `--deny-tool=shell` and `--deny-tool=write`, in an isolated empty directory, per GitHub's CLI
  reference. It has not been run against an installed `copilot` on the owner's machine yet.

## Enforcement
- **Code:** `MODEL_CLIS` / `require_model_cli` in `src/koku/mining/cli_provider.py` refuse any
  other binary before a process starts (`CTX-SEC-062`); `make_provider` accepts only the three
  provider names; `NOT_CONNECTORS` in `src/koku/resolvers/mcp_caller.py` refuses a connector
  command that is a model runtime or an agent CLI.
- **CI:** `tests/test_engine.py::test_models_only_through_the_three_clis` fails if any module
  imports a model SDK or names a model API host or the local model port, and checks the runtime
  refusals and that the Copilot prompt never appears in argv.
  `test_no_model_sdk_in_dependencies_or_scripts` fails if `pyproject.toml`, `poetry.lock` or
  `package.json` lists a model SDK, or if `launcher/` or `.github/scripts/` names a model API host.
- **Agents:** `AGENTS.md` (also loaded by `CLAUDE.md` and `.cursor/rules/models-cli-only.mdc`)
  states the rule. One pre-tool hook script, `.claude/hooks/block-external-models.py`, is wired
  into all three agents:
  - Claude Code: `.claude/settings.json` `PreToolUse` on Bash, WebFetch and `mcp__*` tools, with
    `onFailure: block`.
  - Cursor: `.cursor/hooks.json` `beforeShellExecution` and `beforeMCPExecution`, with
    `failClosed`.
  - GitHub Copilot: `.github/hooks/model-guardrail.json` `preToolUse`.

  It refuses a command, URL or MCP server that reaches any of these:
  - a model API host;
  - a local model port (11434, 1234);
  - a model runtime or agent CLI, including through `npx`, `uvx`, `pipx run` or `python -m`;
  - a model SDK install;
  - a model runtime container;
  - an MCP server that is a model or an agent.

  Heredoc bodies and mere mentions of a name are not calls and pass. An unreadable call is
  refused. `tests/test_agent_hooks.py` keeps its lists equal to `MODEL_CLIS` and
  `NOT_CONNECTORS`, covers every host the CI scan knows, and checks that the script still parses
  as Python 3.9, since it runs on the system `python3`.

## Consequences
- Local embeddings (hashing encoder; BGE-M3 loaded offline) are not model calls and stay.
- A remote evidence connector (Slack, Jira) is still allowed: it is a data tool.
- The hooks are a first line, not the enforcement: a person can turn them off on their machine.
  Arbitrary code, such as `python -c` or a file an agent writes, is left to the code checks and
  CI. Copilot lets a call through when the hook times out.
