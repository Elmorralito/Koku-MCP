# [AI-DRAFT] Briefing: what koku does

*2026-11-13. Written with Claude Code from the repository on branch `patch/init` (commit
`4906ba0`, PR Elmorralito/koku-mcp#1) and `docs/v2/00-status-review.md`. Review it before you
share it. Spike: legacy-item.*

## In one paragraph

koku is a local MCP server that gives AI coding agents a long-term memory. It reads your own
Claude Code and Cursor sessions, plus the docs and code of one project folder you choose. It
stores what it reads in an encrypted file on your machine. Agents can then ask it what was
decided, why, by whom, and what is still open, and every answer points back to evidence they
can check. It runs no model to answer, and by default nothing leaves the laptop.

## The problem it addresses

- Decisions, corrections and preferences made in agent sessions are lost when the session ends.
  Claude Code also deletes its transcripts after 30 days by default.
- Context documents keep piling up, so each new session starts from zero or spends tokens
  re-reading them.
- An agent has no private, checkable way to answer "what did we decide about X, and why?"

## How it works

1. **You draw the boundary.** Each project folder becomes an *environment* with its own
   encrypted DuckDB file. The key is held in the OS keychain, and you get a recovery key.
2. **You opt sources in.** Sources are read-only and off until you enable them:
   - Claude Code transcripts;
   - Cursor chat and agent history;
   - the project's own files: markdown, CSV/XLSX, configs, ADRs, glossaries, CODEOWNERS and code
     symbols.

   koku reads only sessions started inside the environment's folder. It redacts credentials
   and personal data before storing anything, and never stores tool output or model reasoning.
3. **It builds memory.** Sessions are grouped into episodes and linked across apps through the
   files they touched. Memory fades over time, newer facts replace older ones, and you can make
   it forget a session or a whole source.
4. **It writes pointers.** Rules (no model, no tokens) pick out short "tips":
   - decisions and the reasons for them;
   - who decided;
   - repeated corrections, which turn into preferences;
   - open threads.
5. **Agents recall.** Search combines local vectors with keyword search and weighs results by
   trust and strength. When the two rankings disagree, koku returns `INSUFFICIENT` instead of
   guessing.

## What agents and users see

| Surface | What it offers |
|---|---|
| MCP tools (read-only, no prompt) | `ctx_recall`, `ctx_pointers`, `ctx_search`, `ctx_context_for`, `ctx_get` |
| MCP tool (asks every time) | `ctx_record`, which saves a fact |
| CLI | `sources`, `ingest`, `recall`, `pointers`, `memory`, `eval --live`, `doctor`, `recovery-key`, `rotate-keys`, `purge` |
| Install | `npx github:Elmorralito/koku-mcp install` registers it with Claude Code and Cursor; `koku service install` starts the engine at login |

The v1 engine, which v2 builds on, still answers business-context questions (`define`, `why`,
`modify`, `assess`, `compare`), and every answer is tied to evidence whose hash can be checked.

## Guardrails

- **Models only through three CLIs (ADR-066).** Any model call goes through Claude Code
  (`claude -p`), Cursor (`cursor-agent -p`) or GitHub Copilot, using the user's own account. No
  model SDK, no HTTP model API and no local runtime such as Ollama. Code, a CI test and an agent
  hook enforce this.
- **Remote calls are opt-in.** A model call needs `--remote` and must pass a sensitivity gate.
  Data labelled `personal`, `confidential` or `sealed` never leaves the machine. Today no
  transcript text is sent to any model.
- **Private eval data stays private.** Live-eval inputs and outputs live in a gitignored folder.

## Where it stands

| Area | Status |
|---|---|
| Maturity | Pre-alpha prototype; PR #1 is a draft of 322 files that needs one human approval |
| Quality checks | 97 offline tests pass; ruff and mypy `--strict` are clean; all CI and security scans pass |
| Speed | Recall over 100,000 turns: 330 ms median, 343 ms P95 (target 400 ms) |
| Recall quality (owner's own sessions, frozen set) | Finds the answer first 46 % of the time and in the top 5 54 % of the time |
| Abstaining | Declined 3 of 7 unanswerable questions |
| Weak spot | When the question is reworded and shares only 1–2 words with the answer, top-5 recall drops to 15 % |
| Cost | Pointers spend 0 tokens; the optional model tier is off |

The recall figures come from one person's sessions on one machine. Treat them as early signals,
not benchmarks.

## Open decisions

1. **Value.** Does recall measurably save tokens or repeated questions on real project work?
2. **Encoder.** Keep the fast hashing encoder or switch to BGE-M3? Answering this needs a
   question set paraphrased by people.
3. **Redaction.** Is regex redaction enough, or should Presidio and a gitleaks pass be on by
   default?
4. **Remote tier.** Should any transcript-derived text ever reach a CLI model? The current
   answer is no.
5. **Boundary.** Should sessions from parent folders or Cursor subfolders be included?
6. **Path forward.** Keep it a personal tool, offer it to the team, or split PR #1 into
   reviewable pieces and merge.

## Read next

- `README.md`: install and usage
- `docs/v2/00-status-review.md`: what is built, measured and open
- `docs/INDEX.md` and `docs/v2/decisions/`: design and ADR-055 to ADR-067
