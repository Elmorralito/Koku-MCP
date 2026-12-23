"""Versioned, forward-only schema for one environment file (``docs/v1/03-data-model.md`` §7).

Migrations are applied by :class:`koku.storage.environment.EnvironmentFile` inside one
transaction each, after a snapshot (docs/v1/04 §9; snapshots arrive with the engine). The
engine refuses to open a file whose ``schema_version`` is newer than :data:`SCHEMA_VERSION`.

Notes on types:

* ``VARIANT`` columns hold the semi-structured structs of §7 (resolver, locator, provenance,
  aliases, specs). Values are written as JSON and read back as Python objects.
* Timestamps are ``TIMESTAMP`` in UTC (naive on the wire, made aware at the Python boundary)
  so no ICU time-zone dependency is needed on the retrieval path.
* No foreign keys (§7): the engine enforces referential integrity.
* ART indexes follow ADR-004: only on selective equality columns. They are created in the
  migration. Idle maintenance (``EnvironmentFile.reorder_statements``) rewrites ``statements``
  in (domain, status, type) order and the indexes are maintained through that rewrite.
* ``embeddings`` is deliberately absent: it is created per model digest with a fixed
  dimension when the first embedding is written (§7, docs/v1/04 §15).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Migration:
    """One forward-only schema step."""

    version: int
    description: str
    statements: tuple[str, ...]


_V1_CORE: tuple[str, ...] = (
    # Bookkeeping -------------------------------------------------------------------------
    """
    CREATE TABLE schema_version (
        version     INTEGER   NOT NULL,
        applied_at  TIMESTAMP NOT NULL,
        description VARCHAR   NOT NULL
    )
    """,
    # Core nodes --------------------------------------------------------------------------
    """
    CREATE TABLE assets (
        id            VARCHAR PRIMARY KEY,
        uri           VARCHAR NOT NULL,
        kind          VARCHAR NOT NULL,
        format        VARCHAR NOT NULL,
        locale        VARCHAR NOT NULL,
        resolver      VARIANT NOT NULL,
        asset_hash    VARCHAR NOT NULL,
        domain        VARCHAR NOT NULL,
        sensitivity   VARCHAR NOT NULL,
        last_seen_at  TIMESTAMP NOT NULL,
        origin        VARIANT
    )
    """,
    """
    CREATE TABLE statements (
        id                  VARCHAR PRIMARY KEY,
        type                VARCHAR NOT NULL,
        text                VARCHAR NOT NULL,
        asserted_by         VARCHAR NOT NULL,
        certainty           VARCHAR NOT NULL,
        certainty_fields    VARIANT,
        statement_hash      VARCHAR NOT NULL,
        status              VARCHAR NOT NULL,
        trust               DOUBLE  NOT NULL CHECK (trust >= 0.0 AND trust <= 1.0),
        valid_from          TIMESTAMP,
        valid_to            TIMESTAMP,
        verified_at         TIMESTAMP,
        verified_level      TINYINT NOT NULL CHECK (verified_level BETWEEN 0 AND 4),
        domain              VARCHAR NOT NULL,
        sensitivity         VARCHAR NOT NULL,
        provenance          VARIANT NOT NULL,
        -- extension group 1 (values)
        value               VARIANT,
        key                 VARIANT,
        key_hash            VARCHAR,
        -- extension group 2 (derivations & scenarios)
        derivation          VARIANT,
        scenario_id         VARCHAR,
        self_contained      BOOLEAN,
        -- extension group 5 (provenance chains)
        stance              VARCHAR,
        reported_in         VARCHAR,
        author_kind         VARCHAR,
        -- session memory (Phase 3)
        session_id          VARCHAR,
        session_expires_at  TIMESTAMP
    )
    """,
    """
    CREATE TABLE evidence (
        statement_id  VARCHAR NOT NULL,
        ordinal       SMALLINT NOT NULL,
        role          VARCHAR NOT NULL,
        asset_id      VARCHAR NOT NULL,
        locator       VARIANT NOT NULL,
        hash          VARCHAR NOT NULL,
        text          VARCHAR,
        PRIMARY KEY (statement_id, ordinal)
    )
    """,
    """
    CREATE TABLE concepts (
        id        VARCHAR PRIMARY KEY,
        name      VARCHAR NOT NULL,
        aliases   VARIANT NOT NULL,
        is_root   BOOLEAN NOT NULL DEFAULT FALSE,
        sense_of  VARCHAR
    )
    """,
    """
    CREATE TABLE scenarios (
        id           VARCHAR PRIMARY KEY,
        name         VARCHAR NOT NULL,
        assumptions  VARIANT NOT NULL,
        domain       VARCHAR NOT NULL
    )
    """,
    # Graph -------------------------------------------------------------------------------
    """
    CREATE TABLE edges (
        src_id      VARCHAR NOT NULL,
        dst_id      VARCHAR NOT NULL,
        edge_type   VARCHAR NOT NULL,
        weight      DOUBLE  NOT NULL DEFAULT 1.0,
        provenance  VARCHAR NOT NULL DEFAULT '',
        locator     VARIANT,
        created_at  TIMESTAMP NOT NULL,
        PRIMARY KEY (src_id, dst_id, edge_type)
    )
    """,
    """
    CREATE TABLE adjacency (
        node_id    VARCHAR PRIMARY KEY,
        neighbors  STRUCT(edge_type VARCHAR, neighbor_id VARCHAR)[] NOT NULL
    )
    """,
    # Engine state --------------------------------------------------------------------------
    """
    CREATE TABLE extraction_cache (
        memo_key    VARCHAR PRIMARY KEY,
        result      VARIANT NOT NULL,
        created_at  TIMESTAMP NOT NULL
    )
    """,
    """
    CREATE TABLE recheck_queue (
        statement_id  VARCHAR NOT NULL,
        due_at        TIMESTAMP NOT NULL,
        reason        VARCHAR NOT NULL,
        PRIMARY KEY (statement_id, reason)
    )
    """,
    """
    CREATE TABLE sessions (
        session_id    VARCHAR PRIMARY KEY,
        env_id        VARCHAR NOT NULL,
        started_at    TIMESTAMP NOT NULL,
        last_seen_at  TIMESTAMP NOT NULL,
        delivered     VARIANT,
        pinned        VARIANT
    )
    """,
    """
    CREATE TABLE review_queue (
        item_id        VARCHAR PRIMARY KEY,
        kind           VARCHAR NOT NULL,
        payload        VARIANT NOT NULL,
        severity       VARCHAR NOT NULL,
        created_at     TIMESTAMP NOT NULL,
        request_state  VARCHAR
    )
    """,
    """
    CREATE TABLE rules (
        rule_id  VARCHAR NOT NULL,
        version  INTEGER NOT NULL,
        spec     VARIANT NOT NULL,
        PRIMARY KEY (rule_id, version)
    )
    """,
    """
    CREATE TABLE plans (
        plan_id  VARCHAR NOT NULL,
        version  INTEGER NOT NULL,
        spec     VARIANT NOT NULL,
        PRIMARY KEY (plan_id, version)
    )
    """,
    # ART indexes (ADR-004): selective equality columns only. -----------------------------
    "CREATE INDEX idx_assets_asset_hash ON assets (asset_hash)",
    "CREATE INDEX idx_evidence_hash ON evidence (hash)",
    "CREATE INDEX idx_statements_key_hash ON statements (key_hash)",
    "CREATE INDEX idx_statements_statement_hash ON statements (statement_hash)",
    "CREATE INDEX idx_edges_src ON edges (src_id)",
    "CREATE INDEX idx_edges_dst ON edges (dst_id)",
)

# Preserve mode (ADR-052). The blob key lives inside the file, so the data key that opens the file
# is the only key that opens a blob: destroying it shreds both.
_V2_PRESERVE: tuple[str, ...] = (
    """
    CREATE TABLE preserved (
        asset_id    VARCHAR NOT NULL,
        blob_id     VARCHAR NOT NULL,
        size        BIGINT NOT NULL,
        taken_at    TIMESTAMP NOT NULL,
        expires_at  TIMESTAMP,
        PRIMARY KEY (asset_id, blob_id)
    )
    """,
    """
    CREATE TABLE blob_key (
        id   INTEGER PRIMARY KEY,
        key  VARCHAR NOT NULL
    )
    """,
)

# Record-and-replay log (ADR-054). Holds what was asked and digests of what came back, never the
# answer text; the file is encrypted like everything else in it.
_V3_QUERY_LOG: tuple[str, ...] = (
    """
    CREATE TABLE query_log (
        seq         BIGINT PRIMARY KEY,
        logged_at   TIMESTAMP NOT NULL,
        plan        VARCHAR NOT NULL,
        params      VARCHAR NOT NULL,
        max_tokens  INTEGER NOT NULL,
        verdict     VARCHAR NOT NULL,
        digest      VARCHAR NOT NULL,
        nodes       VARCHAR NOT NULL,
        versions    VARCHAR NOT NULL,
        sources     VARCHAR NOT NULL
    )
    """,
)

# Memory (docs/v2/03-data-model.md, ADR-060): sessions, redacted turns, episodes, pointers,
# links, int8 vectors, budget and tombstones. JSON columns are VARCHAR holding JSON text. No raw
# transcript text is ever written here (ADR-056): ``mem_turns.text`` is the redacted text.
_V4_MEMORY: tuple[str, ...] = (
    """
    CREATE TABLE mem_sources (
        source       VARCHAR PRIMARY KEY,
        enabled      BOOLEAN NOT NULL,
        opted_in_at  TIMESTAMP NOT NULL,
        root         VARCHAR NOT NULL,
        settings     VARCHAR NOT NULL
    )
    """,
    """
    CREATE TABLE mem_cursors (
        source      VARCHAR NOT NULL,
        locator     VARCHAR NOT NULL,
        size        BIGINT NOT NULL,
        mtime       DOUBLE NOT NULL,
        "offset"    BIGINT NOT NULL,
        digest      VARCHAR NOT NULL,
        updated_at  TIMESTAMP NOT NULL,
        PRIMARY KEY (source, locator)
    )
    """,
    """
    CREATE TABLE mem_sessions (
        id           VARCHAR PRIMARY KEY,
        source       VARCHAR NOT NULL,
        external_id  VARCHAR NOT NULL,
        cwd          VARCHAR NOT NULL,
        branch       VARCHAR NOT NULL,
        title        VARCHAR NOT NULL,
        started_at   TIMESTAMP,
        ended_at     TIMESTAMP,
        turn_count   INTEGER NOT NULL,
        sensitivity  VARCHAR NOT NULL,
        status       VARCHAR NOT NULL,
        created_at   TIMESTAMP NOT NULL
    )
    """,
    """
    CREATE TABLE mem_turns (
        id           VARCHAR PRIMARY KEY,
        session_id   VARCHAR NOT NULL,
        seq          INTEGER NOT NULL,
        role         VARCHAR NOT NULL,
        kind         VARCHAR NOT NULL,
        text         VARCHAR NOT NULL,
        redactions   VARCHAR NOT NULL,
        raw_hash     VARCHAR NOT NULL,
        locator      VARCHAR NOT NULL,
        occurred_at  TIMESTAMP,
        files        VARCHAR NOT NULL,
        tool         VARCHAR NOT NULL,
        sensitivity  VARCHAR NOT NULL,
        episode_id   VARCHAR,
        created_at   TIMESTAMP NOT NULL
    )
    """,
    """
    CREATE TABLE mem_episodes (
        id           VARCHAR PRIMARY KEY,
        session_id   VARCHAR NOT NULL,
        first_seq    INTEGER NOT NULL,
        last_seq     INTEGER NOT NULL,
        started_at   TIMESTAMP,
        ended_at     TIMESTAMP,
        title        VARCHAR NOT NULL,
        summary      VARCHAR NOT NULL,
        files        VARCHAR NOT NULL,
        sensitivity  VARCHAR NOT NULL,
        status       VARCHAR NOT NULL,
        pointer_pass VARCHAR,
        created_at   TIMESTAMP NOT NULL
    )
    """,
    """
    CREATE TABLE mem_pointers (
        id              VARCHAR PRIMARY KEY,
        kind            VARCHAR NOT NULL,
        subject         VARCHAR NOT NULL,
        object          VARCHAR NOT NULL,
        text            VARCHAR NOT NULL,
        polarity        VARCHAR NOT NULL,
        strength        DOUBLE NOT NULL,
        trust           DOUBLE NOT NULL CHECK (trust >= 0.0 AND trust <= 1.0),
        tier            VARCHAR NOT NULL,
        model           VARCHAR NOT NULL,
        prompt_version  VARCHAR NOT NULL,
        evidence        VARCHAR NOT NULL,
        key_hash        VARCHAR NOT NULL,
        valid_from      TIMESTAMP,
        valid_to        TIMESTAMP,
        status          VARCHAR NOT NULL,
        superseded_by   VARCHAR,
        reinforced_at   TIMESTAMP,
        sensitivity     VARCHAR NOT NULL,
        created_at      TIMESTAMP NOT NULL,
        updated_at      TIMESTAMP NOT NULL
    )
    """,
    """
    CREATE TABLE mem_links (
        src_id      VARCHAR NOT NULL,
        dst_id      VARCHAR NOT NULL,
        link_type   VARCHAR NOT NULL,
        weight      DOUBLE NOT NULL,
        basis       VARCHAR NOT NULL,
        created_at  TIMESTAMP NOT NULL,
        PRIMARY KEY (src_id, dst_id, link_type)
    )
    """,
    """
    CREATE TABLE mem_vectors (
        node_id     VARCHAR NOT NULL,
        model       VARCHAR NOT NULL,
        dim         INTEGER NOT NULL,
        vec         TINYINT[] NOT NULL,
        text_hash   VARCHAR NOT NULL,
        created_at  TIMESTAMP NOT NULL,
        PRIMARY KEY (node_id, model)
    )
    """,
    """
    CREATE TABLE mem_budget (
        day         DATE NOT NULL,
        tier        VARCHAR NOT NULL,
        runs        INTEGER NOT NULL,
        tokens_in   BIGINT NOT NULL,
        tokens_out  BIGINT NOT NULL,
        PRIMARY KEY (day, tier)
    )
    """,
    """
    CREATE TABLE mem_tombstones (
        raw_hash      VARCHAR PRIMARY KEY,
        node_id       VARCHAR NOT NULL,
        reason        VARCHAR NOT NULL,
        forgotten_at  TIMESTAMP NOT NULL
    )
    """,
    """
    CREATE TABLE mem_salt (
        id    INTEGER PRIMARY KEY,
        salt  VARCHAR NOT NULL
    )
    """,
    "CREATE INDEX idx_mem_turns_session ON mem_turns (session_id)",
    "CREATE INDEX idx_mem_turns_raw_hash ON mem_turns (raw_hash)",
    "CREATE INDEX idx_mem_pointers_key ON mem_pointers (key_hash)",
    "CREATE INDEX idx_mem_links_dst ON mem_links (dst_id)",
)

# Teaching (ADR-069): the audit log of a person's actions on memory pointers and statements. It is
# also the undo stack and the "asked recently" memory. ``before``/``after``/``why`` hold user
# content (encrypted with the file, never logged); forgetting a node scrubs them.
_V5_TEACH: tuple[str, ...] = (
    """
    CREATE TABLE mem_teach_log (
        id          VARCHAR PRIMARY KEY,
        acted_at    TIMESTAMP NOT NULL,
        actor       VARCHAR NOT NULL,
        action      VARCHAR NOT NULL,
        targets     VARCHAR NOT NULL,
        result_id   VARCHAR,
        why         VARCHAR NOT NULL,
        before      VARCHAR NOT NULL,
        after       VARCHAR NOT NULL,
        undo_of     VARCHAR,
        undone_by   VARCHAR,
        scrubbed    BOOLEAN NOT NULL
    )
    """,
    "CREATE INDEX idx_mem_teach_log_result ON mem_teach_log (result_id)",
)

#: Schema v6: drop vestigial v1 tables, add federated refs, context cards & orchestration DAG.
_V6_ORCH_AND_FEDERATION: tuple[str, ...] = (
    # Drop vestigial v1 tables (D7)
    "DROP TABLE IF EXISTS extraction_cache",
    "DROP TABLE IF EXISTS recheck_queue",
    "DROP TABLE IF EXISTS rules",
    "DROP TABLE IF EXISTS plans",
    "DROP TABLE IF EXISTS review_queue",
    "DROP TABLE IF EXISTS adjacency",
    "DROP TABLE IF EXISTS preserved",
    "DROP TABLE IF EXISTS blob_key",
    "DROP TABLE IF EXISTS query_log",
    # Upgrade mem_pointers for rich detail & cross-vault promote stubs
    "ALTER TABLE mem_pointers ADD COLUMN IF NOT EXISTS detail VARCHAR DEFAULT ''",
    "ALTER TABLE mem_pointers ADD COLUMN IF NOT EXISTS canonical_urn VARCHAR",
    # Zero-read context cards (Token Economy D8)
    """
    CREATE TABLE IF NOT EXISTS mem_context_cards (
        card_id          VARCHAR PRIMARY KEY,
        card_kind        VARCHAR NOT NULL
                         CHECK (card_kind IN ('user_profile', 'project_snapshot', 'doc_digest')),
        scope_id         VARCHAR NOT NULL,
        summary          VARCHAR NOT NULL,
        token_est        INTEGER NOT NULL,
        source_urns_json VARCHAR NOT NULL DEFAULT '[]',
        updated_at       TIMESTAMP NOT NULL
    )
    """,
    # Cross-vault canonical reference & override edges (D3)
    """
    CREATE TABLE IF NOT EXISTS mem_cross_refs (
        local_id       VARCHAR NOT NULL,
        target_urn     VARCHAR NOT NULL,
        relation       VARCHAR NOT NULL
                       CHECK (relation IN ('applies', 'governed_by', 'overrides', 'promoted_to')),
        created_by     VARCHAR NOT NULL,
        created_at     TIMESTAMP NOT NULL,
        PRIMARY KEY (local_id, target_urn, relation)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_mem_cross_refs_target ON mem_cross_refs (target_urn)",
    # Isolated project orchestration DAG
    """
    CREATE TABLE IF NOT EXISTS orch_projects (
        id             VARCHAR PRIMARY KEY,
        name           VARCHAR NOT NULL,
        goal           VARCHAR NOT NULL,
        status         VARCHAR NOT NULL DEFAULT 'active',
        created_at     TIMESTAMP NOT NULL,
        updated_at     TIMESTAMP NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS orch_stages (
        id             VARCHAR PRIMARY KEY,
        project_id     VARCHAR NOT NULL,
        seq_order      INTEGER NOT NULL,
        name           VARCHAR NOT NULL,
        exit_criteria  VARCHAR NOT NULL DEFAULT '',
        status         VARCHAR NOT NULL DEFAULT 'pending',
        created_at     TIMESTAMP NOT NULL,
        updated_at     TIMESTAMP NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS orch_work_items (
        id             VARCHAR PRIMARY KEY,
        stage_id       VARCHAR NOT NULL,
        title          VARCHAR NOT NULL,
        description    VARCHAR NOT NULL DEFAULT '',
        kind           VARCHAR NOT NULL DEFAULT 'task',
        priority       VARCHAR NOT NULL DEFAULT 'P2',
        status         VARCHAR NOT NULL DEFAULT 'backlog',
        external_uri   VARCHAR,
        sensitivity    VARCHAR NOT NULL DEFAULT 'internal',
        created_at     TIMESTAMP NOT NULL,
        updated_at     TIMESTAMP NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_orch_work_items_stage ON orch_work_items (stage_id)",
    "CREATE INDEX IF NOT EXISTS idx_orch_work_items_ext ON orch_work_items (external_uri)",
    """
    CREATE TABLE IF NOT EXISTS orch_steps (
        id                  VARCHAR PRIMARY KEY,
        work_item_id        VARCHAR NOT NULL,
        seq_order           INTEGER NOT NULL,
        title               VARCHAR NOT NULL,
        instructions        VARCHAR NOT NULL DEFAULT '',
        acceptance_criteria VARCHAR NOT NULL DEFAULT '',
        status              VARCHAR NOT NULL DEFAULT 'pending',
        preferred_agent     VARCHAR,
        touched_paths_json  VARCHAR NOT NULL DEFAULT '[]',
        required_connectors VARCHAR NOT NULL DEFAULT '[]',
        created_at          TIMESTAMP NOT NULL,
        updated_at          TIMESTAMP NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_orch_steps_work ON orch_steps (work_item_id)",
    """
    CREATE TABLE IF NOT EXISTS orch_step_edges (
        src_step_id    VARCHAR NOT NULL,
        dst_step_id    VARCHAR NOT NULL,
        edge_type      VARCHAR NOT NULL
                       CHECK (edge_type IN ('depends_on', 'blocks', 'related_to')),
        created_at     TIMESTAMP NOT NULL,
        PRIMARY KEY (src_step_id, dst_step_id, edge_type)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS orch_leases (
        step_id           VARCHAR PRIMARY KEY,
        agent_id          VARCHAR NOT NULL,
        session_id        VARCHAR NOT NULL,
        locked_paths_json VARCHAR NOT NULL DEFAULT '[]',
        claimed_at        TIMESTAMP NOT NULL,
        expires_at        TIMESTAMP NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS orch_handoffs (
        id                 VARCHAR PRIMARY KEY,
        step_id            VARCHAR NOT NULL,
        agent_id           VARCHAR NOT NULL,
        outcome            VARCHAR NOT NULL CHECK (outcome IN ('done', 'partial', 'blocked')),
        summary            VARCHAR NOT NULL,
        evidence_refs_json VARCHAR NOT NULL DEFAULT '[]',
        created_at         TIMESTAMP NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_orch_handoffs_step ON orch_handoffs (step_id)",
    """
    CREATE TABLE IF NOT EXISTS orch_external_refs (
        external_uid      VARCHAR PRIMARY KEY,
        display_uri       VARCHAR NOT NULL,
        provider          VARCHAR NOT NULL,
        connector_id      VARCHAR NOT NULL,
        remote_status     VARCHAR NOT NULL,
        remote_etag       VARCHAR NOT NULL DEFAULT '',
        content_hash      VARCHAR NOT NULL,
        title_redacted    VARCHAR NOT NULL,
        summary_redacted  VARCHAR NOT NULL,
        remote_updated_at TIMESTAMP,
        last_synced_at    TIMESTAMP NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_orch_ext_display_uri ON orch_external_refs (display_uri)",
)

MIGRATIONS: tuple[Migration, ...] = (
    Migration(version=1, description="core schema (ADR-010, docs/v1/03 §7)", statements=_V1_CORE),
    Migration(
        version=2,
        description="preserve mode: snapshots index and blob key (ADR-052)",
        statements=_V2_PRESERVE,
    ),
    Migration(
        version=3,
        description="record-and-replay query log (ADR-054)",
        statements=_V3_QUERY_LOG,
    ),
    Migration(
        version=4,
        description="memory: sessions, turns, episodes, pointers, vectors (ADR-060)",
        statements=_V4_MEMORY,
    ),
    Migration(
        version=5,
        description="teaching: audit log of human actions (ADR-069)",
        statements=_V5_TEACH,
    ),
    Migration(
        version=6,
        description="drop dead v1 tables, add federated refs, context cards and orch DAG",
        statements=_V6_ORCH_AND_FEDERATION,
    ),
)

SCHEMA_VERSION: int = MIGRATIONS[-1].version

#: Tables that exist in every environment file; used by ``status`` and by tests.
CORE_TABLES: tuple[str, ...] = (
    "schema_version",
    "assets",
    "statements",
    "evidence",
    "concepts",
    "scenarios",
    "edges",
    "sessions",
)

#: Orchestration DAG tables added by schema v6.
ORCH_TABLES: tuple[str, ...] = (
    "orch_projects",
    "orch_stages",
    "orch_work_items",
    "orch_steps",
    "orch_step_edges",
    "orch_leases",
    "orch_handoffs",
    "orch_external_refs",
)

#: Memory tables added by schema v4, v5, and v6.
MEMORY_TABLES: tuple[str, ...] = (
    "mem_sources",
    "mem_cursors",
    "mem_sessions",
    "mem_turns",
    "mem_episodes",
    "mem_pointers",
    "mem_links",
    "mem_vectors",
    "mem_budget",
    "mem_tombstones",
    "mem_salt",
    "mem_teach_log",
    "mem_context_cards",
    "mem_cross_refs",
)
