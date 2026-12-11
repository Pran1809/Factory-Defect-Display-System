# Deploying Defect Display on Vercel (with Supabase Storage)

On Vercel:

- **The React app** is served as static files (`frontend/dist`).
- **The FastAPI backend** runs as one Python function (`api/index.py`). `vercel.json` sends every `/api/...` request to it.
- **Photos and videos** live in the private Supabase bucket `defect-media`.
- **The database** must be reachable from the internet, so not the MySQL on this PC: **Supabase PostgreSQL** (recommended, same project as the bucket; see `DATABASE-POSTGRES.md`) or a hosted MySQL.

## What is different on Vercel, and why

| Topic | On this PC | On Vercel |
|---|---|---|
| Photo / video files | `backend/uploads` | Supabase bucket (Vercel's disk is temporary) |
| Uploads larger than ~4.5 MB | sent to the server | the browser uploads straight to the bucket with a one-time link from the server; the server then checks the file |
| Viewing files | `/api/media/<id>/file` sends the file | the same address redirects to a signed link that expires (default 1 hour) |
| Live TV updates | WebSocket | not available on Vercel functions; the TV checks for changes every 15 seconds instead |
| Login sessions key | auto-generated in `backend/data` | **must** be set as `SECRET_KEY` |
| Database connections | pooled | one per request (Vercel functions are short-lived) |

## 1. Supabase

1. Keep the bucket `defect-media` **private**. The app only ever hands out signed links.
2. Check the file size limit. The Free plan allows **50 MB per file**. Either set `MAX_VIDEO_MB=50` or raise the limit on a paid plan.
3. Copy the **Project URL** and a **secret key** from **Project Settings → API Keys** (`sb_secret_...`, or the older `service_role` key). Never use the publishable / anon key.

## 2. Hosted database

**Option A — Supabase PostgreSQL (recommended).** Follow `DATABASE-POSTGRES.md`: it copies the MySQL data into the
Supabase project's database with verification, keeps every id and password, and needs no re-upload of photos.

**Option B — hosted MySQL.** Create a MySQL 8 database reachable from the internet (for example Aiven, Railway,
TiDB Cloud or DigitalOcean) and import your data:

```powershell
& "C:\Program Files\MySQL\MySQL Server 8.0\bin\mysql.exe" -h HOST -P PORT -u USER -p DATABASE -e "source C:/path/to/your-dump.sql"
```

## 3. Vercel project

1. **Add New → Project →** import the GitHub repository. Keep the root directory as the repository root; `vercel.json` has the build settings.
2. **Settings → Environment Variables** (Production):

| Variable | Value |
|---|---|
| `DATABASE_URL` | Supabase: `postgresql://postgres.PROJECT-REF:PASSWORD@aws-0-REGION.pooler.supabase.com:6543/postgres` (Transaction pooler) — or MySQL: `mysql+pymysql://USER:PASSWORD@HOST:PORT/DATABASE?charset=utf8mb4` |
| `DATABASE_SSL` | Supabase: `verify` (checks the database server's certificate) |
| `DATABASE_SSL_ROOT_CERT` | Supabase: `certs/supabase-ca.crt` — the CA certificate downloaded from your Supabase dashboard (Project Settings → Database → SSL Configuration), committed as `backend/certs/supabase-ca.crt` (public, not a secret) |
| `SECRET_KEY` | at least 32 random characters (`py -c "import secrets; print(secrets.token_urlsafe(48))"`) |
| `COOKIE_SECURE` | `true` |
| `SUPABASE_URL` | `https://YOUR-PROJECT-REF.supabase.co` |
| `SUPABASE_SECRET_KEY` | the secret key |
| `SUPABASE_BUCKET` | `defect-media` |
| `MEDIA_STORAGE` | `supabase` |
| `ANTHROPIC_API_KEY` | your Anthropic key |
| `AUTO_MIGRATE` | `false` (run migrations from your PC, see below) |
| `MAX_VIDEO_MB` | `50` on the Supabase Free plan |

Never create these as `VITE_...` variables: those are copied into the browser code.

3. Deploy, then open `https://<project>.vercel.app/api/health`. It should show `{"status":"ok"}`.

## 4. Database migrations

With `AUTO_MIGRATE=false`, run migrations from this PC against the hosted database whenever a new version adds one:

```powershell
cd backend; $env:DATABASE_SSL = "verify"; $env:DATABASE_SSL_ROOT_CERT = "certs/supabase-ca.crt"; $env:DATABASE_URL = "postgresql://postgres.PROJECT-REF:PASSWORD@aws-0-REGION.pooler.supabase.com:5432/postgres"; .\.venv\Scripts\python.exe -m alembic upgrade head
```

## 5. Move the existing local files

Run `scripts/migrate_media_to_supabase.py` from the PC that has `backend/uploads`, against the database the deployed app uses: first without `--apply` (dry run), then with `--apply`.

## Notes

- Requests have 60 seconds (`maxDuration` in `vercel.json`). Checking a large video uploaded straight to the bucket happens within that time.
- If someone closes the browser after a direct upload but before it is confirmed, the object stays in the bucket with no record. It does no harm and can be deleted in the Supabase dashboard.
