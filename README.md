# Defect Display

Manufacturing defect management with a Smart TV display. Supervisors enter customer complaints and upload **correct** and **defective** part photographs separately. They generate a Tamil explanation with GPT, review and approve it, then publish. Every factory screen on the network then shows the complaint automatically.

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

Sign in at `http://localhost:8000/admin` with `admin` / `admin123`. You must set a new password straight away.

`database\setup_mysql.sql` is only needed if you prefer to create the database by hand.

## 2. Adding the Anthropic (Claude) key later

1. Create a key at console.anthropic.com (API keys). Make sure the account has credit (Plans & Billing).
2. Put it in `backend\.env`: `ANTHROPIC_API_KEY=sk-ant-...`
3. Double-click `STOP-APPLICATION.bat`, then `RUN-APPLICATION.bat`.

Until the key is added, **Generate Tamil explanation** shows a clear message saying the key is missing. You can still type the Tamil manually and approve it.

The model is set with `ANTHROPIC_MODEL` (default `claude-sonnet-5-5`). If Anthropic retires that model, change this one line. The app reports "model not available" instead of failing silently.

## 3. Connecting the factory TVs

1. Find the PC's IP address: run `ipconfig` and look for the *IPv4 Address*, for example `192.168.1.20`.
2. On each Smart TV's browser, open `http://192.168.1.20:8000/display`.
3. Press **F** on a keyboard or remote, or use the *Full screen* button that appears when the mouse moves.
4. The first time, Windows Firewall asks whether to allow Python on the network. Allow it for **Private networks**.

What the display does:

- It is always 16:9. Text is never cut off: long complaints are split into "Page 1 of 3" slides.
- It updates within about a second when you publish, unpublish, edit or archive a complaint (WebSocket).
- If WebSockets are blocked on the network, it checks for changes every 15 seconds instead.
- If the server goes down, it keeps showing the last content, says "Offline", and reconnects on its own.

## 4. Daily use

1. **New complaint:** fill in the part details and paste the customer's English complaint. Click **Create complaint**.
2. **Photographs:** drop images into **CORRECT PART** and **DEFECTIVE PART**. The two areas are separate and never mix. You can replace or remove any photo.
3. **Generate Tamil explanation:** read it, correct anything wrong in the text box, then click **Approve Tamil**.
4. **Publish:** the side panel lists anything still missing, such as photos or approval.

Rules the server enforces (not only the browser):

- Publishing needs at least one correct photo, one defective photo and an **approved** Tamil explanation.
- Editing the English text or part details **withdraws** the Tamil approval. If the complaint was on the display, it is taken off automatically until you approve the Tamil again.
- Removing the last correct or defective photo of a published complaint also takes it off the display.
- A new Tamil draft on a published complaint does **not** remove it. The display keeps the last approved text until you approve the new one.

---

## 5. How it is built

```
backend/
  app/main.py            FastAPI app, serves the API, WebSocket and frontend/dist
  app/models.py          tables (SQLAlchemy)
  app/routers/           auth.py, complaints.py (admin), public.py (display, photos, WebSocket)
  app/services/
    lifecycle.py         complaint IDs, publish rules, Tamil approval validity
    translator.py        Anthropic Messages API call, prompt, error handling, output checks
    storage.py           image validation and storage
    realtime.py          WebSocket broadcast hub
  migrations/            Alembic migrations (applied automatically at start-up)
  tests/                 pytest suite (runs against a real MySQL database)
frontend/
  src/pages/             landing, login, password setup, dashboard, complaint editor
  src/components/        photo zones, overlays, preview modal, dialogs
  src/display/           TV display, text fitting/pagination, live feed
database/setup_mysql.sql
```

### Database (MySQL, utf8mb4)

| Table | Purpose |
|---|---|
| `administrators` | username, bcrypt hash, must-change-password flag, token version (for logout) |
| `publication_statuses` | lookup: draft, published, unpublished, archived |
| `complaints` | all complaint fields; FK to status; published/unpublished/archived timestamps |
| `complaint_sequences` | per-year counter for `CMP-YYYY-NNNN`, allocated under a row lock |
| `complaint_photos` | classification (`correct`/`defective`, CHECK constraint), file metadata, SHA-256, order |
| `tamil_translations` | every Tamil version: source (ai/manual/ai_edited), model, approval, hash of the English it was written for |
| `publication_events` | complaint history (who did what, when) |

Migrations are versioned and additive. Starting the app runs `alembic upgrade head`, which never drops data.

### Complaint lifecycle

`draft` → `published` ⇄ `unpublished` → `archived` → (restore) `unpublished`. **Pending** on the dashboard means draft + unpublished. Delete is permanent and asks for confirmation.

### Photos

Original files are stored unchanged in `backend/uploads/complaint_<id>/`. The ✓ and ✕ marks are drawn by the interface on top of each image, never burned into the file. The server checks every file's real content (not just its name). It accepts JPEG, PNG and WEBP up to 10 MB each and rejects very large pixel counts. Photos of unpublished complaints are only visible to a signed-in administrator.

### Tamil translation

The backend sends the complaint, requirements and identifiers to Claude (Anthropic Messages API) with instructions to:

- keep part names, part numbers, drawing numbers, batch numbers, codes and every measurement and unit in English;
- understand the whole complaint, then explain it in simple, natural Tamil (not word for word): what went wrong, what the defect means, the possible impact and what workers should check;
- leave nothing out and invent nothing: no numbers, names or facts that are not in the original.

The reply is rejected if it is empty, "N/A" or not actually Tamil. The admin sees a warning if a part number or batch number that appears in the complaint is missing from the Tamil.

Errors that are handled with clear messages:

- missing or invalid key
- quota or rate limit
- model unavailable
- timeout
- network failure

Each Tamil version stores a hash of the English it was based on, so changing the English automatically makes the old approval invalid.

### Security

- bcrypt passwords; the first sign-in forces a password change.
- Session tokens are stored in an HttpOnly, SameSite=Strict cookie. Logout invalidates the token on the server.
- Every admin route checks the session on the server. Changes also require a custom header, which protects against requests forged from other sites.
- Failed sign-ins are limited to 8 per 15 minutes per IP address.
- The Anthropic key and the database password exist only in `backend/.env`. They are never sent to the browser and never logged.
- The API returns validation errors per field. Unexpected errors are logged and returned without internal details.

---

## 6. Developer notes

Run the tests (they need a MySQL database the test user may drop and recreate tables in):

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

Display options: `/display?speed=1.5` makes each slide stay 1.5× longer (values from 0.25 to 4).

## 7. Troubleshooting

| Problem | Fix |
|---|---|
| `Can't connect to MySQL server` | Start the MySQL service (Windows *Services* → MySQL80) and check `DATABASE_URL`. |
| `Access denied for user 'defect'` | The password in `.env` must match `setup_mysql.sql`. |
| TV cannot open the page | Use the PC's IP, not `localhost`. Allow Python through Windows Firewall. Keep the TV and PC on the same network. |
| "Anthropic rejected the API key" | Copy the key again, without spaces, into `.env`, then restart. |
| "no API credit left" | Add credit in Plans & Billing at console.anthropic.com. |
| "model not available" | Set `ANTHROPIC_MODEL` to a model your Anthropic account can use. |
| Forgot admin password | Delete the row in `administrators`: `DELETE FROM administrators;`. Restart the app; it creates `admin` / `admin123` again with a forced password change. |
