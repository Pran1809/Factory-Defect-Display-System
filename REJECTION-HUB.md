# Rejection Hub (branch `rejection-hub`)

The upgrade of PPP (Factory Defect Display System). Rejections are **read from TAFE Channel automatically** every day.
The only manual work is **adding photos and videos** and checking the text before publishing. Everything from PPP
still works: the TV display, the public dashboard, Hindi and Tamil, and photos marked ✓ / ✕.

| Page | What it is for |
|---|---|
| `/admin` → **Complaints** | Every complaint. New ones from TAFE arrive as **drafts**, marked *Waiting for photos*. Filters: *From TAFE Channel*, *Waiting for photos*, *TAFE changed an edited field* |
| `/admin` → **TAFE sync** | The schedule, **Sync now**, re-sync of any date range, and the log of every sync |
| `/admin` → **Analytics** | Import the Customer Complaint Register (Excel). Complaints per month, Pareto by defect category, repeat alerts, top parts, by plant |
| `/admin` → **Process documents** | Upload PFDs and Control Plans (Excel). The AI description estimate reads them |
| `/display`, `/user` | The TV display and the public dashboard, as in PPP (they now also show the TAFE notification number and type) |

---

## 1. How the weekly sync works (since 18/12/2026)

1. Every **Sunday at 17:00 India time** (`TAFE_SYNC_WEEKDAY=sun`, `TAFE_SYNC_TIMES=17:00`) the server signs in to
   TAFE Channel with the saved TAFE login (section 4a). On Vercel the crons in `vercel.json` call it on Sundays at 17:00,
   18:00, 19:00 and 20:00; the later calls continue or retry the same run (on the Hobby plan a call can come at any
   minute of its hour).
2. It reads the **last 8 days** (`TAFE_WEEKLY_DAYS`), Sunday to Sunday, for each plant (`TAFE_PLANTS`):
   - **TIPS methodologies – CAPA → TIPS I (Closed+Open, View only)**: the list, then *View Details* of each new or
     changed notification (defect description, qty, root cause, CAPA);
   - **TIPS II (View only)**: the list and its read-only 8D report (defect, 5-why, action plan);
   - **Rejection Notfn Resp time analysis**: TIPS I / II and the *No of days* columns.
   Last week's Sunday is read again so nothing posted after last week's run is missed. A notification read twice is
   recognised and **never counted twice**.
3. Notifications become complaints **grouped by part number**:
   - one **multi-defect** complaint per part number (never single-part);
   - reports of the **same issue** are cumulated into one defect: how many times it was reported, the **total rejected
     quantity**, every notification number and plant. AI decides what is the same issue (`TAFE_GROUP_WITH_AI`,
     needs `TAFE_AUTO_AI` and an AI key); without AI, similar wording decides (different codes such as M5 / M6 are
     different issues);
   - at most **3 defects** per complaint (`TAFE_ISSUES_PER_COMPLAINT`); a 4th issue starts a second complaint;
   - the next week's reports join the part's complaint while it is active. A **repeat** only raises the count and
     quantity: a published complaint stays on the TV (its 3 weeks start again). A **new issue** takes a published
     complaint off the TV until a person checks the new defect and publishes it again;
   - everything is a **draft** until a person publishes it.
4. If `TAFE_AUTO_AI=true` and AI is available, the AI tidies TAFE's text, picks a defect category and drafts Hindi and
   Tamil for each defect. TAFE's original text is always kept; a reply that changes a number is refused.
5. **Expiry:** a published TAFE complaint leaves the TV **21 days** after publishing (`TAFE_EXPIRY_DAYS`). It is
   hidden from the TV at once and archived by the next sync; it can be restored from the archive. Complaints typed
   in by hand never expire.
6. Complaints made one per notification before 18/12/2026 keep working as before and are never regrouped.
7. The daily mode is still available: `TAFE_SYNC_WEEKDAY=` (empty) and `TAFE_SYNC_TIMES=07:00,13:00` read yesterday
   only, twice a day (then change the crons in `vercel.json` too).

**Read-only on TAFE, enforced in code.** The reader presses only the two *View only* buttons, and only after checking
that their label says "View only". The **(Open)** buttons, which lead to the editable RCA/CAPA screens, are never
pressed. The only things sent to TAFE are the page's own search, paging and *View Details* requests. A test proves
this against a stand-in TAFE server.

**Problems it handles:**
- **Session expired:** it signs in again and repeats the step.
- **TAFE slow or down:** each request has a 75 s limit and 2 tries.
- **One search fails:** the other searches go on, and the log names the failed one.
- **A whole scheduled sync fails:** it is retried, up to 3 tries, 10 minutes apart.
- **More rows than one page:** it pages through them.
- **Long ranges:** they are split into 31-day searches.

**Start over / catch up:** use *TAFE sync → Sync now* with more days or a date range. For years of history, run it on
the factory PC, which has no time limit:

```
backend\.venv\Scripts\python.exe scripts\tafe_sync.py --from 01/01/2023
```

Every notification read becomes a **draft** complaint, whatever its date (there is no age limit any more;
`TAFE_COMPLAINT_DAYS` was removed on 16/12/2026). A big backfill therefore makes one draft per notification, plus
the automatic Hindi / Tamil for each: nothing is published until an admin publishes it.

## 2. Editing and field locks

Any field can be edited as before. On a complaint from TAFE, **an edited field is locked**: later syncs keep your
value. If TAFE later changes a locked field, the complaint shows *TAFE changed a field you had edited*. You then choose
**Use TAFE value** (the field follows TAFE again) or **Keep mine**. The *From TAFE Channel* panel in the editor shows,
for every field, what TAFE says and whether it is locked.

## 2b. Hindi and Tamil are automatic

Whenever a defect description is saved (typed by a person, or read from TAFE), the Hindi and Tamil explanations
are written straight away, in the same save. If they pass every check they are **approved automatically**. The
checks are: real Hindi / Tamil, every number of the English still there, part numbers kept. The complaint can then
be published at once.

- A translation that fails a check is saved as a **draft** and waits for a person. The save shows why, e.g.
  "the number 112.5 is missing".
- The text can always be edited. **Save** stores your version as approved.
- Changing the English writes both translations again.
- Complaints list filter **Hindi/Tamil approved automatically**: glance through these once a day.
- Settings: `AUTO_TRANSLATE=false` turns this off (Generate buttons as before). `AUTO_APPROVE_TRANSLATIONS=false`
  keeps writing automatically but leaves the approving to a person.

## 2c. Phase 2: smarter complaints from history

- **TIPS II details** are read the way the live portal opens them, so TIPS II complaints get TAFE's real defect
  text. (Checked on the live portal on 14/12/2026: TAFE had a description for 13 out of 13 notifications.) The
  portal's View Details is a normal POST with `__fc=<row>:hiddenCommand` and `keyid=TAFETR...`, then a 303 to
  `/DICAReportDetailsPortlet`.
- **Repeat warning:** each complaint shows how many earlier complaints its part had in 6 and 12 months, counted
  over the register plus TAFE. The editor shows it as a red pill, and the TV shows "Repeat: N earlier in 6 months".

## 3. Hindi and Tamil (automatic)

Every new complaint, typed in the editor or imported by the TAFE sync, gets Hindi and Tamil from Claude straight
away. Each translation is checked (every number, part number, notification number, code, unit and tolerance of the
English must still be there) and approved automatically when it passes; otherwise it waits as **Needs Review**.
A failed AI call never stops the complaint or the sync: the part shows **Failed** with **Retry**, and
**Settings → Retry failed translations** retries all of them. Administrators can edit either language at any time;
an edited translation is never replaced automatically. The mode is chosen under **Settings** (default: automatic
generation and automatic approval after validation). The AI root-cause suggestion was removed.

## 4. Settings (backend\.env on the PC, Environment Variables on Vercel)

Everything from PPP stays the same. New:

| Variable | Default | Meaning |
|---|---|---|
| `TAFE_CRED_KEY` | – | **Required on Vercel** to save the TAFE login in the app: 32+ random characters, **Sensitive**. Encrypts the login (section 4a) |
| `TAFE_USER`, `TAFE_PASS` | – | Old way to set the TAFE login, used only until one is saved in the app. Then delete both. Secret: never in GitHub, chat or screenshots |
| `TAFE_PLANTS` | `1000,1030` | Plant codes to read |
| `TAFE_SYNC_DAYS` | `3` | Days each scheduled sync looks back |
| `TAFE_SYNC_TIMES` | `07:00,13:00` | India time, used by the PC scheduler |
| `TAFE_SCHEDULER` | `false` | PC only: run the sync at those times while the server runs. Off unless set to `true` (opt-in) |
| `TAFE_DEBUG_DIR` | *(empty: off)* | PC only: folder where unexpected TAFE pages are kept as layout only (no text, values or tokens) |
| `TAFE_AUTO_AI` | `true` | AI tidy + category + Hindi/Tamil drafts after each sync |
| `CRON_SECRET` | – | **Needed on Vercel for the daily schedule.** Long random value; Vercel Cron sends it, other callers are refused. While it is not set, every scheduled call is refused (so nothing syncs by itself) |
| `TAFE_URL`, `TAFE_COMPANY`, `TAFE_VENDOR` | TAFE defaults | Only if TAFE changes them |
| `FUNCTION_MAX_SECONDS` | `300` | Must match `maxDuration` in `vercel.json` |

## 4a. Changing the TAFE login (can be changed, never read)

An administrator changes it under **TAFE sync → Change TAFE login**, with their own admin password. TAFE is asked once
whether the new login works; only then is it saved. No page, address or log ever shows the user name or password.

- **Where it is:** encrypted in the database (`app_settings`, row `tafe_login`). The key, `TAFE_CRED_KEY`, is only in
  Vercel. Whoever has **both** the Vercel project and the database can decrypt it, so keep those accounts few, with 2FA.
- **Key lost or changed:** nothing else breaks. Set a new key, redeploy and enter the TAFE login again.
- **TAFE refuses the login during a sync:** Auto Sync pauses (the page says so) until the login is changed or a manual
  sync works, so a wrong password is not repeated until TAFE locks the account. After 3 refused new logins the page
  waits 30 minutes.
- **First time:** add `TAFE_CRED_KEY`, redeploy, enter the login on the page, run a sync, then delete `TAFE_USER` and
  `TAFE_PASS` from Vercel and redeploy. No database migration is needed.

## 4. Deploying on Vercel (upgrade of the existing site)

**Decision (16/12/2026, project owner):** the Rejection Hub is deployed as an **upgrade of the existing PPP site**.
It keeps the **same domain, the same Vercel project, the same Supabase project and the same `defect-media` bucket**.
No new Vercel project and no new database are created. The step-by-step plan, with backups, the exact commands and
the rollback, is **`PRODUCTION-UPGRADE-PLAN.md`**; follow it rather than the short summary below.

Follow `DEPLOY-VERCEL.md` for the settings, with these differences:

1. **Same Vercel project.** The new code reaches it through a reviewed pull request into that project's existing
   production branch (Vercel → Settings → Git shows which branch). The domain stays attached; no DNS change.
2. **Region is Mumbai (`bom1`)** in `vercel.json`, because **TAFE Channel only answers servers in India**.
   - The existing Supabase project stays where it is. Check its region before the upgrade
     (`PRODUCTION-UPGRADE-PLAN.md`, Appendix A): if it is not in Mumbai, every request crosses between the two
     regions, so measure the speed on a Preview deployment first.
   - Keep the existing CA certificate (`backend/certs/supabase-ca.crt`); it belongs to the existing project.
3. Keep the existing variables. Make sure `AUTO_MIGRATE=false` is set, and add `FUNCTION_MAX_SECONDS=300`.
   **Later, only after approval:** `TAFE_CRED_KEY` (mark it **Sensitive**; then enter the TAFE login in the app, section 4a) and then `CRON_SECRET`
   (32+ random characters, **Sensitive**) to switch on the daily schedule.
4. **Migrations:** back up first, then run the two new migrations (`0009`, `0010`) from the PC against the existing
   database (exact commands: `PRODUCTION-UPGRADE-PLAN.md`, Appendix B). Both only add tables and columns; every
   existing complaint, photo, translation and user keeps its values.
5. **Schedule:** `vercel.json` has four daily cron triggers: 07:30, 08:30, 13:30 and 14:30 India time.
   - On the free **Hobby** plan each fires once a day, at some minute inside its hour, and a call may work about
     4 minutes. The second trigger of each slot continues or retries the first.
   - On **Pro** you can add more triggers.
   - Note: Vercel's Hobby plan is for non-commercial use, so check with your manager which plan the company uses.
6. After deploying:
   - open `/api/health`;
   - then *TAFE sync → Sync now*. The log shows each step. If TAFE answers oddly, the log names the step.
7. **Sync now on Vercel:** each call works up to about 4 minutes. The page keeps calling until the sync is finished,
   so keep it open. On the PC one call works 2 minutes and the page continues the same way.

## 5. Developer notes

- **Code:**
  - `backend/app/services/tafe/`: the reader. `jsf.py` parses pages, `client.py` handles sign-in, cookies,
    retries and expiry, `reader.py` reads the TAFE pages.
  - `services/tafe_sync.py`: runs in resumable steps.
  - `services/tafe_complaints.py`: notification → complaint, locks, conflicts.
  - `services/history_import.py`, `routers/analytics.py`.
  - `services/process_docs.py`, `routers/process_docs.py`.
  - `routers/sync.py`: includes `/api/cron/tafe-sync`.
- **Tests:** `tests/test_rejection_hub.py` runs the whole sync against `tests/fake_tafe.py`, a stand-in built from
  `TAFE_Channel_Rejection_Pages_Report.txt` with the same form ids, AJAX replies, popups and session expiry.
  ```
  cd backend
  set TEST_DATABASE_URL=postgresql://postgres:PASS@localhost:5432/defect_test
  python -m pytest
  ```
- **First live run:** the stand-in follows the report, but the real TAFE pages may differ in small ways. On the PC,
  unexpected pages are saved (with tokens removed) in `backend/data/tafe_debug/`. Send one of those files if a step
  fails, and the reader can be adjusted.
- **Not tested against the real TAFE Channel yet:**
  - the sign-in form;
  - opening TIPS II details. The report could not confirm the `keyid` there, so the reader tries the row's link first
    and the details page address second.

## TAFE complaints nobody publishes

A TAFE complaint that is still a **draft**, or was **taken off the TV**, is deleted automatically at the
first sync on or after **7 days** (`TAFE_DRAFT_DAYS`) from its last change, counted in IST days.

- A new TAFE report for the same part, or any edit by a person, restarts the 7 days.
- Hand-typed complaints and published complaints are never touched (published ones follow the 21-day expiry).
- The complaint list and the complaint page show the date ("Deleted … if not published").
- Its TAFE notifications are marked as deleted, so the sync does not make it again by itself.
  The run card on the Sync page has **Let the sync bring them back** to undo it.
