# Moving the database from MySQL to Supabase PostgreSQL

The application runs on **either** database, chosen only by `DATABASE_URL` in `backend\.env`:

| Where | `DATABASE_URL` |
|---|---|
| This PC (development, and the fallback) | `mysql+pymysql://USER:PASSWORD@localhost:3306/defect_display?charset=utf8mb4` |
| Supabase PostgreSQL | `postgresql://postgres.PROJECT-REF:PASSWORD@aws-0-REGION.pooler.supabase.com:5432/postgres` |

PostgreSQL uses the **pg8000** driver (pure Python, nothing to compile). Photos and videos stay in the
`defect-media` Storage bucket either way: each media row stores the object path and `storage_backend`, which the copy
keeps unchanged, so **nothing is uploaded again**.

## What changed in the code for PostgreSQL

- `app/db.py`: `postgres://` and `postgresql://` addresses use pg8000. Connections to Supabase are encrypted **and**
  the server's certificate is checked against Supabase's CA certificate (`DATABASE_SSL=verify`, see below). Without
  that file the app refuses to connect to Supabase rather than connect unchecked. `localhost` needs no SSL.
- Migration `0006`: its `UPDATE … JOIN` (MySQL only) has a PostgreSQL version (`UPDATE … FROM`). MySQL is unchanged.
- Sign-in ignores upper/lower case on both databases (MySQL did this by itself; PostgreSQL does not).
- Tests reset their database the same way on MySQL and PostgreSQL, and **refuse** to run against a hosted database
  (Supabase, Neon, AWS RDS, Aiven), against a database whose name lacks `test`, or against the app's own database.
- New `scripts\migrate_mysql_to_postgres.py` copies everything, verified (below). Its errors never show passwords,
  addresses, password hashes or row contents (database errors are reduced to an error code and table name).

## Before you start

1. **Back up MySQL** (it is never changed by the copy, but keep a copy anyway):
   ```powershell
   & "C:\Program Files\MySQL\MySQL Server 8.0\bin\mysqldump.exe" -u defect_display_app -p --single-transaction --routines --no-tablespaces defect_display --result-file="C:\Users\YOU\Downloads\defect-display-upgrade\_backup-before-postgres.sql"
   ```
2. In Supabase: **Project Settings → Database**. Note the database password (reset it there if unknown) and copy the
   **Session pooler** connection string. (The direct `db.<ref>.supabase.co` address is IPv6-only on new projects.)
3. **Download Supabase's CA certificate** — only from your own Supabase dashboard, signed in, at
   `https://supabase.com/dashboard`: **Project Settings → Database → SSL Configuration → Download certificate**.
   Do not use a certificate from anywhere else (a forum post, a gist, an e-mail): whoever made that file could then
   impersonate your database. Save it as `backend\certs\supabase-ca.crt`.
   The file is public information (it contains no secret), so it may be committed and deployed with the app.
4. In the same Database settings page, turn on **Enforce SSL on incoming connections**.
5. Add to `backend\.env` yourself (never paste these anywhere else):
   ```
   SOURCE_DATABASE_URL=mysql+pymysql://...your current DATABASE_URL...
   TARGET_DATABASE_URL=postgresql://postgres.PROJECT-REF:PASSWORD@aws-0-REGION.pooler.supabase.com:5432/postgres
   DATABASE_SSL=verify
   DATABASE_SSL_ROOT_CERT=certs/supabase-ca.crt
   ```
   Special characters in the password must be URL-encoded (`@` → `%40`, `#` → `%23`, `/` → `%2F`).
   Relative certificate paths are read from the `backend` folder. MySQL connections ignore both SSL settings, and
   a local PostgreSQL on `localhost` keeps working with `DATABASE_SSL=auto`.

If the copy or the app says **"the database server's certificate could not be verified"**, the CA file is not the
one from your project, or the address is not the Supabase address the certificate was issued for. Do not switch
to `DATABASE_SSL=require` to get past it: that turns the check off.

## The copy

```powershell
cd C:\Users\YOU\Downloads\defect-display-upgrade\defect-display
backend\.venv\Scripts\python.exe scripts\migrate_mysql_to_postgres.py --check-storage          # dry run
backend\.venv\Scripts\python.exe scripts\migrate_mysql_to_postgres.py --apply --create-schema --check-storage
```

**Dry run** (default) reads MySQL in one read-only snapshot, checks the PostgreSQL database is empty and at a
matching schema (or empty), checks every Supabase media object exists (read-only), and writes nothing.

**`--apply --create-schema`**, in ONE PostgreSQL transaction:

1. builds the schema with the application's own migrations (same tables, keys, constraints and indexes);
2. copies every table in foreign-key order with the **original ids** (complaints, parts, translations, media,
   events, administrators with their bcrypt password hashes, the complaint-number counter, statuses);
3. turns MySQL's 0/1 yes-no values into real booleans;
4. moves every id sequence past the highest copied id, so new rows get free ids;
5. compares every table with MySQL — row count **and** a SHA-256 digest of every row — and checks the sequences;
   any difference rolls the whole import back;
6. enables **Row Level Security** on all tables (no policies), so Supabase's public Data API cannot read or change
   them; the app connects as the tables' owner and is not affected;
7. commits, then reads everything again with a fresh connection and checks once more.

It refuses to run if the PostgreSQL database already has application data (it never merges or overwrites).
A JSON report is written to `logs\db-migration-<time>.json`.

## Switch over (and back)

1. Stop the server. In `backend\.env` set `DATABASE_URL` to the PostgreSQL address (keep the MySQL one as a comment).
2. Start the server. Check: sign in with your existing password; the 3 complaints, parts and Hindi/Tamil text;
   the TV shows all photos; create and delete a test complaint.
3. **Roll back** at any time by putting the MySQL `DATABASE_URL` back. (Anything entered while on PostgreSQL is
   not copied back automatically.)
4. Login sessions stay valid if `SECRET_KEY` stays the same (`backend\data\secret_key` locally).

## Starting and stopping on PostgreSQL

`RUN-APPLICATION.bat` / `RUN-APPLICATION.ps1` detect a `postgresql://` `DATABASE_URL` and then:

- skip every MySQL step (service check, root password, database and user creation). `setup_db.py create` also
  refuses to run, so a PostgreSQL `DATABASE_URL` is never rewritten and no MySQL password is reset;
- check the connection read-only (`scripts\setup_db.py check`), using the app's own connection code, so
  `DATABASE_SSL=verify` + `DATABASE_SSL_ROOT_CERT` are honoured. It reports the server version, the schema version and
  whether the certificate was verified;
- stop with a clear reason and fix if the check fails: user name or password rejected (exit 3), database unreachable
  (exit 2), or SSL / certificate problem (exit 5). Several wrong passwords in a row can get this PC blocked by the
  Supabase pooler for a while, so fix `.env` before trying again;
- start the server with **migrations off** (`AUTO_MIGRATE=false` for that process only; `.env` is not changed). If the
  schema is older than the code, the start stops; back up, then use `-Migrate`;
- skip the Anthropic key question while `AI_TRANSLATION_ENABLED=false`.

Read-only helpers: `backend\.venv\Scripts\python.exe scripts\setup_db.py engine` (which database, no connection),
`... check` (connection and schema version), `... info` (row count per table).

Useful options: `-NoInstall` (no `pip install` / frontend rebuild: use it while another copy of the server is running
from the same `backend\.venv`), `-Port`, `-NoPause`, `-NoBrowser`, `-SkipTests`. Stop with `STOP-APPLICATION.bat`
(`-Port N` for another port). It only stops this folder's `backend\.venv` Uvicorn server on that port.

The automated tests never use PostgreSQL from `DATABASE_URL`: they need `TEST_DATABASE_URL` on a local test database,
refuse hosted (Supabase) addresses, and force local media storage.

## Vercel

Set `DATABASE_URL` in the Vercel project to the Supabase pooler address, plus `DATABASE_SSL=verify` and
`DATABASE_SSL_ROOT_CERT=certs/supabase-ca.crt` (the certificate file must be in the deployed code, so commit
`backend/certs/supabase-ca.crt`; it is not secret). Keep `AUTO_MIGRATE=false` on Vercel and run new migrations from
this PC against the **Session pooler** (`5432`): `DATABASE_URL=… alembic upgrade head`.

**Which pooler.** Vercel functions open one new connection per request (no connection pool), which is what Supabase's
**Transaction pooler** (port `6543`) is made for: use it for `DATABASE_URL` on Vercel. The **Session pooler** (port
`5432`) also works at this app's traffic and is what this PC uses.

**pg8000 on the Transaction pooler: verified.** On 2026-12-11 the Vercel entry point (`api/index.py`, `VERCEL=1`, one
connection per request) connected through port `6543` with `DATABASE_SSL=verify`, the Supabase CA certificate and
the same user and password as port `5432`, and ran parameterised queries on 3 separate connections inside read-only
transactions without errors. The only difference in the address is the port:

| Use | Address |
|---|---|
| Vercel (`DATABASE_URL`) | `postgresql://postgres.PROJECT-REF:PASSWORD@aws-N-REGION.pooler.supabase.com:6543/postgres` |
| This PC, migrations, the copy tool | `postgresql://postgres.PROJECT-REF:PASSWORD@aws-N-REGION.pooler.supabase.com:5432/postgres` |

Transaction mode hands each transaction to any free server connection, so session-level features (`SET`, `LISTEN`,
advisory locks held across transactions, server-side cursors) must not be relied on over `6543`. This app uses none
of them in requests. Alembic migrations and the copy tool run long transactions and should keep using `5432`. If a
request ever fails on `6543` with an error about prepared statements, switch `DATABASE_URL` on Vercel to `5432`.

Check `/api/health` and sign-in after the first deploy.

## Running the tests on PostgreSQL

Use a **local, disposable** PostgreSQL database whose name contains `test` (never Supabase):

```powershell
cd backend; $env:TEST_DATABASE_URL = "postgresql://postgres:PASSWORD@localhost:5432/defect_display_test"; .\.venv\Scripts\python.exe -m pytest
```
