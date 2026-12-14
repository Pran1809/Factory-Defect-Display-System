import { useCallback, useEffect, useRef, useState } from 'react'
import { api, fmtDate, fmtDateTime, upload } from '../api'
import AdminShell from '../components/AdminShell'
import { useToast } from '../components/Toast'

const monthLabel = (m) => new Date(m + '-01T00:00:00').toLocaleDateString('en-GB', { month: 'short', year: '2-digit' })
const num = (n) => (n == null ? '–' : n.toLocaleString())

export default function AnalyticsPage() {
  const toast = useToast()
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [f, setF] = useState({ date_from: '', date_to: '', plant: '' })
  const [importing, setImporting] = useState(false)
  const fileRef = useRef(null)

  const load = useCallback(async () => {
    const q = new URLSearchParams(Object.entries(f).filter(([, v]) => v))
    try { setData(await api(`/api/admin/analytics?${q}`)); setError('') } catch (e) { setError(e.message) }
  }, [f])
  useEffect(() => { load() }, [load])

  const importFile = async (file) => {
    if (!file) return
    const form = new FormData()
    form.append('file', file)
    setImporting(true)
    try {
      const r = await upload('/api/admin/history/import', form)
      toast(`Register imported: ${r.created} new, ${r.updated} updated, ${r.skipped} skipped.`)
      load()
    } catch (e) { toast(e.message, 'error') } finally { setImporting(false); if (fileRef.current) fileRef.current.value = '' }
  }

  const t = data?.totals
  const maxMonth = Math.max(1, ...(data?.by_month || []).map((m) => m.count))
  const maxCat = Math.max(1, ...(data?.pareto || []).map((p) => p.count))

  return (
    <AdminShell>
      <div className="dash-head">
        <h1>Analytics</h1>
        <p className="muted">Every complaint on record: the imported Customer Complaint Register plus every TAFE notification the register does not have yet.</p>
      </div>

      <div className="toolbar">
        <label className="date-filter"><span>From</span><input type="date" value={f.date_from} onChange={(e) => setF({ ...f, date_from: e.target.value })} /></label>
        <label className="date-filter"><span>to</span><input type="date" value={f.date_to} onChange={(e) => setF({ ...f, date_to: e.target.value })} /></label>
        <select value={f.plant} onChange={(e) => setF({ ...f, plant: e.target.value })} aria-label="Plant">
          <option value="">All plants</option>
          {(data?.plants || []).map((p) => <option key={p.code} value={p.code}>{p.label}</option>)}
        </select>
        {(f.date_from || f.date_to || f.plant) && <button className="link-btn" onClick={() => setF({ date_from: '', date_to: '', plant: '' })}>Clear</button>}
        <span className="spacer" />
        <input ref={fileRef} type="file" accept=".xlsx,.xlsm" hidden onChange={(e) => importFile(e.target.files[0])} />
        <button className="btn" disabled={importing} onClick={() => fileRef.current?.click()}>{importing ? 'Importing…' : 'Import complaint register (.xlsx)'}</button>
      </div>
      {data && <p className="muted small">Register: {data.history.rows} rows{data.history.last_import ? `, last imported ${fmtDateTime(data.history.last_import)}` : ' (not imported yet)'}. Importing a newer file updates rows; it never makes duplicates.</p>}
      {error && <div className="callout callout-reject">{error}</div>}

      {t && (
        <section className="stat-row" aria-label="Summary">
          <Stat value={num(t.complaints)} label="complaints" />
          <Stat value={num(t.qty)} label="parts rejected" />
          <Stat value={num(t.parts)} label="different part numbers" />
          <Stat value={`${num(t.from_register)} / ${num(t.from_tafe)}`} label="from register / only on TAFE" />
          <Stat value={t.from ? `${fmtDate(t.from)} – ${fmtDate(t.to)}` : '–'} label="period" small />
        </section>
      )}

      {data && data.by_month.length > 0 && (
        <section className="panel">
          <h2>Complaints per month</h2>
          <div className="col-chart" role="img" aria-label="Complaints per month">
            {data.by_month.map((m) => (
              <div key={m.month} className="col" tabIndex={0} data-tip={m.count ? `${monthLabel(m.month)}: ${m.count} complaint${m.count === 1 ? '' : 's'}, ${num(m.qty)} parts rejected` : `${monthLabel(m.month)}: no complaints on record`}>
                {m.count > 0 && <span className="col-bar" style={{ height: `${(100 * m.count) / maxMonth}%` }} />}
                <span className="col-label">{monthLabel(m.month)}</span>
              </div>
            ))}
          </div>
        </section>
      )}

      {data && data.pareto.length > 0 && (
        <div className="sync-grid">
          <section className="panel">
            <h2>Pareto by defect category</h2>
            <p className="muted small">The categories at the top cause most complaints. Cumulative share on the right.</p>
            <div className="hbars">
              {data.pareto.map((p) => (
                <div key={p.category} className="hbar" tabIndex={0} data-tip={`${p.category}: ${p.count} complaints, ${num(p.qty)} parts, ${p.cum_pct}% cumulative`}>
                  <span className="hbar-name">{p.category}</span>
                  <span className="hbar-track"><span className="hbar-fill" style={{ width: `${(100 * p.count) / maxCat}%` }} /></span>
                  <span className="hbar-val">{p.count}</span>
                  <span className="hbar-cum muted">{p.cum_pct}%</span>
                </div>
              ))}
            </div>
          </section>
          <section className="panel">
            <h2>Repeat alerts</h2>
            <p className="muted small">Parts with {data.repeat_rule.min} or more complaints in the last {data.repeat_rule.days} days of the period.</p>
            {data.repeat_alerts.length === 0 ? <p className="muted">No repeating parts.</p> : (
              <ul className="repeat-list">
                {data.repeat_alerts.map((r) => (
                  <li key={r.part_number}>
                    <span className="pill pill-reject">{r.count}×</span>
                    <div><strong>{r.part_number}</strong> {r.part_desc && <span className="muted">{r.part_desc}</span>}
                      <div className="small muted">{r.categories.join(', ') || 'No category'} · last {fmtDate(r.last_date)}{r.last_text ? ` · “${r.last_text}”` : ''}</div></div>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </div>
      )}

      {data && data.top_parts.length > 0 && (
        <section className="panel">
          <h2>Parts with the most complaints</h2>
          <div className="table-wrap">
            <table className="table">
              <thead><tr><th>Part number</th><th>Part</th><th>Complaints</th><th>Parts rejected</th><th>Main defects</th><th>Last</th></tr></thead>
              <tbody>
                {data.top_parts.map((p) => (
                  <tr key={p.part_number}>
                    <td className="strong">{p.part_number}</td><td>{p.part_desc || '–'}</td><td>{p.count}</td><td>{num(p.qty)}</td>
                    <td className="small">{p.categories.join(', ') || '–'}</td><td className="small">{fmtDate(p.last_date)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {data && data.by_plant.length > 0 && (
        <section className="panel">
          <h2>By plant</h2>
          <div className="table-wrap"><table className="table">
            <thead><tr><th>Plant</th><th>Complaints</th></tr></thead>
            <tbody>{data.by_plant.map((p) => <tr key={p.plant}><td>{p.label}</td><td>{p.count}</td></tr>)}</tbody>
          </table></div>
        </section>
      )}

      {data && data.totals.complaints === 0 && (
        <div className="empty"><p>No complaints on record yet. Import the Customer Complaint Register, or run the TAFE sync.</p></div>
      )}
    </AdminShell>
  )
}

function Stat({ value, label, small }) {
  return <div className="stat"><span className={`stat-value ${small ? 'is-small' : ''}`}>{value}</span><span className="stat-label">{label}</span></div>
}
