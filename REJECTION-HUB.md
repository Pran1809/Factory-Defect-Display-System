# Rejection Hub (branch `rejection-hub`)

The upgrade of PPP (Factory Defect Display System). Rejections are **read from TAFE Channel automatically** every day.
The only manual work is **adding photos and videos** and checking the text before publishing. Everything from PPP
still works: the TV display, the public dashboard, Hindi and Tamil, and photos marked ✓ / ✕.

| Page | What it is for |
|---|---|
| `/admin` → **Complaints** | Every complaint. New ones from TAFE arrive as **drafts**, marked *Waiting for photos*. Filters: *From TAFE Channel*, *Waiting for photos*, *TAFE changed an edited field* |
| `/admin` → **TAFE sync** | The schedule, **Sync now**, re-sync of any date range, and the log of every sync |
| `/admin` → **Analytics** | Import the Customer Complaint Register (Excel). Complaints per month, Pareto by defect category, repeat alerts, top parts, by plant |
| `/admin` → **Process documents** | Upload PFDs and Control Plans (Excel). The AI root-cause suggestion reads them |
| `/display`, `/user` | The TV display and the public dashboard, as in PPP (they now also show the TAFE notification number and type) |

---

## 1. How the daily sync works

1. At **07:00 and 13:00 India time** (`TAFE_SYNC_TIMES`) the server signs in to TAFE Channel with `TAFE_USER` /
   `TAFE_PASS`.
2. For each plant (`TAFE_PLANTS`) it searches the last `TAFE_SYNC_DAYS` days of:
   - **TIPS methodologies – CAPA → TIPS I (Closed+Open, View only)**: the list, then *View Details* of each new or
     changed notification (defect description, qty, root cause, CAPA);
   - **TIPS II (View only)**: the list and its read-only 8D report (defect, 5-why, action plan);
   - **Rejection Notfn Resp time analysis**: TIPS I / II and the *No of days* columns.
3. New notifications become **draft complaints** (one part each). Existing ones are updated if TAFE changed something.
4. If `TAFE_AUTO_AI=true` and AI is available, the AI tidies TAFE's short text into one clear English sentence and
   picks a defect category. It also drafts Hindi and Tamil, which still need approval.
   - TAFE's original text is always kept.
   - If the AI changes or drops a number or a part number, its text is refused and TAFE's text is used.
5. A person adds photos, checks the text and clicks **Publish**. Nothing reaches the TVs without that click.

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

Only notifications from the last `TAFE_COMPLAINT_DAYS` days become new complaints. Older ones are stored as
**history**: their root causes and CAPAs are what the AI learns from.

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
- **Automatic root-cause suggestion:** after each sync, every new TAFE complaint gets one AI root-cause draft. It
  is built from the PFD / Control Plan, similar past TAFE cases and the register history, and appears in the
  complaint editor for review. Turn it off with `TAFE_AUTO_ROOT_CAUSE=false`.
- **Repeat warning:** each complaint shows how many earlier complaints its part had in 6 and 12 months, counted
  over the register plus TAFE. The editor shows it as a red pill, and the TV shows "Repeat: N earlier in 6 months".

## 3. Root-cause suggestion (AI)

In the complaint editor, **Suggest root cause with AI** first looks up three kinds of evidence:
- the part's **PFD and Control Plan** rows (or documents marked `*` = generic, if the part has none);
- **similar past TAFE cases** with the root cause and CAPA your team entered;
- the part's **earlier complaints** from the register.

Claude then drafts the occurrence, escape and system root causes, the process steps to check, the 5-why,
containment, corrective and preventive actions, and how to verify. It cites op numbers and specs only from the
documents, calls causes "possible / likely", and lists missing information.

You edit, then **Save and accept** or **Discard**. **Copy for TAFE** puts the text on the clipboard. **Nothing is ever
sent to TAFE by the app.**

The suggestions improve when:
1. the **PFD and Control Plan of the most-rejected parts** are uploaded (see Analytics → *Parts with the most
   complaints*);
2. past years are synced once with `scripts\tafe_sync.py --from ...`, so the AI sees your team's real root causes.

## 4. Settings (backend\.env on the PC, Environment Variables on Vercel)

Everything from PPP stays the same. New:

| Variable | Default | Meaning |
|---|---|---|
| `TAFE_USER`, `TAFE_PASS` | – | **Required.** TAFE Channel sign-in. Secret: never in GitHub, chat or screenshots |
| `TAFE_PLANTS` | `1000,1030` | Plant codes to read |
| `TAFE_SYNC_DAYS` | `45` | Days each scheduled sync looks back |
| `TAFE_COMPLAINT_DAYS` | `45` | Only notifications this recent become new complaints |
| `TAFE_SYNC_TIMES` | `07:00,13:00` | India time, used by the PC scheduler |
| `TAFE_SCHEDULER` | `true` | PC only: run the sync at those times while the server runs |
| `TAFE_AUTO_AI` | `true` | AI tidy + category + Hindi/Tamil drafts after each sync |
| `CRON_SECRET` | – | **Required on Vercel.** Long random value; Vercel Cron sends it, other callers are refused |
| `TAFE_URL`, `TAFE_COMPANY`, `TAFE_VENDOR` | TAFE defaults | Only if TAFE changes them |
| `FUNCTION_MAX_SECONDS` | `300` | Must match `maxDuration` in `vercel.json` |

## 5. Deploying on Vercel (a new, separate project)

Follow `DEPLOY-VERCEL.md`, with these differences:

1. **New Vercel project** from this repository, **Production Branch = `rejection-hub`** (Settings → Git). PPP's project
   stays as it is.
2. **Region is Mumbai (`bom1`)** in `vercel.json`, because **TAFE Channel only answers servers in India**.
   - Create the **Supabase project in Mumbai (ap-south-1)** as well, so the database is close. Put its CA
     certificate in `backend/certs/supabase-ca.crt`, or keep the current one if you reuse the same Supabase
     organisation.
   - Do not reuse PPP's Tokyo database for this site.
3. Add the variables from DEPLOY-VERCEL.md, plus `TAFE_USER`, `TAFE_PASS` (mark it **Sensitive**), `CRON_SECRET`
   (32+ random characters, **Sensitive**) and `FUNCTION_MAX_SECONDS=300`.
4. **Migrations:** run `alembic upgrade head` from the PC against the new database (section 4 of DEPLOY-VERCEL.md).
   Migration `0009` only adds tables and columns, and every existing row keeps its values.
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

## 6. Developer notes

- **Code:**
  - `backend/app/services/tafe/`: the reader. `jsf.py` parses pages, `client.py` handles sign-in, cookies,
    retries and expiry, `reader.py` reads the TAFE pages.
  - `services/tafe_sync.py`: runs in resumable steps.
  - `services/tafe_complaints.py`: notification → complaint, locks, conflicts.
  - `services/history_import.py`, `routers/analytics.py`.
  - `services/process_docs.py`, `services/root_cause.py`, `routers/process_docs.py`.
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
