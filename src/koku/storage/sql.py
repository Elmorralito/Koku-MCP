"""SQL text the environment file runs. No logic, and no user content (docs/v1/04 §5)."""

from __future__ import annotations

# VARIANT columns are read as JSON text: converting a VARIANT to a Python value hits the same
# per-value pandas import retry.
ASSET_SELECT = (
    "SELECT id, uri, kind, format, locale, resolver::JSON, asset_hash, domain, sensitivity, "
    "last_seen_at FROM assets"
)
STATEMENT_SELECT = (
    "SELECT id, type, text, asserted_by, certainty, statement_hash, status, trust, "
    "valid_from, valid_to, verified_at, verified_level, domain, sensitivity, provenance::JSON "
    "FROM statements"
)
EDGE_SELECT = (
    "SELECT src_id, dst_id, edge_type, weight, provenance, locator::JSON, created_at FROM edges"
)
#: Rows per multi-row INSERT when a batch of statements is written.
INSERT_ROWS = 200
INSERT_STATEMENTS = (
    "INSERT INTO statements (id, type, text, asserted_by, certainty, statement_hash, status, "
    "trust, valid_from, valid_to, verified_at, verified_level, domain, sensitivity, provenance) "
    "VALUES "
)
STATEMENT_ROW = "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?::JSON::VARIANT)"
INSERT_EVIDENCE = (
    "INSERT INTO evidence (statement_id, ordinal, role, asset_id, locator, hash, text) VALUES "
)
EVIDENCE_ROW = "(?, ?, ?, ?, ?::JSON::VARIANT, ?, ?)"
INSERT_RELOCATED = "INSERT INTO _relocated VALUES "
#: How :meth:`EnvironmentFile.relocated_copy` reads the tables a move rewrites. Every other
#: table, the ``fts`` index included, is copied as it is.
RELOCATED_ROWS = {
    ("main", "assets"): (
        "SELECT a.* REPLACE (coalesce(m.new_id, a.id) AS id, coalesce(m.new_uri, a.uri) AS uri) "
        "FROM {db}.main.assets a LEFT JOIN _relocated m ON a.id = m.old_id"
    ),
    ("main", "evidence"): (
        "SELECT e.* REPLACE (coalesce(m.new_id, e.asset_id) AS asset_id) "
        "FROM {db}.main.evidence e LEFT JOIN _relocated m ON e.asset_id = m.old_id"
    ),
    ("main", "statements"): (
        "SELECT s.* REPLACE (coalesce(r.asserted_by, s.asserted_by) AS asserted_by, "
        "coalesce(r.statement_hash, s.statement_hash) AS statement_hash) "
        "FROM {db}.main.statements s LEFT JOIN _reasserted r ON s.id = r.id "
        "ORDER BY s.domain, s.status, s.type, s.id"
    ),
    ("main", "edges"): (
        "SELECT e.* REPLACE (coalesce(s.new_id, e.src_id) AS src_id, "
        "coalesce(d.new_id, e.dst_id) AS dst_id) FROM {db}.main.edges e "
        "LEFT JOIN _relocated s ON e.src_id = s.old_id "
        "LEFT JOIN _relocated d ON e.dst_id = d.old_id"
    ),
}

CONCEPT_SELECT = "SELECT id, name, aliases::JSON, is_root, sense_of FROM concepts"
