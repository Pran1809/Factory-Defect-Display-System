-- REVIEW ONLY. Do not run by hand: production is upgraded with the app's migration step (see PRODUCTION-UPGRADE-PLAN.md).
-- Migration 0011 -> 0012 (remove "Customer requirements") for PostgreSQL / Supabase.
-- Generated offline with "alembic upgrade 0011:0012 --sql" on 21/12/2026; no database was contacted.
-- DESTRUCTIVE: the column and every customer-requirements text in it are deleted. Back up first.
--
-- Optional, before upgrading: see which complaints still have requirements text (it will be gone afterwards).
--   SELECT complaint_code, customer_requirements FROM complaints
--   WHERE customer_requirements IS NOT NULL AND customer_requirements <> '';
-- Their Hindi / Tamil (which also translated that text) will show "the English changed" and be written again
-- from the defect description alone. Complaints without requirements keep their approved translations.

BEGIN;

-- Running upgrade 0011 -> 0012

ALTER TABLE complaints DROP COLUMN customer_requirements;

UPDATE alembic_version SET version_num='0012' WHERE alembic_version.version_num = '0011';

COMMIT;
