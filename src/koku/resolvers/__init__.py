"""Resolvers: how a source outside the checkout is re-read and re-checked (ADR-051).

Specifications in docs/v1/20-resolver-adapters.md. Local files are re-checked by
:mod:`koku.retrieval.freshness`; this package covers sources reached through the user's own
MCP connectors (Jira, Confluence, Slack). Rechecks read a cheap change signal first and cost
no model tokens.
"""
