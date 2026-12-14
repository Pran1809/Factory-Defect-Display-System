# Defect Display → Rejection Hub

> **Branch `rejection-hub`:** rejections are now read from TAFE Channel automatically every day, with field locks,
> history analytics and AI root-cause suggestions. See **[REJECTION-HUB.md](REJECTION-HUB.md)**. Everything below
> still applies.

Manufacturing defect management with a Smart TV display. Supervisors enter customer complaints about one or more defective parts, with photos and videos. If they want, they generate Hindi and Tamil explanations with Claude, then review and approve them. Once a complaint is published, every factory screen on the network shows it automatically.

- **Landing page:** `http://SERVER:8000/`
- **Administrator:** `http://SERVER:8000/admin`
- **TV display (no login):** `http://SERVER:8000/display`
- **Public dashboard (no login, view only):** `http://SERVER:8000/user`. It shows the same live data as the TV display, plus summary figures, search and full details, on desktop, mobile or TV.

Stack: Python (FastAPI) backend, React frontend (already built, in `frontend/dist`), MySQL database.

---

## 1. Set up and start on Windows

You need **Python 3.11–3.14** and **MySQL 8** running. Node.js is optional: a pre-built frontend is included, and the frontend is rebuilt on your PC if Node.js 18+ is installed.

**Double-click `RUN-APPLICATION.bat`.** The first run:

1. checks the project files, Python, Node.js, the MySQL service and port 8000;
2. creates `backend\.venv` and installs the packages;
3. builds the React frontend (if Node.js is installed);
4. asks once for your MySQL **root** password (typed hidden, never saved). It then creates the `defect_display` and `defect_display_test` databases and a `defect_display_app` user. Existing databases are never dropped;
5. writes `backend\.env` (backing up any existing file first) and optionally asks for your Anthropic API key;
6. runs the automated tests against the test database;
7. starts the server in the background, checks every page, and opens Chrome.

Later runs skip finished steps and start in about 10 seconds. To stop the server, double-click `STOP-APPLICATION.bat`. If Windows blocks the `.bat` file, see `RUN-HELP.txt` for the PowerShell alternative. Logs are in the `logs` folder.

**PostgreSQL / Supabase.** `RUN-APPLICATION.bat` reads `DATABASE_URL` in `backend\.env`. When it is a `postgresql://` address, steps 4–5 change: MySQL is not needed, nothing is asked, and the connection is only *checked* (read-only, with the same SSL certificate verification the app uses: keep `DATABASE_SSL=verify` and `DATABASE_SSL_ROOT_CERT`). `DATABASE_URL` is never rewritten. If the check fails the script stops with the reason (wrong user or password, database unreachable, or a certificate problem) and what to fix. See `DATABASE-POSTGRES.md`.

**No schema changes at startup.** The script starts the server with migrations switched off. If the database schema is older than the code, it stops and says so; back up the database, then run it with `-Migrate`. (Only a brand-new, empty MySQL database that the script has just created is set up automatically.)

Options (run from PowerShell in the project folder: `powershell -NoProfile -ExecutionPolicy Bypass -File .\RUN-APPLICATION.ps1 <options>`; the `.bat` passes them through too):

| Option | What it does |
|---|---|
| `-Port 8001` | Use another port (default 8000). Logs go to `logs\server-8001.log`. |
| `-Migrate` | Apply schema migrations at this start. Back up the database first. |
| `-NoInstall` | Do not install Python packages or rebuild the frontend; only check that they work. |
| `-SkipTests` / `-RunTests` | Skip, or re-run, the automated tests (they use the separate MySQL test database). |
| `-NoBrowser` | Do not open Chrome. |
| `-NoPause` | Never wait for Enter (for scheduled or automated starts). |
| `-Reconfigure` | MySQL only: ask for the MySQL root password again and recreate the app user. Ignored for PostgreSQL. |

`STOP-APPLICATION.bat` (or `STOP-APPLICATION.ps1 -Port 8001`) stops only this folder's own server, the `backend\.venv` Python running `uvicorn app.main` on that port. Other Python programs, and other copies of Defect Display, are left running.

Sign in at `http://localhost:8000/admin` with `admin` / `admin123`. You must set a new password straight away.

`database\setup_mysql.sql` is only needed if you prefer to create the database by hand.

## 2. Adding the Anthropic (Claude) key later

1. Create a key at console.anthropic.com (API keys). Make sure the account has credit (Plans & Billing).
2. Put it in `backend\.env`: `ANTHROPIC_API_KEY=sk-ant-...`
3. Double-click `STOP-APPLICATION.bat`, then `RUN-APPLICATION.bat`.

Until the key is added, **Generate** shows a clear message saying the key is missing. You can still type the Hindi or Tamil yourself and approve it.

To switch AI translation off completely (for example while a key is being replaced), set `AI_TRANSLATION_ENABLED=false` in `backend\.env` and restart. No request is then sent to Anthropic, even if a key is present; the Hindi and Tamil panels say that AI translation is off and **Generate** is disabled. Set it back to `true` (with a valid `ANTHROPIC_API_KEY`) and restart to turn it on again.

The model is set with `ANTHROPIC_MODEL` (default `claude-sonnet-5-5`). If Anthropic retires that model, change this one line. The app reports "model not available" instead of failing silently.

## 3. Connecting the factory TVs

1. Find the PC's IP address: run `ipconfig` and look for the *IPv4 Address*, for example `192.168.1.20`.
2. On each Smart TV's browser, open `http://192.168.1.20:8000/display`.
3. Press **F** on a keyboard or remote, or use the *Full screen* button that appears when the mouse moves.
4. The first time, Windows Firewall asks whether to allow Python on the network. Allow it for **Private networks**.

What the display does:

- **One complaint is one slide.** The plant, every defective part, every photo and video, and the English, Hindi and Tamil text are shown together. It is always 16:9.
- **English is the largest text.** Hindi and Tamil are smaller and take at most 2 lines each. A language without approved text is left out.
- **The layout follows the content:** one part gets one large gallery; 2 to 4 parts each have their own gallery; with more parts, one very large gallery names the part it is showing.
- **Nothing is cut off.** Text that does not fit, and more than 6 parts, change pages inside the same slide ("1/2"). Galleries move through their files. What did not get its turn continues the next time the complaint is shown.
- **20 seconds per complaint**, then the next one. **PREVIOUS** and **NEXT** (also the arrow keys or Page Up / Page Down) change the complaint at once and restart the 20 seconds.
- **Using a gallery or video** restarts the 20 seconds and stops the automatic movement on that slide. While a worker plays a video the complaint waits for it, up to `TV_VIDEO_MAX_HOLD_SECONDS` (180 by default). Videos that start by themselves are muted and do not extend the 20 seconds.
- It updates within about a second when you publish, unpublish, edit or archive a complaint (WebSocket). The complaint on screen keeps its remaining time.
- If WebSockets are blocked on the network, it checks for changes every 15 seconds instead.
- If the server goes down, it keeps showing the last content, says "Offline", and reconnects on its own.

## 4. Daily use

1. **New complaint:** choose **Single-Part** or **Multiple-Part**. Enter the **plant** (required) and, if you have them, the material, inspection date, quantity supplied and customer requirements.
2. **Defective parts:** describe the defect of each part in English (required). Part number, defect category and rejected quantity are optional.
3. **Photos and videos (optional):** add them to a part, or to the complaint in general. Mark a photo as **Correct part** or **Defective part** to show a ✓ or ✕ on it. You can change or remove the mark at any time.
4. Click **Create complaint**.
5. **Hindi and Tamil (optional):** for each part, click **Generate**, read the text, correct anything wrong, then approve it.
6. **Publish:** the side panel lists anything still missing.

Rules the server enforces (not only the browser):

- Publishing needs at least one defective part, and a description for every part. Photos, videos and translations are optional.
- Hindi and Tamil appear on the display only after they are **approved**.
- Editing a part's description, number, category or rejected quantity **withdraws** the approval of that part's explanations. Editing the material, quantity supplied or customer requirements withdraws it for every part. The complaint stays on the display in English until you approve the text again.
- Changing the plant, inspection date, photos or videos does not affect approvals.
- A new draft on a published complaint does not change the display. It keeps the last approved text until you approve the new one.

The **rejection rate** on the public dashboard counts only published complaints that have a quantity supplied.

---

## 5. How it is built

```
backend/
  app/main.py            FastAPI app, serves the API, WebSocket and frontend/dist
  app/models.py          tables (SQLAlchemy)
  app/routers/           auth.py, complaints.py, parts.py, media.py (admin), public.py (display, files, WebSocket)
  app/services/
    lifecycle.py         complaint IDs, publish rules, translation approval validity
    translator.py        Anthropic Messages API call, prompt, error handling, output checks
    storage.py           photo and video validation and storage
    realtime.py          WebSocket broadcast hub
  migrations/            Alembic migrations (applied automatically at start-up)
  tests/                 pytest suite (runs against a real MySQL database)
frontend/
  src/pages/             landing, login, password setup, dashboard, complaint editor
  src/components/        part cards, media manager, explanation panels, preview, dialogs
  src/display/           TV display: one-slide layouts, text fitting, galleries, rotation, live feed
database/setup_mysql.sql
```

### Database (MySQL locally, or PostgreSQL / Supabase)

The same code runs on MySQL (utf8mb4) or PostgreSQL; `DATABASE_URL` decides. Moving to Supabase PostgreSQL: see `DATABASE-POSTGRES.md`.

| Table | Purpose |
|---|---|
| `administrators` | username, bcrypt hash, must-change-password flag, token version (for logout) |
| `publication_statuses` | lookup: draft, published, unpublished, archived |
| `complaints` | type, plant and other common details; FK to status; published/unpublished/archived timestamps |
| `defective_parts` | one row per defective part: number, category, description, rejected quantity, order |
| `media_attachments` | photos and videos of a part or of the whole complaint: file path and details, SHA-256, optional `correct`/`defective` mark, order |
| `complaint_sequences` | per-year counter for `CMP-YYYY-NNNN`, allocated under a row lock |
| `complaint_photos` | historical: photos from before parts existed, kept as a record |
| `tamil_translations`, `hindi_translations` | every version of each part's explanation: source (ai/manual/ai_edited), model, approval, hash of the English it was written for |
| `publication_events` | complaint history (who did what, when) |

Migrations are versioned and additive. Starting the app runs `alembic upgrade head`, which never drops data.

### Complaint lifecycle

`draft` → `published` ⇄ `unpublished` → `archived` → (restore) `unpublished`. **Pending** on the dashboard means draft + unpublished. Delete is permanent and asks for confirmation.

### Photos and videos

Original files are stored unchanged in `backend/uploads/complaint_<id>/`. The ✓ and ✕ marks are drawn by the interface on top of each image, never burned into the file. The server checks every file's real content (not just its name) and rejects photos with very large pixel counts.

| | Formats | Largest file | Per part |
|---|---|---|---|
| Photos | JPEG, PNG, WEBP | 10 MB | 20 |
| Videos | MP4, WEBM | 150 MB | 5 |

General media of a complaint has the same limits. Change them in `backend/.env` (see `.env.example`). Files of unpublished complaints are only visible to a signed-in administrator.

### Hindi and Tamil explanations

For each part, the backend sends the defect description, customer requirements and identifiers to Claude (Anthropic Messages API) with instructions to:

- keep part names, part numbers, drawing numbers, batch numbers, codes and every measurement and unit in English;
- give the complete meaning in 1 to 2 short, natural sentences (about 160 characters), so it fits 2 lines on the TV;
- invent nothing: no numbers, causes, fixes or facts that are not in the original.

The reply is rejected if it is empty, "N/A", cut off or not in the right script. The admin sees a warning if it is too long for 2 lines, or if an identifier that appears in the complaint (such as a part number) is missing from it.

Errors that are handled with clear messages:

- missing or invalid key
- quota or rate limit
- model unavailable
- timeout
- network failure

Each version stores a hash of the English it was based on, so changing the English automatically makes the old approval invalid.

### Security

- bcrypt passwords; the first sign-in forces a password change, and so does a password reset.
- The key that signs login sessions is created on each PC (`backend/data/secret_key`, or `SECRET_KEY` in `backend/.env`). Never copy or share `backend/data` or `backend/.env`: anyone with that key can sign in as administrator.
- Session tokens are stored in an HttpOnly, SameSite=Strict cookie. Logout invalidates the token on the server.
- Every admin route checks the session on the server. Changes also require a custom header, which protects against requests forged from other sites.
- Failed sign-ins are limited to 8 per 15 minutes per IP address.
- The Anthropic key and the database password exist only in `backend/.env`. They are never sent to the browser and never logged.
- The API returns validation errors per field. Unexpected errors are logged and returned without internal details.

---

## 6. Developer notes

Run the tests (they need a local MySQL or PostgreSQL test database whose tables they may drop; they refuse hosted databases such as Supabase):

```
cd backend
pip install -r requirements-dev.txt
set TEST_DATABASE_URL=mysql+pymysql://defect:PASS@localhost:3306/defect_test?charset=utf8mb4
python -m pytest
```

The tests send real HTTP requests through the official Anthropic SDK to a small stand-in server inside `tests/conftest.py`. This checks the prompt the app sends and every error path without spending API credit. The app itself contains no simulated translation.

Changing the frontend needs Node.js 18 or newer:

```
cd frontend
npm install
npm run dev      # http://localhost:5173, proxies the API to :8000
npm run build    # writes frontend/dist, which the backend serves
```

Run a single server process (one uvicorn worker). The live-update hub lives in memory, so several workers would not share updates. One process is plenty for a factory.

Display options: `/display?speed=1.5` makes each complaint stay 1.5× longer (values from 0.25 to 4).

## 7. Troubleshooting

| Problem | Fix |
|---|---|
| `Can't connect to MySQL server` | Start the MySQL service (Windows *Services* → MySQL80) and check `DATABASE_URL`. |
| `Access denied for user 'defect'` | The password in `.env` must match `setup_mysql.sql`. |
| TV cannot open the page | Use the PC's IP, not `localhost`. Allow Python through Windows Firewall. Keep the TV and PC on the same network. |
| "Anthropic rejected the API key" | Copy the key again, without spaces, into `.env`, then restart. |
| "no API credit left" | Add credit in Plans & Billing at console.anthropic.com. |
| "model not available" | Set `ANTHROPIC_MODEL` to a model your Anthropic account can use. |
| Forgot admin password | Double-click `RESET-ADMIN-PASSWORD.bat`, then sign in with `admin` / `admin123`. You must choose a new password straight away. No data is lost. |
