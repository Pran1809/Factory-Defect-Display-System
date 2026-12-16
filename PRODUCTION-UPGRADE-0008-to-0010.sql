-- REVIEW ONLY. Generated 16/12/2026 OFFLINE with:  alembic upgrade 0008:0010 --sql
-- (a dummy database address; no database was contacted). This is the exact SQL that migrations 0009 and 0010
-- would run on PostgreSQL. Do NOT paste it into Supabase: run the migration with alembic as described in
-- PRODUCTION-UPGRADE-PLAN.md, Appendix B2.

BEGIN;

-- Running upgrade 0008 -> 0009

ALTER TABLE complaints ADD COLUMN source VARCHAR(16) DEFAULT 'manual' NOT NULL;

ALTER TABLE complaints ADD COLUMN notification_no VARCHAR(20);

ALTER TABLE complaints ADD COLUMN notification_type VARCHAR(8);

ALTER TABLE complaints ADD COLUMN tips_level VARCHAR(4);

ALTER TABLE complaints ADD COLUMN tafe_status VARCHAR(80);

ALTER TABLE complaints ADD COLUMN tafe_values TEXT;

ALTER TABLE complaints ADD COLUMN locked_fields TEXT;

ALTER TABLE complaints ADD COLUMN tafe_conflicts TEXT;

ALTER TABLE complaints ADD COLUMN tafe_synced_at TIMESTAMP WITHOUT TIME ZONE;

ALTER TABLE complaints ADD CONSTRAINT uq_complaints_notification_no UNIQUE (notification_no);

CREATE TABLE tafe_notifications (
    id SERIAL NOT NULL, 
    notification_no VARCHAR(20) NOT NULL, 
    tips_level VARCHAR(4), 
    notification_type VARCHAR(8), 
    rejection_type VARCHAR(80), 
    notification_date DATE, 
    part_number VARCHAR(100), 
    part_desc VARCHAR(300), 
    plant VARCHAR(20), 
    qty INTEGER, 
    uom VARCHAR(10), 
    lot_no VARCHAR(60), 
    status VARCHAR(80), 
    priority_type VARCHAR(60), 
    defect_texts TEXT, 
    detail TEXT, 
    resp_days TEXT, 
    details_fetched_at TIMESTAMP WITHOUT TIME ZONE, 
    details_error VARCHAR(300), 
    last_seen_at TIMESTAMP WITHOUT TIME ZONE, 
    complaint_id INTEGER, 
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL, 
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(complaint_id) REFERENCES complaints (id) ON DELETE SET NULL, 
    UNIQUE (notification_no)
);

CREATE INDEX ix_tafe_notif_part ON tafe_notifications (part_number);

CREATE INDEX ix_tafe_notif_date ON tafe_notifications (notification_date);

CREATE TABLE sync_runs (
    id SERIAL NOT NULL, 
    run_key VARCHAR(60) NOT NULL, 
    trigger VARCHAR(16) NOT NULL, 
    status VARCHAR(16) NOT NULL, 
    tries INTEGER DEFAULT '1' NOT NULL, 
    date_from DATE NOT NULL, 
    date_to DATE NOT NULL, 
    plants VARCHAR(200) NOT NULL, 
    progress TEXT, 
    stats TEXT, 
    log TEXT, 
    error VARCHAR(500), 
    started_by_id INTEGER, 
    started_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    heartbeat_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    finished_at TIMESTAMP WITHOUT TIME ZONE, 
    PRIMARY KEY (id), 
    FOREIGN KEY(started_by_id) REFERENCES administrators (id) ON DELETE SET NULL, 
    UNIQUE (run_key)
);

CREATE INDEX ix_sync_runs_started ON sync_runs (started_at);

CREATE TABLE history_complaints (
    id SERIAL NOT NULL, 
    row_key VARCHAR(64) NOT NULL, 
    notification_no VARCHAR(20), 
    complaint_date DATE, 
    part_number VARCHAR(100), 
    part_desc VARCHAR(300), 
    qty INTEGER, 
    plant VARCHAR(20), 
    nonconformance TEXT, 
    category_raw VARCHAR(120), 
    category VARCHAR(120), 
    disposition VARCHAR(200), 
    remarks VARCHAR(300), 
    source_file VARCHAR(255), 
    imported_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    UNIQUE (row_key)
);

CREATE INDEX ix_history_part ON history_complaints (part_number);

CREATE INDEX ix_history_date ON history_complaints (complaint_date);

CREATE TABLE process_documents (
    id SERIAL NOT NULL, 
    doc_type VARCHAR(20) NOT NULL, 
    part_number VARCHAR(100), 
    part_name VARCHAR(200), 
    applies_to VARCHAR(500) NOT NULL, 
    doc_no VARCHAR(100), 
    title VARCHAR(255) NOT NULL, 
    original_filename VARCHAR(255) NOT NULL, 
    rows TEXT NOT NULL, 
    uploaded_by_id INTEGER, 
    uploaded_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(uploaded_by_id) REFERENCES administrators (id) ON DELETE SET NULL
);

CREATE TABLE root_cause_drafts (
    id SERIAL NOT NULL, 
    complaint_id INTEGER NOT NULL, 
    part_id INTEGER NOT NULL, 
    status VARCHAR(16) DEFAULT 'draft' NOT NULL, 
    content TEXT NOT NULL, 
    evidence TEXT, 
    model_name VARCHAR(100), 
    created_by_id INTEGER, 
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    reviewed_by_id INTEGER, 
    reviewed_at TIMESTAMP WITHOUT TIME ZONE, 
    PRIMARY KEY (id), 
    FOREIGN KEY(complaint_id) REFERENCES complaints (id) ON DELETE CASCADE, 
    FOREIGN KEY(part_id) REFERENCES defective_parts (id) ON DELETE CASCADE, 
    FOREIGN KEY(created_by_id) REFERENCES administrators (id) ON DELETE SET NULL, 
    FOREIGN KEY(reviewed_by_id) REFERENCES administrators (id) ON DELETE SET NULL
);

CREATE INDEX ix_rca_part ON root_cause_drafts (part_id, id);

UPDATE alembic_version SET version_num='0009' WHERE alembic_version.version_num = '0008';

-- Running upgrade 0009 -> 0010

CREATE TABLE app_settings (
    key VARCHAR(64) NOT NULL, 
    value TEXT, 
    updated_by_id INTEGER, 
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL, 
    PRIMARY KEY (key), 
    FOREIGN KEY(updated_by_id) REFERENCES administrators (id) ON DELETE SET NULL
);

ALTER TABLE defective_parts ADD COLUMN translation_errors TEXT;

UPDATE alembic_version SET version_num='0010' WHERE alembic_version.version_num = '0009';

COMMIT;

