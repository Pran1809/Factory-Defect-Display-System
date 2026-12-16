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
| Login sessions key | auto-generated in `backend/data` | **must** be set as `SECRET_KEY` (32+ characters); without it sign-in answers *503 server_misconfigured* with the reason |
| Sign-in cookie | HTTPS-only if `COOKIE_SECURE=true` | always HTTPS-only (set automatically) |
| Database connections | pooled | one per request (Vercel functions are short-lived): use the Transaction pooler, port `6543` |
| Where the backend runs | this PC | Mumbai (`bom1`, set in `vercel.json`): TAFE Channel only answers servers in India. The database stays in its own Supabase region (check it: see `PRODUCTION-UPGRADE-PLAN.md`, Appendix A) |
| Hindi / Tamil generation | Anthropic timeout and retries as set | at most 1 retry, and the whole call kept inside the 300-second limit (with the defaults: up to 60 s per attempt) |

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
2. **Region.** `vercel.json` sets `"regions": ["bom1"]` (Mumbai), because TAFE Channel only answers servers in
   India. (Earlier versions used Tokyo, `hnd1`, next to a Supabase project in `ap-northeast-1`.) If the Supabase project
   is in another region, every request crosses between the two regions: each request opens a new encrypted database
   connection, so a far-away database adds time to every request and slows down the check of large uploads. Keep
   `bom1` while the site reads TAFE. After the deploy, check **Project → Settings → Functions → Function Region**
   shows Mumbai.
3. **Settings → Environment Variables**: add the variables below. Tick **Production** (and **Preview** if you test on
   preview deployments, ideally with a separate test database and bucket).

### Required

| Variable | Value | Sensitive |
|---|---|---|
| `DATABASE_URL` | Supabase **Transaction pooler**: `postgresql://postgres.PROJECT-REF:PASSWORD@aws-N-REGION.pooler.supabase.com:6543/postgres` (copy it from Supabase → **Connect**; the same address as this PC's with port `6543`). Hosted MySQL instead: `mysql+pymysql://USER:PASSWORD@HOST:PORT/DATABASE?charset=utf8mb4` | yes |
| `DATABASE_SSL` | `verify` (checks the database server's certificate and name) | no |
| `DATABASE_SSL_ROOT_CERT` | `certs/supabase-ca.crt`: the CA certificate from Supabase (Project Settings → Database → SSL Configuration), committed as `backend/certs/supabase-ca.crt` (public, not a secret) | no |
| `SECRET_KEY` | 32+ random characters, made once: `py -c "import secrets; print(secrets.token_urlsafe(48))"`. Changing it signs everyone out | yes |
| `SUPABASE_URL` | `https://PROJECT-REF.supabase.co` | no |
| `SUPABASE_SECRET_KEY` | the **secret** key (`sb_secret_...` or the older `service_role`), never the publishable / anon key | yes |
| `SUPABASE_BUCKET` | `defect-media` | no |
| `MEDIA_STORAGE` | `supabase` | no |
| `AUTO_MIGRATE` | `false` (run migrations from this PC, see section 4) | no |
| `MAX_VIDEO_MB` | `50` on the Supabase Free plan (the code default is 150) | no |

### Hindi and Tamil translation (Anthropic)

| Variable | Value | Sensitive |
|---|---|---|
| `AI_TRANSLATION_ENABLED` | `true` (or `false` to switch AI off; manual Hindi / Tamil keeps working) | no |
| `ANTHROPIC_API_KEY` | your Anthropic key. Only the server uses it; it never reaches the browser | yes |
| `ANTHROPIC_MODEL` | optional, default `claude-sonnet-5-5` | no |
| `ANTHROPIC_TIMEOUT_SECONDS`, `ANTHROPIC_MAX_RETRIES` | optional. On Vercel they are capped automatically: at most 1 retry, and every attempt plus the pause before the retry fits inside `FUNCTION_MAX_SECONDS` minus 10 s (with the defaults: 2 attempts of up to 60 s each). If Anthropic is slower than that, the editor shows "Anthropic took too long to respond. Please retry." | no |
| `FUNCTION_MAX_SECONDS` | `300` (also the code default). It must match `maxDuration` in `vercel.json` (300). Only change the two together | no |

### Optional

| Variable | Value |
|---|---|
| `SESSION_HOURS` | sign-in lasts this long (default 12) |
| `SUPABASE_SIGNED_URL_SECONDS` | life of a photo / video link (default 3600) |
| `MAX_UPLOAD_MB`, `MAX_IMAGES_PER_PART`, `MAX_VIDEOS_PER_PART` | upload limits |
| `LOG_LEVEL` | `INFO` |

Not needed on Vercel: `COOKIE_SECURE` (always on there), `TARGET_DATABASE_URL` / `SOURCE_DATABASE_URL` (copy tool
only), `TEST_DATABASE_URL`, `INITIAL_ADMIN_PASSWORD` (the administrator already exists in the copied database),
`ANTHROPIC_BASE_URL`, `OPENAI_API_KEY`.

### Keeping the secrets safe

- Enter values only in the Vercel dashboard (or `vercel env add`). Never put them in `vercel.json`, the code,
  GitHub, a chat or a screenshot; `backend/.env` stays on this PC (`.gitignore` and `.vercelignore` exclude it).
- Mark `DATABASE_URL`, `SECRET_KEY`, `SUPABASE_SECRET_KEY` and `ANTHROPIC_API_KEY` as **Sensitive**: Vercel then
  never shows them again, not even to you.
- **Never** name any of them `VITE_...` or `NEXT_PUBLIC_...`: those are copied into the browser code.
- Use a new `SECRET_KEY` for Vercel rather than copying `backend/data/secret_key` from this PC.
- After changing a variable, **redeploy**: running functions keep the old values.
- If a value is ever exposed: rotate it at its source (Supabase database password, Supabase secret key, Anthropic
  console), update it in Vercel, redeploy.

4. Deploy, then open `https://<project>.vercel.app/api/health`. It should show `{"status":"ok"}`. Then sign in
   (a `503 server_misconfigured` answer names the missing setting), open a complaint, upload one photo and one
   20–50 MB video, and generate one Hindi and one Tamil explanation.

## 4. Database migrations

With `AUTO_MIGRATE=false`, run migrations from this PC against the hosted database whenever a new version adds one.
Use the **Session pooler** (port `5432`) for this, not `6543`:

```powershell
cd backend; $env:DATABASE_SSL = "verify"; $env:DATABASE_SSL_ROOT_CERT = "certs/supabase-ca.crt"; $env:DATABASE_URL = "postgresql://postgres.PROJECT-REF:PASSWORD@aws-N-REGION.pooler.supabase.com:5432/postgres"; .\.venv\Scripts\python.exe -m alembic upgrade head
```

## 5. Move the existing local files

Run `scripts/migrate_media_to_supabase.py` from the PC that has `backend/uploads`, against the database the deployed app uses: first without `--apply` (dry run), then with `--apply`.

## Notes

- Requests have up to 300 seconds (`maxDuration` in `vercel.json`, matched by `FUNCTION_MAX_SECONDS`; Vercel allows 300 s on every plan with Fluid compute). Checking a large video uploaded straight to the bucket and generating a Hindi or Tamil explanation happen within that time; one TAFE sync call works about 4 minutes, and the Sync page continues it until it is finished.
- The first request after a quiet period starts a new function ("cold start") and takes several seconds longer.
- The failed sign-in limit (8 tries per 15 minutes) is counted per running function instance, so it is weaker on Vercel than on this PC.
- If someone closes the browser after a direct upload but before it is confirmed, the object stays in the bucket with no record. It does no harm and can be deleted in the Supabase dashboard.
