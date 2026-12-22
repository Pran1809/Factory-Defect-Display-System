-- REVIEW ONLY. Do not run by hand: production is upgraded with the app's migration step (see PRODUCTION-UPGRADE-PLAN.md).
-- Migration 0010 -> 0011 (weekly TAFE sync: grouping per part number, repeats, expiry) for PostgreSQL / Supabase.
-- Generated offline with "alembic upgrade 0010:0011 --sql" on 18/12/2026; no database was contacted.
-- ADDITIVE: only new NULLable columns, one foreign key and two indexes. No existing row or value is changed.

BEGIN;

-- Running upgrade 0010 -> 0011

ALTER TABLE complaints ADD COLUMN group_key VARCHAR(100);

ALTER TABLE complaints ADD COLUMN expires_at TIMESTAMP WITHOUT TIME ZONE;

CREATE INDEX ix_complaints_group_key ON complaints (group_key);

ALTER TABLE defective_parts ADD COLUMN tafe_values TEXT;

ALTER TABLE defective_parts ADD COLUMN occurrences INTEGER;

ALTER TABLE tafe_notifications ADD COLUMN part_id INTEGER;

ALTER TABLE tafe_notifications ADD CONSTRAINT fk_tafe_notif_part FOREIGN KEY(part_id) REFERENCES defective_parts (id) ON DELETE SET NULL;

CREATE INDEX ix_tafe_notif_complaint ON tafe_notifications (complaint_id);

UPDATE alembic_version SET version_num='0011' WHERE alembic_version.version_num = '0010';

COMMIT;

