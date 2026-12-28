-- PostgreSQL 17 首次部署基线，需在独立空库执行。重复执行会回滚，禁止覆盖已有表。

BEGIN;

CREATE TABLE atlas_accounts (
    id VARCHAR(64) NOT NULL,
    username VARCHAR(100) NOT NULL,
    name VARCHAR(120) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    role VARCHAR(24) NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    enabled BOOLEAN NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (username)
);

CREATE TABLE atlas_audit (
    id VARCHAR(40) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    user_id VARCHAR(128) NOT NULL,
    action VARCHAR(160) NOT NULL,
    resource VARCHAR(512) NOT NULL,
    detail JSON NOT NULL,
    created_at BIGINT NOT NULL,
    PRIMARY KEY (id)
);

CREATE INDEX ix_atlas_audit_shop_id ON atlas_audit (shop_id);

CREATE TABLE atlas_login_rate (
    key VARCHAR(64) NOT NULL,
    hits INTEGER NOT NULL,
    until BIGINT NOT NULL,
    PRIMARY KEY (key)
);

CREATE INDEX ix_atlas_login_rate_until ON atlas_login_rate (until);

CREATE TABLE asset_sources (
    id VARCHAR(36) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    source VARCHAR(64) NOT NULL,
    external_id VARCHAR(200) NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    kind VARCHAR(10) NOT NULL,
    mime VARCHAR(40) NOT NULL,
    duration_ms INTEGER NOT NULL,
    size INTEGER NOT NULL,
    media BYTEA NOT NULL,
    generation INTEGER NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_asset_import UNIQUE (shop_id, source, external_id),
    CONSTRAINT uq_asset_source_shop UNIQUE (shop_id, id)
);

CREATE TABLE asset_revisions (
    shop_id VARCHAR(100) NOT NULL,
    asset_id VARCHAR(36) NOT NULL,
    version INTEGER NOT NULL,
    user_id VARCHAR(128) NOT NULL,
    contents JSON NOT NULL,
    PRIMARY KEY (shop_id, asset_id, version)
);

CREATE TABLE atlas_sessions (
    digest VARCHAR(64) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    expires BIGINT NOT NULL,
    PRIMARY KEY (digest),
    FOREIGN KEY(user_id) REFERENCES atlas_accounts (id) ON DELETE CASCADE
);

CREATE INDEX ix_atlas_sessions_user_id ON atlas_sessions (user_id);

CREATE INDEX ix_atlas_sessions_expires ON atlas_sessions (expires);

CREATE TABLE rag_assets (
    id VARCHAR(36) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    source_id VARCHAR(36) NOT NULL,
    generation INTEGER NOT NULL,
    source VARCHAR(64) NOT NULL,
    external_id VARCHAR(200) NOT NULL,
    product_id VARCHAR(80) NOT NULL,
    kind VARCHAR(10) NOT NULL,
    title VARCHAR(200) NOT NULL,
    description TEXT NOT NULL,
    owner VARCHAR(100) NOT NULL,
    maintainer VARCHAR(100) NOT NULL,
    category VARCHAR(80) NOT NULL,
    tags JSON NOT NULL,
    manual_question TEXT,
    retrieval_text TEXT NOT NULL,
    enhanced_text TEXT NOT NULL,
    enhancement_status VARCHAR(16) NOT NULL,
    enhancement_error VARCHAR(200) NOT NULL,
    enhancement_mode VARCHAR(100) NOT NULL,
    sync_status VARCHAR(16) NOT NULL,
    sync_error VARCHAR(200) NOT NULL,
    receipt VARCHAR(200) NOT NULL,
    lease_token VARCHAR(36) NOT NULL,
    lease_until BIGINT NOT NULL,
    status VARCHAR(16) NOT NULL,
    review_note VARCHAR(500) NOT NULL,
    reviewer VARCHAR(100) NOT NULL,
    version INTEGER NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
    duration_ms INTEGER NOT NULL,
    start_ms INTEGER NOT NULL,
    end_ms INTEGER NOT NULL,
    cut BYTEA,
    media_size INTEGER NOT NULL,
    mime VARCHAR(40) NOT NULL,
    model VARCHAR(150) NOT NULL,
    manual_embedding VECTOR(1024) NOT NULL,
    embedding VECTOR(1024) NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(shop_id, source_id) REFERENCES asset_sources (shop_id, id),
    CONSTRAINT uq_asset_window UNIQUE (shop_id, source_id, generation, start_ms, end_ms),
    CONSTRAINT ck_asset_kind CHECK (kind IN ('text','image','video')),
    CONSTRAINT ck_asset_state CHECK (status IN ('pending','approved','rejected','withdrawn','retired')),
    CONSTRAINT ck_asset_bounds CHECK (start_ms >= 0 AND end_ms >= start_ms AND end_ms <= duration_ms)
);

CREATE INDEX ix_asset_cosine ON rag_assets USING hnsw (embedding vector_cosine_ops) WHERE status = 'approved';

CREATE INDEX ix_asset_scope ON rag_assets (shop_id, product_id, status, kind);

CREATE INDEX ix_asset_recent ON rag_assets (shop_id, updated_at, id);

COMMIT;
