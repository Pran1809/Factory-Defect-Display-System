import { Fragment, useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, fmtDateTime } from '../api'
import AdminShell from '../components/AdminShell'
import Modal from '../components/Modal'
import { useToast } from '../components/Toast'

const STATUS = {
  done: ['Finished', 'pass'], partial: ['Not finished', 'amber'], running: ['Running', 'amber'], failed: ['Failed', 'reject'],
  incomplete: ['Some searches failed', 'reject'], interrupted: ['Interrupted', 'reject'],
}
const RETRYABLE = ['partial', 'failed', 'incomplete', 'interrupted']
const POLL_MS = 2000
const CALL_TIMEOUT = 6 * 60 * 1000   // one call can work up to ~5 minutes on Vercel
const fmtWhen = (iso) => new Date(iso).toLocaleString('en-GB', { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Kolkata' })
const fmtDay = (iso) => (iso ? new Date(iso + 'T00:00:00').toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' }) : '')

export default function SyncPage() {
  const toast = useToast()
  const [status, setStatus] = useState(null)
  const [runs, setRuns] = useState([])
  const [current, setCurrent] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [mode, setMode] = useState('days')
  const [days, setDays] = useState('')
  const [range, setRange] = useState({ from: '', to: '' })
  const [open, setOpen] = useState(null)
  const [opening, setOpening] = useState(null)   // id of the run whose log is being loaded
  const logRef = useRef(null)
  const [ask, setAsk] = useState(null)        // the sync waiting for confirmation (dates come from the server)
  const [largeOk, setLargeOk] = useState(false)
  const [previewing, setPreviewing] = useState(false)
  const [shown, setShown] = useState(null)    // the last preview (dry run): what a sync WOULD do; nothing was saved
  const stop = useRef(false)

  const load = useCallback(async () => {
    try {
      const [s, r] = await Promise.all([api('/api/admin/sync/status'), api('/api/admin/sync/runs')])
      setStatus(s); setRuns(r); setError('')
    } catch (e) { setError(e.message) }
  }, [])
  useEffect(() => { load(); return () => { stop.current = true } }, [load])

  /** While a call is working on the server, show its progress (the server saves it every few seconds). */
  const watch = () => {
    const timer = setInterval(async () => {
      try {
        const s = await api('/api/admin/sync/status')
        if (s.last_run && s.last_run.status === 'running') setCurrent(s.last_run)
      } catch { /* the next tick tries again */ }
    }, POLL_MS)
    return () => clearInterval(timer)
  }

  /** Keep asking the server to continue until the run is finished (each call works a few minutes). */
  const drive = async (first) => {
    let run = first
    setCurrent(run)
    while (run.status === 'partial' && !stop.current) {
      run = await api(`/api/admin/sync/runs/${run.id}/continue`, { method: 'POST', timeout: CALL_TIMEOUT })
      setCurrent(run)
    }
    return run
  }

  const report = (run) => {
    const s = run.stats || {}
    const skips = complaintStep(run)?.message
    // the same figures as the run history and the log (one outcome per notification)
    const done = run.detailed
      ? `Sync finished: ${s.listed || 0} listed (${s.new_notifications || 0} new, ${s.existing_notifications || 0} existing, ${s.duplicates || 0} duplicates). Complaints: ${s.complaints_created || 0} created, ${s.complaints_updated || 0} updated, ${s.complaints_unchanged || 0} unchanged, ${s.complaints_skipped || 0} skipped, ${s.complaints_failed || 0} failed to save.`
      : `Sync finished: ${s.complaints_created || 0} new complaint(s), ${s.complaints_updated || 0} updated.${skips ? ` ${skips}` : ''}`
    if (run.status === 'done') toast(done, s.complaints_failed ? 'error' : undefined)
    else if (run.status === 'incomplete') toast(`Sync finished, but some TAFE searches failed: ${run.error || 'see the log'}. Use Retry to read only those again.`, 'error')
    else toast(run.error || 'The sync did not finish. See the log below.', 'error')
  }

  const request = () => (mode === 'range' ? { date_from: range.from || null, date_to: range.to || null } : (days ? { days: Number(days) } : {}))

  /** Sync now only asks the server which dates it would read (a separate address that never starts a sync);
   *  the dialog shows them. */
  const prepare = async () => {
    try {
      const json = request()
      const plan = await api('/api/admin/sync/plan', { method: 'POST', json })
      setLargeOk(false); setAsk({ json, plan })
    } catch (e) { toast(e.message, 'error') }
  }

  /** Only the Start button of the confirmation dialog starts a sync. */
  const start = async () => {
    const { json, plan } = ask
    setAsk(null)
    setBusy(true); stop.current = false
    const unwatch = watch()
    try {
      const body = { ...json, confirmed: true, confirm_large: plan.large && largeOk }
      report(await drive(await api('/api/admin/sync/start', { method: 'POST', json: body, timeout: CALL_TIMEOUT })))
    } catch (e) { toast(e.message, 'error') } finally { unwatch(); setBusy(false); load() }
  }

  /** Dry run: TAFE is read like a sync, but nothing is saved. The dialog stays open so Start is one click away. */
  const runPreview = async () => {
    const { json, plan } = ask
    setPreviewing(true)
    try {
      const body = { ...json, confirmed: true, confirm_large: plan.large && largeOk }
      setShown(await api('/api/admin/sync/preview', { method: 'POST', json: body, timeout: CALL_TIMEOUT }))
    } catch (e) { toast(e.message, 'error') } finally { setPreviewing(false) }
  }

  const resume = async (run) => {
    setBusy(true); stop.current = false
    const unwatch = watch()
    try {
      report(await drive(await api(`/api/admin/sync/runs/${run.id}/continue`, { method: 'POST', timeout: CALL_TIMEOUT })))
    } catch (e) { toast(e.message, 'error') } finally { unwatch(); setBusy(false); load() }
  }

  // The log opens right under its own row (it used to open below the whole history list, out of sight).
  const showLog = async (run) => {
    if (open?.id === run.id) { setOpen(null); return }
    setOpening(run.id)
    try { setOpen(await api(`/api/admin/sync/runs/${run.id}`)) } catch (e) { toast(e.message, 'error') } finally { setOpening(null) }
  }
  useEffect(() => { if (open) logRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }) }, [open?.id])

  const live = current && (busy || current.status !== 'done') ? current : null

  return (
    <AdminShell>
      <div className="dash-head">
        <h1>TAFE Channel sync</h1>
        <p className="muted">Rejections are read from TAFE Channel automatically and become draft complaints. Read-only: nothing is ever changed on TAFE.</p>
      </div>
      {error && <div className="callout callout-reject">{error} <button className="link-btn" onClick={load}>Retry</button></div>}

      {status && !status.configured && (
        <div className="callout callout-amber">
          <strong>TAFE Channel is not set up yet.</strong> Add <code>TAFE_USER</code> and <code>TAFE_PASS</code> to the server settings
          ({status.where === 'vercel' ? 'Vercel → Settings → Environment Variables, then redeploy' : 'backend\\.env, then restart the server'}).
        </div>
      )}

      {status && (
        <div className="sync-grid">
          <section className="panel">
            <h2>Schedule</h2>
            <dl className="kv">
              <div><dt>Runs</dt><dd>{status.schedule_scope === 'weekly'
                ? <>Once a week: every <strong>{status.weekday}</strong> at {status.times.join(' and ')} (India time){status.next_run ? ` · next ${fmtWhen(status.next_run)}` : ''}</>
                : `Every day at ${status.times.join(' and ')} (India time)`}</dd></div>
              <div><dt>Started by</dt><dd>{status.where === 'vercel' ? (status.cron_secret_set ? 'Vercel Cron' : 'Vercel Cron — CRON_SECRET is missing, so scheduled runs are refused') : (status.scheduler_on ? 'this server, while it is running' : 'nothing (TAFE_SCHEDULER is off)')}</dd></div>
              <div><dt>Reads</dt><dd>{status.schedule_scope === 'weekly'
                ? <>The last <strong>{status.weekly_days} days</strong>, up to the day it runs (last week's {status.weekday} is read again, so nothing is missed; a notification is never counted twice)</>
                : <>Only <strong>yesterday</strong>'s notifications (India time){status.schedule_day ? `: a run today reads ${fmtDay(status.schedule_day)}` : ''}</>}</dd></div>
              <div><dt>Plants</dt><dd>{status.plants.join(', ')} (company {status.company})</dd></div>
              <div><dt>Complaints</dt><dd>One complaint per <strong>part number</strong> with up to {status.issues_per_complaint} defects (more: a second complaint). Reports of the same issue are counted together: times reported and total quantity. {status.group_with_ai && status.auto_ai && status.ai?.available ? 'AI decides which reports are the same issue.' : 'Same issue = similar wording.'} Always drafts.</dd></div>
              <div><dt>Next week</dt><dd>New reports join the part's complaint while it is active. A repeat keeps it on the TV; a <strong>new issue</strong> takes it off the TV until it is published again.</dd></div>
              <div><dt>Not published</dt><dd>{status.draft_days ? <>A TAFE complaint nobody publishes within <strong>{status.draft_days} days</strong> of its last change (draft, or taken off the TV) is <strong>archived</strong> at the next sync (never deleted: photos, videos and history stay; restore it below). Hand-typed drafts stay.</> : 'TAFE drafts stay until someone deals with them.'}</dd></div>
              <div><dt>On the TV</dt><dd>{status.expiry_days ? <>TAFE complaints leave the TV <strong>{status.expiry_days} days</strong> after publishing (archived, can be restored). Complaints typed in by hand stay.</> : 'TAFE complaints stay until someone archives them.'}</dd></div>
              <div><dt>AI after sync</dt><dd>{status.auto_ai ? (status.ai.available ? 'tidies the text, picks a category, drafts Hindi and Tamil' : `off: ${status.ai.message}`) : 'off (TAFE_AUTO_AI=false)'}</dd></div>
            </dl>
          </section>

          <section className="panel">
            <h2>Sync now</h2>
            <div className="seg" role="radiogroup" aria-label="What to read">
              <label><input type="radio" checked={mode === 'days'} onChange={() => setMode('days')} /> Last days</label>
              <label><input type="radio" checked={mode === 'range'} onChange={() => setMode('range')} /> Date range</label>
            </div>
            {mode === 'days'
              ? <label className="field"><span>Days to look back</span>
                  <input type="number" min={1} max={1200} placeholder={String(status.sync_days)} value={days} onChange={(e) => setDays(e.target.value)} /></label>
              : <div className="grid-2">
                  <label className="field"><span>From</span><input type="date" value={range.from} onChange={(e) => setRange((r) => ({ ...r, from: e.target.value }))} /></label>
                  <label className="field"><span>To</span><input type="date" value={range.to} onChange={(e) => setRange((r) => ({ ...r, to: e.target.value }))} /></label>
                </div>}
            <button className="btn btn-primary btn-block" disabled={busy || !status.configured || status.busy || !!ask} onClick={prepare}>
              {busy ? 'Syncing… keep this page open' : 'Sync now'}
            </button>
            <p className="muted small side-note">Use a longer range to start over after a gap. For years of history, run <code>scripts\tafe_sync.py --from 01/01/2023</code> on the factory PC. Every notification read becomes a draft complaint (never published automatically).</p>
          </section>
        </div>
      )}

      <Modal open={!!ask} onClose={() => setAsk(null)} title="Start a TAFE sync?" closeOnBackdrop={false}
        footer={<>
          <button className="btn" data-autofocus onClick={() => setAsk(null)}>Cancel</button>
          <button className="btn" disabled={previewing || (ask?.plan.large && !largeOk)} onClick={runPreview}>
            {previewing ? 'Previewing… (reading TAFE)' : 'Preview (no changes)'}
          </button>
          <button className="btn btn-primary" disabled={previewing || (ask?.plan.large && !largeOk)} onClick={start}>Start sync</button>
        </>}>
        {ask && <>
          <p>This reads TAFE Channel (read-only) for <strong>{ask.plan.days} day{ask.plan.days === 1 ? '' : 's'}</strong>:{' '}
            <strong>{fmtDay(ask.plan.date_from)}{ask.plan.days > 1 ? ` – ${fmtDay(ask.plan.date_to)}` : ''}</strong>.</p>
          <p className="muted">Plants {ask.plan.plants.join(', ')}: TIPS I, TIPS II and response times. New notifications become draft complaints; nothing is published.</p>
          {ask.plan.large && (
            <div className="callout callout-amber">
              <p>Please confirm this range: {(ask.plan.reasons || [`it is longer than ${ask.plan.large_days} days`]).join('; ')}.</p>
              <label><input type="checkbox" checked={largeOk} onChange={(e) => setLargeOk(e.target.checked)} /> Yes, read all {ask.plan.days} days{ask.plan.old ? ' from that date' : ''}</label>
            </div>
          )}
          <p className="muted small">Preview reads TAFE the same way but saves nothing: it lists what the sync would create, update, leave unchanged or skip.</p>
        </>}
      </Modal>

      {shown && <PreviewCard preview={shown} onClose={() => setShown(null)} />}

      {live && <RunCard run={live} live />}

      <section className="panel">
        <div className="panel-title-row"><h2>Recent syncs</h2><button className="btn btn-sm" onClick={load}>Refresh</button></div>
        {runs.length === 0 ? <p className="muted">No sync has run yet.</p> : (
          <div className="table-wrap">
            <table className="table">
              <thead><tr><th>Started</th><th>How</th><th>Dates</th><th>Result</th><th>Found</th><th><span className="sr-only">Actions</span></th></tr></thead>
              <tbody>
                {runs.map((r) => {
                  const [label, tone] = STATUS[r.status] || [r.status, 'neutral']
                  const s = r.stats || {}
                  return (
                    <Fragment key={r.id}>
                    <tr>
                      <td data-label="Started">{fmtDateTime(r.started_at)}</td>
                      <td data-label="How">{r.trigger === 'schedule' ? 'Scheduled' : r.trigger === 'cli' ? 'PC script' : 'Sync now'}{r.tries > 1 ? ` (try ${r.tries})` : ''}</td>
                      <td className="small" data-label="Dates">{fmtDay(r.date_from)} – {fmtDay(r.date_to)}</td>
                      <td data-label="Result"><span className={`pill pill-${tone}`}>{label}</span>{r.error && <div className="muted small">{r.error}</div>}</td>
                      <td className="small" data-label="Found">{runSummary(r)}</td>
                      <td className="row-actions">
                        <button className="btn btn-sm" aria-expanded={open?.id === r.id} aria-controls={`run-log-${r.id}`}
                          disabled={opening === r.id} onClick={() => showLog(r)}>
                          {opening === r.id ? 'Loading…' : open?.id === r.id ? 'Hide log' : 'Log'}
                        </button>
                        {RETRYABLE.includes(r.status) && <button className="btn btn-sm" disabled={busy} onClick={() => resume(r)}>{['partial', 'interrupted'].includes(r.status) ? 'Continue' : 'Retry'}</button>}
                      </td>
                    </tr>
                    {open?.id === r.id && (
                      <tr className="run-log-row" id={`run-log-${r.id}`} ref={logRef}>
                        <td colSpan={6}><RunCard run={open} /></td>
                      </tr>
                    )}
                    </Fragment>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
      <TafeComplaints refreshKey={runs.length + (live ? 1 : 0)} />

      <p className="muted small">New complaints appear as drafts in <Link to="/admin">Complaints</Link> (filter "From TAFE Channel"). Add photos, check the text and publish.</p>
    </AdminShell>
  )
}

const STATE_TABS = [
  ['pending', 'Pending', 'amber', 'Drafts and complaints taken off the TV: waiting for a person to check and publish them.'],
  ['published', 'Published', 'pass', 'On the TV now.'],
  ['expired', 'Expired', 'neutral', 'Their time on the TV is over; archived (nothing deleted).'],
  ['archived', 'Archived', 'muted', 'Not published in time, or archived by a person. Nothing is deleted: restore one to work on it again.'],
]

/** TAFE complaints by state, with Restore for archived and expired ones. Restore = back to "not published" (never
 *  straight onto the TV); its photos, videos, history and TAFE links were kept while it was archived. */
function TafeComplaints({ refreshKey }) {
  const toast = useToast()
  const [tab, setTab] = useState('pending')
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [working, setWorking] = useState(0)
  const load = useCallback(async () => {
    try { setData(await api(`/api/admin/sync/complaints?state=${tab}`)); setError('') } catch (e) { setError(e.message) }
  }, [tab])
  useEffect(() => { load() }, [load, refreshKey])
  const restore = async (c) => {
    setWorking(c.id)
    try {
      await api(`/api/admin/complaints/${c.id}/restore`, { method: 'POST' })
      toast(`${c.complaint_code} restored: it is not on the TV; check it and publish it when ready.`)
      load()
    } catch (e) { toast(e.message, 'error') } finally { setWorking(0) }
  }
  const counts = data?.counts || {}
  const [, , , help] = STATE_TABS.find(([k]) => k === tab)
  return (
    <section className="panel" aria-label="Complaints from TAFE Channel">
      <div className="panel-title-row"><h2>Complaints from TAFE Channel</h2><button className="btn btn-sm" onClick={load}>Refresh</button></div>
      <div className="seg" role="tablist" aria-label="Complaint state">
        {STATE_TABS.map(([k, label, tone]) => (
          <button key={k} role="tab" aria-selected={tab === k} className={`btn btn-sm${tab === k ? ' btn-primary' : ''}`} onClick={() => setTab(k)}>
            {label} <span className={`pill pill-${tone}`}>{counts[k] ?? '–'}</span>
          </button>
        ))}
      </div>
      <p className="muted small">{help}</p>
      {error && <div className="callout callout-reject">{error}</div>}
      {data && data.items.length === 0 && <p className="muted">None.</p>}
      {data && data.items.length > 0 && (
        <div className="table-wrap">
          <table className="table">
            <thead><tr><th>Complaint</th><th>Part number</th><th>Reports</th><th>Media</th><th>{tab === 'published' ? 'Leaves the TV' : tab === 'pending' ? 'Archived if not published' : 'Archived'}</th><th><span className="sr-only">Actions</span></th></tr></thead>
            <tbody>
              {data.items.map((c) => (
                <tr key={c.id}>
                  <td data-label="Complaint"><Link to={`/admin/complaints/${c.id}`}>{c.complaint_code}</Link>{c.part_name && <div className="muted small">{c.part_name}</div>}</td>
                  <td data-label="Part number">{c.part_numbers.join(', ') || '–'}</td>
                  <td data-label="Reports">{c.notifications}{c.issues > 1 ? ` · ${c.issues} issues` : ''}</td>
                  <td data-label="Media">{c.media}</td>
                  <td className="small" data-label="When">
                    {tab === 'published' && (c.expires_at ? fmtDateTime(c.expires_at) : 'never')}
                    {tab === 'pending' && (c.archive_after ? fmtDay(c.archive_after) : 'never')}
                    {(tab === 'expired' || tab === 'archived') && <>{fmtDateTime(c.archived_at)}{c.archive_reason && <div className="muted">{c.archive_reason}</div>}</>}
                  </td>
                  <td className="row-actions">
                    {c.can_restore && <button className="btn btn-sm" disabled={working === c.id} onClick={() => restore(c)}>{working === c.id ? 'Restoring…' : 'Restore'}</button>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}

const seconds = (a, b) => (a && b ? Math.max(0, Math.round((new Date(b) - new Date(a)) / 1000)) : null)
const STEP = { done: ['Done', 'pass'], failed: ['Failed', 'reject'], waiting: ['Waiting', 'neutral'] }

const SKIP_LABELS = {
  no_part_number: 'no part number', no_date: 'no notification date', deleted: 'complaint deleted on purpose before',
  no_details: 'TAFE details not read yet',
}
const reasonsText = (reasons) => Object.entries(reasons || {}).filter(([, n]) => n).map(([k, n]) => `${n} ${SKIP_LABELS[k] || k}`).join(', ')

/** One line for the run history: the full breakdown for runs from 16/12/2026, the stored figures for older runs. */
function runSummary(r) {
  const s = r.stats || {}
  if (!r.detailed) {
    return `${s.listed || 0} listed · ${s.new_notifications || 0} new · ${s.complaints_created || 0} created · ${s.complaints_updated || 0} updated${s.history_only ? ` · ${s.history_only} history only` : ''}${s.skipped_other ? ` · ${s.skipped_other} skipped` : ''}`
  }
  const parts = [`${s.listed || 0} listed`, `${s.new_notifications || 0} new`, `${s.existing_notifications || 0} existing`]
  if (s.duplicates) parts.push(`${s.duplicates} duplicate${s.duplicates === 1 ? '' : 's'}`)
  parts.push(`${s.complaints_created || 0} created`, `${s.complaints_updated || 0} updated`, `${s.complaints_unchanged || 0} unchanged`)
  if (s.complaints_skipped) parts.push(`${s.complaints_skipped} skipped`)
  if (s.complaints_failed) parts.push(`${s.complaints_failed} failed to save`)
  if (s.complaints_new || s.issues_added || s.repeats_merged) parts.push(groupingText(s))
  return parts.join(' · ')
}

/** What the grouping did: new complaints, new defects, repeats counted into a defect (weekly sync, 18/12/2026). */
function groupingText(s) {
  const n = (v, one, many) => `${v || 0} ${(v || 0) === 1 ? one : many}`
  const out = [n(s.complaints_new, 'new complaint', 'new complaints'), n(s.issues_added, 'new defect', 'new defects'),
    n(s.repeats_merged, 'repeat counted', 'repeats counted')]
  if (s.taken_off_tv) out.push(`${s.taken_off_tv} taken off the TV for a new issue`)
  if (s.complaints_expired) out.push(`${s.complaints_expired} expired (archived)`)
  if (s.drafts_deleted) out.push(`${s.drafts_deleted} never published, deleted`)   // runs made by older versions
  if (s.drafts_archived) out.push(`${s.drafts_archived} never published, archived (restorable)`)
  return out.join(', ')
}

/** The whole run's figures (runs from 16/12/2026): every notification has exactly one outcome, so they add up. */
function RunTotals({ s }) {
  const listedOk = (s.listed || 0) === (s.new_notifications || 0) + (s.existing_notifications || 0)
  const outcomeOk = (s.complaints_considered || 0) === (s.complaints_created || 0) + (s.complaints_updated || 0)
    + (s.complaints_unchanged || 0) + (s.complaints_skipped || 0) + (s.complaints_failed || 0)
  const reasons = reasonsText(s.skipped_reasons)
  return (
    <div className="run-totals">
      <div className="table-wrap">
        <table className="table">
          <thead><tr><th>Notifications listed</th><th>New</th><th>Existing</th><th>Duplicates</th><th>Details read</th><th>Details failed</th></tr></thead>
          <tbody>
            <tr>
              <td data-label="Listed">{s.listed || 0}</td><td data-label="New">{s.new_notifications || 0}</td>
              <td data-label="Existing">{s.existing_notifications || 0}</td><td data-label="Duplicates">{s.duplicates || 0}</td>
              <td data-label="Details read">{s.details_read || 0}</td><td data-label="Details failed">{s.details_failed || 0}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <div className="table-wrap">
        <table className="table">
          <thead><tr><th>Notifications considered</th><th>Created</th><th>Updated</th><th>Unchanged</th><th>Skipped</th><th>Failed to save</th></tr></thead>
          <tbody>
            <tr>
              <td data-label="Considered">{s.complaints_considered || 0}</td><td data-label="Created">{s.complaints_created || 0}</td>
              <td data-label="Updated">{s.complaints_updated || 0}</td><td data-label="Unchanged">{s.complaints_unchanged || 0}</td>
              <td data-label="Skipped">{s.complaints_skipped || 0}</td><td data-label="Failed to save">{s.complaints_failed || 0}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p className="muted small">
        Duplicates are extra rows TAFE showed for a notification already listed; each notification is stored once.
        {' '}"Considered" also counts notifications of these dates that were stored by earlier syncs.
        {reasons && <><br /><strong>Skipped:</strong> {reasons}.</>}
        {s.complaints_failed ? <><br /><strong>Failed to save:</strong> {s.complaints_failed} (the reason is in the log below).</> : null}
      </p>
      {(s.complaints_new || s.issues_added || s.repeats_merged || s.complaints_expired || s.drafts_deleted || s.drafts_archived) ? (
        <p className="small"><strong>Grouped by part number:</strong> {groupingText(s)}.</p>
      ) : null}
      {!(listedOk && outcomeOk) && <div className="callout callout-reject">These figures do not add up. Please report this run; the log below has the details.</div>}
      <p className="small">{s.ai_done || 0} tidied by AI, {s.translated || 0} translated, {s.requests || 0} requests to TAFE.</p>
    </div>
  )
}

/** The complaint step of a run (its outcome counts), if it has run. */
const complaintStep = (run) => (run.steps || []).find((x) => x.kind === 'complaints' && x.considered != null)

/** What happened to every notification of the run: created / updated / unchanged / history / skipped (why). */
function ComplaintOutcome({ step }) {
  if (!step) return null
  // runs saved before the age rule was removed can have "retained as history" notifications: still shown for them
  const oldHistory = step.history > 0
  return (
    <div className="table-wrap">
      <table className="table">
        <thead><tr><th>Notifications considered</th><th>Created</th><th>Updated</th><th>Unchanged</th>{oldHistory && <th>Retained as history</th>}<th>Skipped</th></tr></thead>
        <tbody>
          <tr>
            <td data-label="Considered">{step.considered}</td><td data-label="Created">{step.created}</td><td data-label="Updated">{step.updated}</td><td data-label="Unchanged">{step.unchanged}</td>
            {oldHistory && <td data-label="History">{step.history}</td>}<td data-label="Skipped">{step.skipped_other}</td>
          </tr>
        </tbody>
      </table>
      {step.message && <p className="muted small">{step.message}{oldHistory ? ` (This run used the old ${step.window_days}-day rule; sync these dates again to make complaints for them.)` : ''}</p>}
    </div>
  )
}

const OUTCOME_LABEL = { create: 'Would create', update: 'Would update', unchanged: 'Unchanged', skipped: 'Skipped' }
const OUTCOME_TONE = { create: 'pass', update: 'amber', unchanged: 'neutral', skipped: 'reject' }

/** The answer of a preview (dry run). Nothing in it was saved. */
function PreviewCard({ preview: p, onClose }) {
  const c = p.counts || {}
  const reasons = Object.entries(p.skipped_reasons || {})
  return (
    <section className="panel run-card" aria-label="Sync preview">
      <div className="panel-title-row">
        <h2>Preview: {fmtDay(p.date_from)}{p.date_to !== p.date_from ? ` – ${fmtDay(p.date_to)}` : ''}</h2>
        <button className="btn btn-sm" onClick={onClose}>Close preview</button>
      </div>
      <p className="callout callout-amber">Preview only: nothing was saved. No complaint, notification or sync record was created or changed.</p>
      {p.error && <div className="callout callout-reject">{p.error}</div>}
      <div className="table-wrap">
        <table className="table">
          <thead><tr><th>Notifications</th><th>Would create</th><th>Would update</th><th>Unchanged</th><th>Skipped</th></tr></thead>
          <tbody><tr>
            <td data-label="Notifications">{p.notifications_total}</td><td data-label="Would create">{c.create || 0}</td>
            <td data-label="Would update">{c.update || 0}</td><td data-label="Unchanged">{c.unchanged || 0}</td><td data-label="Skipped">{c.skipped || 0}</td>
          </tr></tbody>
        </table>
      </div>
      <p className="muted small">
        {(p.searches || []).length} TAFE search(es){p.duplicates ? `, ${p.duplicates} duplicate row(s) shown by TAFE (counted once)` : ''}; details read for {p.details_read}{p.details_failed ? `, ${p.details_failed} could not be read` : ''}; {p.requests} requests to TAFE.
        {reasons.length > 0 && ` Skipped: ${reasons.map(([r, n]) => `${n} ${r}`).join(', ')}.`}
      </p>
      {(p.notifications || []).length > 0 && (
        <div className="table-wrap">
          <table className="table">
            <thead><tr><th>Notification</th><th>Date</th><th>Plant</th><th>Part number</th><th>Result</th><th>Details</th></tr></thead>
            <tbody>
              {p.notifications.map((n) => (
                <tr key={n.notification_no}>
                  <td data-label="Notification">{n.notification_no}{n.tips_level ? ` (TIPS ${n.tips_level})` : ''}</td>
                  <td data-label="Date" className="small">{fmtDay(n.date)}</td>
                  <td data-label="Plant">{n.plant || '–'}</td>
                  <td data-label="Part number">{n.part_number || '–'}</td>
                  <td data-label="Result"><span className={`pill pill-${OUTCOME_TONE[n.outcome] || 'neutral'}`}>{OUTCOME_LABEL[n.outcome] || n.outcome}</span></td>
                  <td data-label="Details" className="small">{n.reason || (n.changes || []).join(', ') || n.complaint || ''}{n.kept_by_admin ? ` (kept: ${n.kept_by_admin.join(', ')})` : ''}{n.listed_now ? '' : ' (stored, not listed by TAFE now)'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {p.notifications_total > (p.notifications || []).length && <p className="muted small">Showing the first {p.notifications.length} of {p.notifications_total}.</p>}
    </section>
  )
}

function RunCard({ run, live }) {
  const s = run.stats || {}
  const toast = useToast()
  const [restoring, setRestoring] = useState(false)
  const [restored, setRestored] = useState(null)
  const deleted = (s.skipped_reasons?.deleted || 0) + (s.drafts_deleted || 0)
  const restore = async () => {
    setRestoring(true)
    try {
      const r = await api(`/api/admin/sync/runs/${run.id}/restore-deleted`, { method: 'POST' })
      setRestored(r)
      toast(r.restored ? `${r.restored} notification(s) may become complaints again. Run Sync now for ${fmtDay(r.date_from)} – ${fmtDay(r.date_to)}.` : 'Nothing to bring back.')
    } catch (e) { toast(e.message, 'error') } finally { setRestoring(false) }
  }
  const pct = run.units_total ? Math.round((100 * run.units_done) / run.units_total) : 0
  const took = seconds(run.started_at, run.finished_at || run.heartbeat_at)
  const searches = (run.steps || []).filter((x) => x.kind === 'tips' || x.kind === 'resp')
  return (
    <section className="panel run-card" aria-live={live ? 'polite' : undefined}>
      <div className="panel-title-row">
        <h2>{live && run.status !== 'done' ? 'Sync in progress' : 'Sync log'}</h2>
        <span className="muted small">{run.units_done} of {run.units_total} steps{took != null ? ` · ${took} s` : ''}</span>
      </div>
      <div className="progress"><span style={{ width: `${pct}%` }} /></div>
      {run.current && run.status !== 'done' && <p className="small"><strong>Now:</strong> {run.current}</p>}
      {searches.length > 0 && (
        <div className="table-wrap">
          <table className="table">
            <thead><tr><th>TAFE search</th><th>Found</th><th>New</th><th>Existing</th><th>Duplicates</th><th>Details read</th><th>Result</th></tr></thead>
            <tbody>
              {searches.map((x, i) => {
                const [label, tone] = STEP[x.state] || [x.state, 'neutral']
                return (
                  <tr key={i}>
                    <td className="small" data-label="Search">{x.label}</td>
                    <td data-label="Found">{x.found ?? '–'}</td>
                    <td data-label="New">{x.kind === 'tips' ? (x.new ?? '–') : '–'}</td>
                    <td data-label="Existing">{x.kind === 'tips' ? (x.existing ?? '–') : '–'}</td>
                    <td data-label="Duplicates">{x.kind === 'tips' && x.found != null ? (x.duplicates || 0) + (x.repeats || 0) : '–'}</td>
                    <td data-label="Details read">{x.kind === 'tips' && x.details_needed != null ? `${x.details_read} of ${x.details_needed}${x.details_failed ? ` (${x.details_failed} failed)` : ''}` : '–'}</td>
                    <td data-label="Result"><span className={`pill pill-${tone}`}>{label}</span>{x.error && <div className="muted small">{x.error}</div>}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
      {run.detailed ? <RunTotals s={s} /> : <>
        <p className="small">
          {s.listed || 0} notifications listed, {s.details_read || 0} opened, {s.complaints_created || 0} complaints created,
          {' '}{s.complaints_updated || 0} updated, {s.ai_done || 0} tidied by AI, {s.translated || 0} translated, {s.requests || 0} requests to TAFE.
        </p>
        <ComplaintOutcome step={complaintStep(run)} />
      </>}
      {!live && deleted > 0 && ['done', 'incomplete', 'failed'].includes(run.status) && (
        <div className="callout callout-amber">
          {restored
            ? <><strong>{restored.restored} notification(s) allowed again.</strong> Use <strong>Sync now</strong> with the dates {fmtDay(restored.date_from)} – {fmtDay(restored.date_to)} to make their complaints (grouped by part number, as drafts).</>
            : <><strong>{s.drafts_deleted ? `${s.drafts_deleted} complaint(s) were deleted because nobody published them in time` : ''}{s.drafts_deleted && s.skipped_reasons?.deleted ? '; ' : ''}{s.skipped_reasons?.deleted ? `${s.skipped_reasons.deleted} notification(s) were skipped because their complaint had been deleted on purpose` : ''}.</strong> A deleted TAFE complaint is not made again by itself. If that was not meant, let the sync bring them back.
                <div className="callout-actions"><button className="btn btn-sm" disabled={restoring} onClick={restore}>{restoring ? 'Working…' : 'Let the sync bring them back'}</button></div></>}
        </div>
      )}
      {run.problems?.length > 0 && <ul className="checklist">{run.problems.map((p, i) => <li key={i}><strong>{p.unit}:</strong> {p.message}</li>)}</ul>}
      <pre className="log">{(run.log || []).join('\n')}</pre>
    </section>
  )
}
