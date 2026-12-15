import { useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, fmtDateTime } from '../api'
import AdminShell from '../components/AdminShell'
import { useToast } from '../components/Toast'

const STATUS = { done: ['Finished', 'pass'], partial: ['Not finished', 'amber'], running: ['Running', 'amber'], failed: ['Failed', 'reject'] }
const CALL_TIMEOUT = 6 * 60 * 1000   // one call can work up to ~5 minutes on Vercel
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
  const stop = useRef(false)

  const load = useCallback(async () => {
    try {
      const [s, r] = await Promise.all([api('/api/admin/sync/status'), api('/api/admin/sync/runs')])
      setStatus(s); setRuns(r); setError('')
    } catch (e) { setError(e.message) }
  }, [])
  useEffect(() => { load(); return () => { stop.current = true } }, [load])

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

  const start = async () => {
    const json = mode === 'range' ? { date_from: range.from || null, date_to: range.to || null } : (days ? { days: Number(days) } : {})
    setBusy(true); stop.current = false
    try {
      const run = await drive(await api('/api/admin/sync/start', { method: 'POST', json, timeout: CALL_TIMEOUT }))
      const s = run.stats || {}
      if (run.status === 'done') toast(`Sync finished: ${s.complaints_created || 0} new complaint(s), ${s.complaints_updated || 0} updated.`)
      else toast(run.error || 'The sync did not finish. See the log below.', 'error')
    } catch (e) { toast(e.message, 'error') } finally { setBusy(false); load() }
  }

  const resume = async (run) => {
    setBusy(true); stop.current = false
    try {
      const r = await drive(await api(`/api/admin/sync/runs/${run.id}/continue`, { method: 'POST', timeout: CALL_TIMEOUT }))
      toast(r.status === 'done' ? 'Sync finished.' : (r.error || 'The sync did not finish.'), r.status === 'done' ? 'ok' : 'error')
    } catch (e) { toast(e.message, 'error') } finally { setBusy(false); load() }
  }

  const showLog = async (run) => {
    if (open?.id === run.id) { setOpen(null); return }
    try { setOpen(await api(`/api/admin/sync/runs/${run.id}`)) } catch (e) { toast(e.message, 'error') }
  }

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
              <div><dt>Runs</dt><dd>Every day at {status.times.join(' and ')} (India time)</dd></div>
              <div><dt>Started by</dt><dd>{status.where === 'vercel' ? (status.cron_secret_set ? 'Vercel Cron' : 'Vercel Cron — CRON_SECRET is missing, so scheduled runs are refused') : (status.scheduler_on ? 'this server, while it is running' : 'nothing (TAFE_SCHEDULER is off)')}</dd></div>
              <div><dt>Looks back</dt><dd>{status.sync_days} days each time</dd></div>
              <div><dt>Plants</dt><dd>{status.plants.join(', ')} (company {status.company})</dd></div>
              <div><dt>New complaints</dt><dd>for notifications from the last {status.complaint_days} days</dd></div>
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
            <button className="btn btn-primary btn-block" disabled={busy || !status.configured || status.busy} onClick={start}>
              {busy ? 'Syncing… keep this page open' : 'Sync now'}
            </button>
            <p className="muted small side-note">Use a longer range to start over after a gap. For years of history (for the AI root-cause suggestions), run <code>scripts\tafe_sync.py --from 01/01/2023</code> on the factory PC.</p>
          </section>
        </div>
      )}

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
                    <tr key={r.id}>
                      <td>{fmtDateTime(r.started_at)}</td>
                      <td>{r.trigger === 'schedule' ? 'Scheduled' : r.trigger === 'cli' ? 'PC script' : 'Sync now'}{r.tries > 1 ? ` (try ${r.tries})` : ''}</td>
                      <td className="small">{fmtDay(r.date_from)} – {fmtDay(r.date_to)}</td>
                      <td><span className={`pill pill-${tone}`}>{label}</span>{r.error && <div className="muted small">{r.error}</div>}</td>
                      <td className="small">{s.listed || 0} listed · {s.new_notifications || 0} new · {s.complaints_created || 0} created · {s.complaints_updated || 0} updated</td>
                      <td className="row-actions">
                        <button className="btn btn-sm" onClick={() => showLog(r)}>{open?.id === r.id ? 'Hide log' : 'Log'}</button>
                        {(r.status === 'partial' || r.status === 'failed') && <button className="btn btn-sm" disabled={busy} onClick={() => resume(r)}>{r.status === 'failed' ? 'Retry' : 'Continue'}</button>}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
        {open && <RunCard run={open} />}
      </section>
      <p className="muted small">New complaints appear as drafts in <Link to="/admin">Complaints</Link> (filter "From TAFE Channel"). Add photos, check the text and publish.</p>
    </AdminShell>
  )
}

function RunCard({ run, live }) {
  const s = run.stats || {}
  const pct = run.units_total ? Math.round((100 * run.units_done) / run.units_total) : 0
  return (
    <section className="panel run-card" aria-live={live ? 'polite' : undefined}>
      <div className="panel-title-row">
        <h2>{live ? 'Sync in progress' : 'Sync log'}</h2>
        <span className="muted small">{run.units_done} of {run.units_total} steps</span>
      </div>
      <div className="progress"><span style={{ width: `${pct}%` }} /></div>
      <p className="small">
        {s.listed || 0} notifications listed, {s.details_read || 0} opened, {s.complaints_created || 0} complaints created,
        {' '}{s.complaints_updated || 0} updated, {s.ai_done || 0} tidied by AI, {s.root_causes || 0} root causes suggested, {s.requests || 0} requests to TAFE.
      </p>
      {run.problems?.length > 0 && <ul className="checklist">{run.problems.map((p, i) => <li key={i}><strong>{p.unit}:</strong> {p.message}</li>)}</ul>}
      <pre className="log">{(run.log || []).join('\n')}</pre>
    </section>
  )
}
