# Production upgrade plan: schema 0008 → 0010 and Rejection Hub deployment

Written 16/12/2026 from an inspection of branch `pranesh` (commit `5cc03fd` plus the uncommitted phase 2–4
changes). **Nothing in this plan has been run.** Production Supabase was not contacted.

> **Decision (16/12/2026, project owner): Option A.** Upgrade the **existing production website in place**,
> keeping its **existing domain** and its **existing Supabase project** (database and `defect-media` bucket).
> No new Vercel project and no new Supabase project. This is approval of the *plan* only: no production
> operation, migration, Git operation or deployment has been approved yet.

---

## 0. Which production (decided: Option A)

`REJECTION-HUB.md` (section 4) plans the Rejection Hub as a **new, separate Vercel project with a new Supabase
project in Mumbai**. It says not to reuse the existing site's ("PPP") Tokyo database. The request for this phase
is to **upgrade the existing production Supabase (schema 0008) in place**. These are different plans:

| | A. Upgrade the existing production in place | B. New project (as REJECTION-HUB.md says) |
|---|---|---|
| Database | Existing Supabase, migrated 0008 → 0010 | New Supabase (Mumbai), migrated 0001 → 0010 |
| Existing complaints, photos, users | Kept and used by the new version | Stay in the old site; copy them across if wanted |
| Vercel region | Must be **Mumbai (`bom1`)**: TAFE only answers servers in India | Mumbai |
| Database distance | Mumbai function → Tokyo database (if the existing project is in Tokyo): slower, every request opens a new encrypted connection | Close (same region) |
| Old site | Replaced | Keeps running unchanged |

**Decided: option A.** The rest of this plan is written for option A only. REJECTION-HUB.md section 4 (new project,
new Mumbai database) does **not** apply to this upgrade; it should be updated in a later docs-only change so the two
documents do not disagree.

What option A means in practice:
- The **same domain** keeps serving the site; after the merge it serves the new version. Workers' TV and dashboard
  addresses do not change.
- The **same Supabase project** is migrated 0008 → 0010 in place. All complaints, parts, translations, photos,
  videos, administrators and history stay where they are; nothing is copied.
- The **same Vercel project** gets the new code from its production branch. Its existing environment variables are
  kept; only the ones in section 5 marked "new" are added (later, after approval).
- The function region becomes **Mumbai (`bom1`)** (from `vercel.json`), because TAFE only answers servers in India.
  The database stays in whatever region the existing Supabase project is in (see section 9, item 2).

---

## 1. Exact migration order

Production is at `0008`. Run, in this order (alembic does it in one command):

1. **`0009_rejection_hub`** (revises 0008)
2. **`0010_translation_workflow`** (revises 0009)

Checked on a scratch PostgreSQL 16 database: migrating 0001 → 0010 builds exactly the schema the code's models
describe. The only differences are 3 index *names* on `hindi_translations` / `tamil_translations` that date from
0004/0006 and are unrelated to this upgrade.

---

## 2. What changes in the database

### 0009: Rejection Hub (additive)

**Table `complaints`: 9 new columns + 1 unique constraint**

| Column | Type | Existing rows get |
|---|---|---|
| `source` | VARCHAR(16) NOT NULL, default `'manual'` | `'manual'` |
| `notification_no` | VARCHAR(20) NULL, **unique** (`uq_complaints_notification_no`) | NULL (many NULLs are allowed) |
| `notification_type` | VARCHAR(8) NULL | NULL |
| `tips_level` | VARCHAR(4) NULL | NULL |
| `tafe_status` | VARCHAR(80) NULL | NULL |
| `tafe_values` | TEXT NULL | NULL |
| `locked_fields` | TEXT NULL | NULL |
| `tafe_conflicts` | TEXT NULL | NULL |
| `tafe_synced_at` | TIMESTAMP NULL | NULL |

**New tables (empty at first)**

| Table | Purpose | Keys / indexes |
|---|---|---|
| `tafe_notifications` | every TAFE notification read | unique `notification_no`; FK `complaint_id → complaints.id` ON DELETE SET NULL; indexes on `part_number`, `notification_date` |
| `sync_runs` | sync history, progress and log | unique `run_key`; FK `started_by_id → administrators.id` SET NULL; index `started_at` |
| `history_complaints` | imported complaint register (analytics) | unique `row_key`; indexes `part_number`, `complaint_date` |
| `process_documents` | PFD / Control Plan uploads | FK `uploaded_by_id → administrators.id` SET NULL |
| `root_cause_drafts` | **retired** AI root-cause feature: created but never used by the current code | FKs to complaints / defective_parts (CASCADE) and administrators (SET NULL) |

### 0010: Translation workflow (additive)

| Change | Details |
|---|---|
| New table `app_settings` | `key` VARCHAR(64) PK, `value` TEXT, `updated_by_id → administrators.id` SET NULL, `updated_at` |
| `defective_parts.translation_errors` | TEXT NULL: last failed Hindi / Tamil attempt per language |

Note: the 0010 file's comment says the default mode is "automatic generation with manual approval". The code's
actual default (no row in `app_settings`) is **automatic generation AND automatic approval** after validation, as
required in phase 1. Only the comment is out of date.

---

## 3. Data-loss risks

| Action | Risk |
|---|---|
| `upgrade` 0008 → 0010 | **None expected.** Only adds columns (nullable or with a default) and new tables. No row is changed or deleted. On PostgreSQL the DDL is transactional: if anything fails, that migration rolls back completely. |
| Unique constraint on `complaints.notification_no` | Cannot fail on existing data: the column is new and all NULL. |
| `downgrade` 0010 → 0009 | Drops `app_settings` (the chosen translation mode) and `translation_errors`. Small loss. |
| `downgrade` 0009 → 0008 | **Drops every TAFE table and all TAFE fields of complaints** (notifications, sync history, field locks, register import, process documents). **Do not use** once TAFE data exists. Restore a backup instead, or keep the schema and roll back only the code (section 8). |
| **Automatic migration on startup** | The code default is `AUTO_MIGRATE=true`. If Vercel does **not** have `AUTO_MIGRATE=false`, the first start of the new version migrates production by itself, before any backup. **Check this first** (blocker 2). |
| First large TAFE sync | Since phase 2 there is no age limit: syncing years of history makes one **draft** per notification, plus 2 AI translation calls each (cost). Nothing is published automatically. |

---

## 4. Backup and recovery

**Before migrating, take two independent backups.**

1. **Supabase dashboard** → Project → Database → Backups.
   - Note the newest automatic backup's time. Daily backups and point-in-time recovery depend on the Supabase plan.
   - Free projects have no downloadable backup, so step 2 is essential there.
2. **Your own dump** from the PC.
   - Use the **Session pooler** (port 5432) or the direct connection, never the Transaction pooler (6543).
   - It needs the PostgreSQL client tools (`pg_dump`), the same major version as the server or newer.
   - Type the password at the prompt; don't put it in the command:
   ```powershell
   pg_dump --format=custom --no-owner --no-privileges `
     --host=aws-N-REGION.pooler.supabase.com --port=5432 `
     --username=postgres.PROJECT-REF --dbname=postgres `
     --file="C:\backups\defect-display-prod-before-0009-YYYYMMDD.dump"
   pg_restore --list "C:\backups\defect-display-prod-before-0009-YYYYMMDD.dump" | Select-Object -First 20   # readable?
   ```
3. **Write down the row counts** of the main tables. Run these in the Supabase SQL editor; they only read:
   ```sql
   select 'complaints' t, count(*) from complaints union all
   select 'defective_parts', count(*) from defective_parts union all
   select 'tamil_translations', count(*) from tamil_translations union all
   select 'hindi_translations', count(*) from hindi_translations union all
   select 'media_attachments', count(*) from media_attachments union all
   select 'administrators', count(*) from administrators union all
   select 'publication_events', count(*) from publication_events;
   select version_num from alembic_version;    -- must say 0008
   ```
4. **Photos and videos** live in the Supabase bucket `defect-media`. The migrations never touch it. No bucket backup
   is needed for this upgrade, but don't delete or move objects during it.

**Recovery (only if the database is damaged):**
- Use the Supabase dashboard's restore if your plan has one.
- Otherwise restore the dump into a **new, empty** project or database:
  `pg_restore --no-owner --no-privileges --dbname=... file.dump`
- Then point `DATABASE_URL` at it and redeploy the old version. (This is the only situation in which option A would
  leave the existing Supabase project, and only as an emergency, with its own approval.)
- **Never restore over the live database without a fresh dump of its current state.**

---

## 5. Production environment variables (names only, never values)

Set in Vercel → Project → Settings → Environment Variables (Production). **Sensitive** means: mark as Sensitive.

### Already needed by the current site: check they exist

| Variable | Required | Sensitive | Note |
|---|---|---|---|
| `DATABASE_URL` | yes | yes | Transaction pooler, port 6543 |
| `DATABASE_SSL` | yes | | `verify` |
| `DATABASE_SSL_ROOT_CERT` | yes | | `certs/supabase-ca.crt`; must be the CA of **this** Supabase project |
| `SECRET_KEY` | yes | yes | 32+ characters. Keep the existing one (changing it signs everyone out) |
| `SUPABASE_URL` | yes | | |
| `SUPABASE_SECRET_KEY` | yes | yes | secret / service_role key, never anon |
| `SUPABASE_BUCKET` | yes | | `defect-media` |
| `MEDIA_STORAGE` | yes | | `supabase` |
| **`AUTO_MIGRATE`** | **yes** | | **must be `false`** (section 3) |
| `MAX_VIDEO_MB` | Free plan | | `50` |
| `AI_TRANSLATION_ENABLED` | yes | | `true` |
| `ANTHROPIC_API_KEY` | yes | yes | |
| `ANTHROPIC_MODEL` | optional | | |

### New for this release

| Variable | Required | Sensitive | Note |
|---|---|---|---|
| `FUNCTION_MAX_SECONDS` | yes | | `300`, matches `maxDuration` in `vercel.json` (the code default is also 300) |
| `TAFE_USER` | for syncs | yes | leave **unset** until a real sync is approved (sync stays off) |
| `TAFE_PASS` | for syncs | yes | same |
| `CRON_SECRET` | for scheduled syncs | yes | 32+ random characters. **Leave unset until the schedule is approved**: without it every cron call is refused, so nothing syncs by itself |
| `TAFE_AUTO_AI` | optional | | default `true` (AI tidy + category after sync). `false` = translations only |
| `AUTO_TRANSLATE` | optional | | default `true` |
| `AUTO_APPROVE_TRANSLATIONS` | optional | | default `true` (still requires every validation check) |
| `TAFE_PLANTS`, `TAFE_SYNC_DAYS` | optional | | defaults `1000,1030` and `45` (look-back of each scheduled run) |
| `TAFE_URL`, `TAFE_COMPANY`, `TAFE_VENDOR` | optional | | TAFE defaults |

### Not used any more, or PC only
- `TAFE_COMPLAINT_DAYS`: removed in phase 2, ignored if present (safe to delete from Vercel).
- `TAFE_SCHEDULER`, `TAFE_SYNC_TIMES`: PC only. On Vercel the schedule comes from `vercel.json` crons + `CRON_SECRET`.
- Not needed on Vercel: `INITIAL_ADMIN_PASSWORD`, `TEST_DATABASE_URL`, `SOURCE_DATABASE_URL`, `TARGET_DATABASE_URL`.

---

## 6. Deployment sequence (option A: existing domain, existing Supabase, existing Vercel project)

New code needs schema 0010; old code keeps working on 0010 (every change is additive). So: **backup →
migrate → deploy**.

1. **Approvals:** this plan, the decisions in section 9, a maintenance window (outside 07:00–15:00 IST, when the
   cron slots are), and whether to tell the factory the TV may pause for a few minutes.
2. **Code:** commit the phase 2–4 changes on `pranesh`, push, open a PR into the **existing Vercel project's
   production branch** (Vercel → Settings → Git shows which one; the repository's `main` is at 0008). Review,
   **don't merge yet**. The domain stays attached to the same Vercel project, so no DNS change is needed.
3. **Preview check** (recommended): deploy the PR as a Vercel Preview pointed at a **copy** of the production
   database (restore the step-4 dump into a scratch database, never the production one), run migrations there,
   and do section 7 on it. Preview variables must point at the copy, so the Preview can never write to production.
4. **Vercel variables:** confirm `AUTO_MIGRATE=false`; add `FUNCTION_MAX_SECONDS=300`. Do **not** add `TAFE_*`
   credentials or `CRON_SECRET` yet.
5. **Backups:** section 4, steps 1–3. Keep the dump file and the row counts.
6. **Migrate** from the PC (Session pooler, port 5432; the password typed into a prompt or a temporary
   environment variable, never saved in a file that goes to git):
   ```powershell
   cd C:\project\Factory-Defect-Display-System-1\backend
   $env:DATABASE_SSL = "verify"; $env:DATABASE_SSL_ROOT_CERT = "certs/supabase-ca.crt"
   $env:DATABASE_URL = "postgresql://postgres.PROJECT-REF:<password>@aws-N-REGION.pooler.supabase.com:5432/postgres"
   .\.venv\Scripts\python.exe -m alembic current          # must print 0008
   .\.venv\Scripts\python.exe -m alembic upgrade 0009     # one step at a time
   .\.venv\Scripts\python.exe -m alembic upgrade 0010
   .\.venv\Scripts\python.exe -m alembic current          # must print 0010 (head)
   Remove-Item Env:\DATABASE_URL
   ```
7. **Recount** the rows (section 4, step 3): every number must be unchanged, and `alembic_version` = `0010`.
8. **Merge** the PR → the existing Vercel project builds and deploys to the existing domain. Region becomes
   **Mumbai (`bom1`)**.
9. **Verify** (section 7).
10. **Later, as a separate approved step:**
    - Add `TAFE_USER` / `TAFE_PASS` and run one small "Sync now" (a few days).
    - Then add `CRON_SECRET` to turn on the daily schedule.

---

## 7. Post-deployment checklist

- [ ] `https://<site>/api/health` → `{"status":"ok"}`. A 503 names the problem.
- [ ] The **existing domain** serves the new version (Sync page and Settings page are present); the old address
      still works for the TV and the dashboard.
- [ ] Vercel → Settings → Functions → region = Mumbai (`bom1`).
- [ ] Sign in as admin; the Dashboard lists the **same number** of complaints as before.
- [ ] Open an old complaint: parts, photos / videos (signed links load), Hindi and Tamil are all as before.
- [ ] Worker TV (`/display`) and user dashboard (`/user`) show the same published complaints as before; no draft appears.
- [ ] Settings → translation mode shows "Automatic generation and automatic approval" (the default).
- [ ] Create a test complaint: Hindi and Tamil are generated and approved. Publish → on the TV. Unpublish → gone. Archive it.
- [ ] TAFE sync page opens and says "TAFE Channel is not set up yet" (expected until credentials are added). "Started by" shows CRON_SECRET missing (expected).
- [ ] Analytics page opens.
- [ ] Vercel → Logs: no errors at start-up or on these pages.
- [ ] Response time of the admin pages is acceptable (Mumbai function ↔ database region).
- [ ] Later, after approval: the first real "Sync now" for a few days. Check listed / new / existing / duplicates / created and the TAFE log. The complaints made are drafts.

---

## 8. Rollback plan

| Problem | Do this |
|---|---|
| Migration step fails | PostgreSQL rolls that migration back by itself. `alembic current` shows where it stopped (0008 or 0009); the old site keeps working. Stop and investigate; don't retry blindly. |
| New version misbehaves after deploy | **Roll back the code only:** Vercel → Deployments → the previous production deployment → "Promote to Production" (or revert the merge). The 0010 schema is compatible with the old code, so **no database change is needed**. |
| Region change causes slowness | Promote the previous deployment (it uses the old region). Then decide with the owner: accept the latency, or move the Supabase project closer to Mumbai (a separate, approved project). |
| Database damaged (not expected) | Section 4, recovery. Use `alembic downgrade` only on a copy, never on live data that has TAFE rows. |
| A sync makes unwanted drafts | They are drafts only: archive them. Remove `CRON_SECRET` / `TAFE_*` to stop syncs. |

---

## 9. Open decisions, incompatibilities and risks

1. **Resolved: option A** (owner's decision, 16/12/2026). REJECTION-HUB.md section 4 still describes option B and
   should be corrected in a later docs-only change.
2. **Region / latency (most important open item for option A).** `vercel.json` is `bom1` (needed for TAFE).
   DEPLOY-VERCEL.md describes the existing site in Tokyo (`hnd1`) next to a Tokyo Supabase project.
   - Option A keeps that Supabase project, so if it is in Tokyo, every request crosses Mumbai ↔ Tokyo
     (each request opens a new encrypted connection). Check the Supabase project's region (Settings → General).
   - Merging into the production branch **moves the existing site's functions to Mumbai**.
   - Measure it in the Preview (step 3) before the production merge. If it is too slow, the owner decides; moving
     the database is a separate project, not part of this upgrade.
3. **`AUTO_MIGRATE` must be confirmed `false` in Vercel** before any deploy of the new code.
4. **Vercel plan.**
   - The 4 cron triggers and `maxDuration: 300` are allowed on every plan (Vercel lifted the cron limits in 2026;
     Hobby crons run once a day at some minute within the hour).
   - Hobby is for non-commercial use, so check with your manager which plan the company uses.
5. **Documentation (updated 16/12/2026, docs only):**
   - `DEPLOY-VERCEL.md` now says Mumbai (`bom1`) and 300 seconds;
   - `REJECTION-HUB.md` section 4 now describes option A and points here;
   - `.env.example` already documented `CRON_SECRET` and `FUNCTION_MAX_SECONDS` (an earlier note here was wrong);
     `AUTO_MIGRATE` was missing and has been added as a comment.
   - Still open: the migration 0010 comment (Appendix C, waiting for approval).
6. **Real TAFE portal not yet tested from this version.** TAFE's own history limit is unknown. All phase 2–4
   tests used the fake portal.
7. **AI cost and volume.** A long first sync makes 2 AI calls per new notification. Start with a short range.
8. **`root_cause_drafts`** is created by 0009 but unused (retired feature). Harmless; dropping it would need a
   new migration and is not proposed.
9. **CA certificate.** `backend/certs/supabase-ca.crt` must belong to the production project's Supabase
   organisation (the same file works if it is the same organisation).
10. **Uncommitted work.** Phase 2–4 changes are on the PC only (not committed). Production can only get them after
    commit → PR → review → merge.

---

# Appendix A: pre-upgrade verification checklist (read-only checks, done by a person)

Each check only **looks**; none changes anything. Write the answer next to each line.

**Vercel (dashboard of the existing project)**

- [ ] **Production branch:** Project → Settings → Git → "Production Branch" = __________ (the PR goes into this branch).
- [ ] **Plan:** Team (or account) → Settings → Billing shows **Hobby / Pro** = __________.
  - Hobby is for non-commercial use: confirm with the manager that the company's use is allowed on it.
- [ ] **Fluid compute:** Project → Settings → Functions → Fluid Compute = **enabled**. `maxDuration: 300` relies on it on every plan.
- [ ] **Current function region:** Project → Settings → Functions → Function Region = __________ (expected Tokyo before the upgrade, Mumbai after).
- [ ] **`AUTO_MIGRATE`:** Project → Settings → Environment Variables → search `AUTO_MIGRATE`.
  - It must exist for **Production** with value **`false`**. It is not marked Sensitive, so its value can be read.
  - **Missing or `true` = stop**: add or fix it (with approval) before anything else.
  - CLI alternative: `vercel env ls production` lists the variable **names** only.
  - Do **not** run `vercel env pull`: it writes every secret to a file on the PC.
- [ ] **Other existing variables** are present (names only): `DATABASE_URL`, `DATABASE_SSL`, `DATABASE_SSL_ROOT_CERT`, `SECRET_KEY`, `SUPABASE_URL`, `SUPABASE_SECRET_KEY`, `SUPABASE_BUCKET`, `MEDIA_STORAGE`, `ANTHROPIC_API_KEY`.
- [ ] **Not present yet (keep it so until approved):** `TAFE_USER`, `TAFE_PASS`, `CRON_SECRET`.
- [ ] **Rollback target:** Project → Deployments → the current **Production** deployment.
  - Write down its URL / ID: __________. This is what gets promoted back if the upgrade must be undone.

**Supabase (dashboard of the existing project)**

- [ ] **Region:** Project Settings → General → Region = __________.
  - The pooler host in the connection string also shows it: `aws-N-<region>.pooler.supabase.com`.
  - `ap-south-1` = Mumbai (close to the new function region). `ap-northeast-1` = Tokyo (far: measure the Preview first).
- [ ] **Plan and backups:** Project Settings → Billing (plan) and Database → Backups.
  - Is there a recent automatic backup? Is point-in-time recovery available? __________
- [ ] **Schema version:** SQL editor (read-only query) `select version_num from alembic_version;` → must be **`0008`**.
- [ ] **Bucket:** Storage → `defect-media` exists and is **private**.
- [ ] **CA certificate:** Project Settings → Database → SSL Configuration.
  - The downloaded certificate must match `backend/certs/supabase-ca.crt`; compare the file contents.

**PC used for the migration**

- [ ] The project's Python environment exists: `backend\.venv\Scripts\python.exe -m alembic --version` works.
- [ ] The PostgreSQL client tools (`pg_dump`, `pg_restore`) are installed, same major version as the Supabase server or newer.
  - Check the server version in the SQL editor: `show server_version;`.
- [ ] Enough free disk for the dump, and a safe folder for it **outside** the git project (for example `C:\backups`).

---

# Appendix B: commands for later review (NOT executed)

Placeholders: `PROJECT-REF`, `aws-N-REGION` (from the Supabase **Connect** page, **Session pooler**, port **5432**).
**Never** write the password into a command, a file or a chat: every block below asks for it in a hidden prompt.
Run from PowerShell on the PC, in a maintenance window, after Appendix A is complete and approved.

### B0. Review the exact SQL first (no database contact)

The file `PRODUCTION-UPGRADE-0008-to-0010.sql`, next to this plan, was generated offline with
`alembic upgrade 0008:0010 --sql` (a dummy address; nothing was contacted). Read it before approving:

- it only creates tables and indexes and adds columns;
- it contains no `DROP`, `DELETE` or `TRUNCATE` statement ("ON DELETE ..." lines are foreign-key rules);
- the last steps move `alembic_version` 0008 → 0009 → 0010.

It is for review only. The migration itself is run with alembic (B2), not by pasting this file.

### B1. Backup (read-only on production)

```powershell
# 1. connection settings for this window only (no password here)
$env:PGSSLMODE = "verify-full"
$env:PGSSLROOTCERT = "C:\project\Factory-Defect-Display-System-1\backend\certs\supabase-ca.crt"
New-Item -ItemType Directory -Force C:\backups | Out-Null
$stamp = Get-Date -Format "yyyyMMdd-HHmm"

# 2. full dump; pg_dump asks for the password (-W)
pg_dump -W --format=custom --no-owner --no-privileges `
  --host=aws-N-REGION.pooler.supabase.com --port=5432 `
  --username=postgres.PROJECT-REF --dbname=postgres `
  --file="C:\backups\defect-display-prod-before-0009-$stamp.dump"

# 3. check the file can be read (lists its contents, touches no database)
pg_restore --list "C:\backups\defect-display-prod-before-0009-$stamp.dump" | Select-Object -First 30
Get-Item "C:\backups\defect-display-prod-before-0009-$stamp.dump" | Select-Object Name, Length
```

Then, in the Supabase SQL editor (read-only), save the result next to the dump:

```sql
select version_num from alembic_version;                      -- must be 0008
select 'complaints' t, count(*) from complaints
union all select 'defective_parts', count(*) from defective_parts
union all select 'tamil_translations', count(*) from tamil_translations
union all select 'hindi_translations', count(*) from hindi_translations
union all select 'media_attachments', count(*) from media_attachments
union all select 'complaint_photos', count(*) from complaint_photos
union all select 'publication_events', count(*) from publication_events
union all select 'administrators', count(*) from administrators;
```

### B2. Migration (changes production: only after explicit approval)

```powershell
cd C:\project\Factory-Defect-Display-System-1\backend

# password asked in a hidden prompt, URL-encoded, kept only in this PowerShell window
$pw = Read-Host "Supabase database password" -AsSecureString
$plain = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($pw))
$env:DATABASE_URL = "postgresql://postgres.PROJECT-REF:$([uri]::EscapeDataString($plain))@aws-N-REGION.pooler.supabase.com:5432/postgres"
Remove-Variable plain, pw
$env:DATABASE_SSL = "verify"
$env:DATABASE_SSL_ROOT_CERT = "certs/supabase-ca.crt"
$env:AUTO_MIGRATE = "false"

.\.venv\Scripts\python.exe -m alembic current      # STOP unless it prints 0008
.\.venv\Scripts\python.exe -m alembic upgrade 0009 # one step, one transaction
.\.venv\Scripts\python.exe -m alembic current      # must print 0009
.\.venv\Scripts\python.exe -m alembic upgrade 0010
.\.venv\Scripts\python.exe -m alembic current      # must print 0010 (head)

# forget the connection when done
Remove-Item Env:\DATABASE_URL, Env:\DATABASE_SSL, Env:\DATABASE_SSL_ROOT_CERT, Env:\AUTO_MIGRATE
```

Afterwards, re-run the row counts from B1. Every number must be **unchanged**, and the version must be `0010`.
If a step fails, **stop**: PostgreSQL has rolled that step back, and `alembic current` shows where it stopped.

### B3. Deployment (after the migration, only after explicit approval)

```powershell
cd C:\project\Factory-Defect-Display-System-1
git status                                   # review: only the intended files
git add -A                                   # (or the listed files only)
git commit -m "Rejection Hub: no TAFE age limit, reconciled sync figures, end-to-end tests, upgrade plan"
git push origin pranesh
```

Then on GitHub: open a pull request **pranesh → <production branch from Appendix A>**. Review it, wait for the Vercel
Preview check, then **merge**. Vercel deploys the merge to the existing domain by itself. Do **not** use
`vercel --prod` from the PC: the deployment should come from the reviewed branch.

Vercel variable to add before the merge (dashboard → Environment Variables → Production):
`FUNCTION_MAX_SECONDS` = `300`. Confirm `AUTO_MIGRATE` = `false`. Nothing else.

### B4. Rollback (only if needed)

| Situation | Command / action |
|---|---|
| New version misbehaves | Vercel → Deployments → the deployment written down in Appendix A → **⋯ → Promote to Production** (instant; the domain goes back to the old code). CLI alternative: `vercel rollback <deployment-url>`. Check `vercel rollback --help` first. The 0010 schema works with the old code: **no database step**. |
| Undo the code in git as well | `git revert -m 1 <merge-commit>` on the production branch, through a PR (never `git reset` / force-push). |
| Migration failed half-way | Nothing to undo: the failed step rolled back. `alembic current` shows 0008 or 0009; the old site works on both. |
| Database damaged (not expected) | Restore the B1 dump into a **new, empty** database, never over the live one without a fresh dump of it first: `pg_restore -W --no-owner --no-privileges --host=... --port=5432 --username=... --dbname=<empty database> "C:\backups\<file>.dump"`. Then change `DATABASE_URL` in Vercel and promote the old deployment. Needs its own approval. |
| Turn TAFE syncing off again | Remove `CRON_SECRET` (and, if needed, `TAFE_USER` / `TAFE_PASS`) in Vercel, then redeploy. Drafts already made can be archived. |

Do **not** run `alembic downgrade 0008` on production once TAFE data exists: it deletes every TAFE table and field.

---

# Appendix C: migration 0010 comment (reported, not changed)

`backend/migrations/versions/0010_translation_workflow.py`, lines 3–4 of its description, says:

> new table app_settings (key/value; holds 'translation_mode', default when absent: automatic generation with
> manual approval)

The code's real default (`translation_settings.py`, `DEFAULT = AUTO_APPROVE`), and the phase 1 requirement, is
**automatic generation and automatic approval** after validation. The comment is wrong; the SQL is right.

Proposed fix, a comment-only change that does not affect what the migration does:

> default when absent: automatic generation and automatic approval after validation

**Not applied.** The migration file is unchanged until the project owner approves this one-line comment edit.
Production has not run 0010 yet, so the edit would be safe whenever it is approved.
