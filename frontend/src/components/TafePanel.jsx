import { useState } from 'react'
import { api, fmtDate, fmtDateTime } from '../api'
import { useToast } from './Toast'

const show = (v) => (v === null || v === undefined || v === '' ? '–' : String(v))
const FIELD_ORDER = ['part.description', 'part.part_number', 'part.quantity_rejected', 'plant', 'inspection_date', 'part_name', 'batch_number']
const ROOT_LABELS = { root_cause: 'Occurrence root cause', escape_root_cause: 'Escape root cause', system_root_cause: 'System root cause', capa: 'CAPA', rework: 'Containment / rework', qty_at_transit: 'Qty at transit', ver_remarks: 'SQA verification', appr_remarks: 'PQA approval' }

/** What TAFE Channel says about this complaint: the link, field locks, changes to decide, and TAFE's own RCA. */
export default function TafePanel({ detail, onDetail }) {
  const toast = useToast()
  const [busy, setBusy] = useState('')
  const t = detail.tafe
  if (!t) return null
  const n = t.notification || {}
  const locked = new Set(t.locked)
  const conflicts = Object.entries(t.conflicts || {})
  const rca = n.detail?.fields || {}
  const tables = n.detail?.tables || {}

  const act = async (path, field, msg) => {
    setBusy(path + field)
    try {
      const d = await api(`/api/admin/complaints/${detail.id}/tafe/${path}`, { method: 'POST', json: field ? { field } : undefined, timeout: 120000 })
      onDetail(d); toast(msg)
      if (d.warnings?.length) toast(d.warnings.join(' '), 'warn')
    } catch (e) { toast(e.message, 'error') } finally { setBusy('') }
  }

  return (
    <section className="panel tafe-panel">
      <div className="panel-title-row">
        <h2>From TAFE Channel</h2>
        <span className="muted small">Last synced {fmtDateTime(t.synced_at)}</span>
      </div>
      <div className="pill-row">
        <span className="pill pill-neutral">Notification {t.notification_no}</span>
        {t.notification_type_label && <span className="pill pill-neutral">{t.notification_type_label}</span>}
        {t.tips_level && <span className="pill pill-neutral">TIPS {t.tips_level}</span>}
        {t.status && <span className="pill pill-amber">{t.status}</span>}
        {n.priority_type && <span className="pill pill-muted">{n.priority_type}</span>}
      </div>

      {conflicts.length > 0 && (
        <div className="callout callout-amber">
          <strong>TAFE changed {conflicts.length === 1 ? 'a field' : 'fields'} you had edited.</strong> Your text is still used. Choose for each:
          {conflicts.map(([k, c]) => (
            <div key={k} className="conflict">
              <div><strong>{t.labels[k] || k}</strong>: TAFE now says “{show(c.tafe)}”</div>
              <div className="callout-actions">
                <button className="btn btn-sm btn-primary" disabled={!!busy} onClick={() => act('use-tafe', k, 'TAFE value used')}>Use TAFE value</button>
                <button className="btn btn-sm" disabled={!!busy} onClick={() => act('keep-mine', k, 'Your value kept')}>Keep mine</button>
              </div>
            </div>
          ))}
        </div>
      )}

      <table className="kv-table">
        <thead><tr><th>Field</th><th>TAFE says</th><th><span className="sr-only">State</span></th></tr></thead>
        <tbody>
          {FIELD_ORDER.filter((k) => k in t.values).map((k) => (
            <tr key={k}>
              <th scope="row">{t.labels[k] || k}</th>
              <td>{k === 'inspection_date' ? fmtDate(t.values[k]) : show(t.values[k])}</td>
              <td>{locked.has(k)
                ? <span className="lock"><span className="pill pill-muted" title="You edited this field. Syncs keep your value.">Edited, kept</span>
                    <button className="link-btn" disabled={!!busy} onClick={() => act('use-tafe', k, 'TAFE value restored')}>Use TAFE value</button></span>
                : <span className="muted small">Follows TAFE</span>}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="muted small">
        {t.description_by_ai ? 'The defect description on the display is TAFE’s text tidied by AI (numbers and part numbers checked). ' : ''}
        Editing a field locks it: later syncs keep your value and tell you here if TAFE changes it.
      </p>
      {t.description_estimated && (
        <div className="callout callout-amber">
          <strong>TAFE has not given the defect text for this notification yet.</strong> The description is the AI's
          probable defect, written from this part's earlier complaints{t.estimate?.history ? ` (${t.estimate.history} on record)` : ''}
          {t.estimate?.confidence ? `, ${t.estimate.confidence} confidence` : ''}.{t.estimate?.reason ? ` ${t.estimate.reason}` : ''}
          {' '}It is replaced automatically when TAFE's text arrives. Check it before publishing.
        </div>
      )}
      {t.ai_warnings?.length > 0 && <ul className="checklist">{t.ai_warnings.map((w) => <li key={w}>{w}</li>)}</ul>}
      <button className="btn btn-sm" disabled={!!busy} onClick={() => act('ai', null, t.values['part.description'] ? 'Tidied with AI; Hindi and Tamil written' : 'Probable description written; Hindi and Tamil written')}>
        {busy === 'ainull' ? 'Working…' : t.values['part.description'] ? 'Tidy with AI and write Hindi / Tamil again' : 'Write probable description from history'}
      </button>
      {n.details_error && <p className="field-error">Details could not be read from TAFE: {n.details_error}</p>}

      {(Object.keys(rca).length > 0 || Object.keys(tables).length > 0) && (
        <details className="tafe-rca">
          <summary>What your team has entered on TAFE (root cause, CAPA)</summary>
          <dl className="kv">
            {Object.entries(rca).map(([k, v]) => <div key={k}><dt>{ROOT_LABELS[k] || k}</dt><dd className="prewrap">{v}</dd></div>)}
          </dl>
          {Object.entries(tables).map(([k, tb]) => (
            <div key={k} className="small"><strong>{k.replace(/_/g, ' ')}</strong>
              <ul>{tb.rows.map((r, i) => <li key={i}>{r.filter(Boolean).join(' · ')}</li>)}</ul></div>
          ))}
        </details>
      )}
    </section>
  )
}
