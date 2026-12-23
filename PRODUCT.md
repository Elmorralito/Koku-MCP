# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

The only visual surfaces are two loopback pages served on 127.0.0.1 (the teaching page and the explorer). They are a review aid. The product itself is the `koku` CLI and the MCP tools.

## Users

Engineers who work with Claude Code or Cursor on a repository and want their agents to know the team's rules, decisions, and definitions. They review and teach koku through the local pages when a memory needs checking.

## Product Purpose

koku puts a team's business context on the record. It mines rules, decisions, and definitions from documents, tickets, and sessions, anchors each statement to hash-checkable evidence, and serves verified, trust-scored context to AI agents over MCP. It says plainly what is on record and what is not.

There is one knowledge graph per environment. Any agent CLI, and any agent connected to the koku MCP, can retrieve it, manage it, and add to it. What one of them records is what the others are served.

Success means an agent answers from what the team actually recorded, and says so when nothing is on record.

## Positioning

Local, encrypted, and yours. Every statement points back to its evidence, and the answer to "is this on record?" is part of the answer. Memory changes made by a person wait for that person's approval.

## Operating Context

- Installed with `npx github:Elmorralito/koku-mcp install` (macOS or Linux, uv, Node 18 or later). The install runs `koku setup` for the project and registers the MCP server with Claude Code and Cursor.
- `koku engine` runs as a background process on a Unix socket, or as a login service (`koku service install`).
- Session sources are Claude Code transcripts and Cursor chat and agent history, read only when a person opts in.
- The teaching page and the explorer open from the CLI on a one-time link and run only while the engine is up.

## Capabilities and Constraints

- Session ingestion is opt-in, read-only, incremental, limited to sessions whose folder is inside the environment's root, and redacted before storage.
- Models are called only through the user's own Claude Code CLI (`claude -p`), Cursor CLI (`cursor-agent -p`), or GitHub Copilot CLI (`copilot`), and only on an explicit `--remote` run gated by sensitivity labels. No other model SDK, HTTP model API, or agent is used (see `AGENTS.md`).
- Recall is model-free. It does not yet handle reworded questions well.
- The project is pre-alpha.

The two local pages are a review aid, not the main product surface. Whether koku goes further is an open decision: the legacy-item spike weighs it (see `docs/v2/00-status-review.md`).

## Evidence on Hand

- Design records in `docs/v2/` and accepted decisions in `docs/v2/decisions/`. ADR-055 to ADR-063 are still marked "Proposed".
- Test fixtures under `tests/fixtures/`.
- No customers, testimonials, case studies, press, pricing, or benchmarks exist for this product. Future work must not invent any of them.

## Product Principles

- One graph. An agent CLI and an MCP client read and write the same record.
- Every statement names its evidence, and a missing answer is stated, never filled in.
- A person approves every change to memory. An agent may propose a change but cannot make it.
- Models run only through the user's own CLIs, and only when the user asks for it.
- Local first: nothing leaves the machine unless the user asks for it and the sensitivity label allows it.
