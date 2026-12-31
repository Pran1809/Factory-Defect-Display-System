-- REVIEW ONLY. Do not run by hand: production is upgraded with the app's migration step (see PRODUCTION-UPGRADE-PLAN.md).
-- Migrations 0011 -> 0012 -> 0013 ("Customer requirements" hidden in the app) for PostgreSQL / Supabase.
-- Generated offline with "alembic upgrade 0010:0013 --sql" on 21/12/2026; no database was contacted.
-- NON-DESTRUCTIVE: nothing is dropped or deleted. complaints.customer_requirements and every value in it are
-- kept (the app no longer shows or edits it; approved Hindi / Tamil written from it stay valid and on the TV).
-- 0012 now changes nothing but the version number. 0013 only re-creates the column (empty) on a database where
-- an earlier, destructive 0012 already dropped it; on production (still at 0010/0011) it changes nothing.

BEGIN;

-- Running upgrade 0011 -> 0012

UPDATE alembic_version SET version_num='0012' WHERE alembic_version.version_num = '0011';

-- Running upgrade 0012 -> 0013

ALTER TABLE complaints ADD COLUMN IF NOT EXISTS customer_requirements TEXT;

UPDATE alembic_version SET version_num='0013' WHERE alembic_version.version_num = '0012';

COMMIT;
