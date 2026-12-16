import { useEffect, useState } from 'react'
import { api, fmtDateTime } from '../api'
import AdminShell from '../components/AdminShell'
import { loadAiStatus } from '../components/ExplanationPanel'
import { useToast } from '../components/Toast'

const HELP = {
  auto_manual: 'AI writes Hindi and Tamil when a complaint is created, imported from TAFE or its English changes. An administrator approves each translation before the TV shows it.',
  auto_approve: 'AI writes them and approves only the translations that pass every check (numbers, part numbers, codes, units, tolerances). Anything that fails a check, or fails to generate, waits for an administrator.',
  manual: 'Nothing is written automatically. Administrators type the translations, or press Generate on a part when they want AI to write one.',
}

/** Admin settings: how Hindi and Tamil translations are written and approved. */
export default function SettingsPage() {
  const toast = useToast()
  const [data, setData] = useState(null)
  const [mode, setMode] = useState('')
  const [busy, setBusy] = useState('')
  const [error, setError] = useState(null)

  const load = () => api('/api/admin/settings/translation')
    .then((d) => { setData(d); setMode(d.mode); setError(null) })
    .catch((e) => setError(e.message))
  useEffect(() => { load() }, [])

  const save = async () => {
    setBusy('save')
    try {
      const d = await api('/api/admin/settings/translation', { method: 'PUT', json: { mode } })
      setData(d); loadAiStatus(true)
      toast(`Translation mode: ${d.label}`)
    } catch (e) { toast(e.message, 'error') } finally { setBusy('') }
  }

  const retry = async () => {
    setBusy('retry')
    try {
      const r = await api('/api/admin/translations/retry-failed', { method: 'POST', timeout: 600000 })
      toast(r.retried ? `${r.succeeded} of ${r.retried} failed translation(s) written now.${r.failed ? ' The rest still failed.' : ''}`
        : 'No failed translations to retry.', r.failed ? 'error' : undefined)
    } catch (e) { toast(e.message, 'error') } finally { setBusy('') }
  }

  return (
    <AdminShell>
      <div className="dash-head">
        <h1>Settings</h1>
        <p className="muted">Hindi and Tamil translations for the Worker TV.</p>
      </div>
      {error && <div className="callout callout-reject">{error} <button className="link-btn" onClick={load}>Retry</button></div>}
      {data && (
        <section className="panel">
          <h2>Translation mode</h2>
          <div className="settings-modes" role="radiogroup" aria-label="Translation mode">
            {data.modes.map((m) => (
              <label key={m.value}>
                <input type="radio" name="mode" value={m.value} checked={mode === m.value} onChange={() => setMode(m.value)} />
                <span><strong>{m.label}</strong>{m.value === 'auto_approve' && <span className="muted"> (default)</span>}
                  <br /><span className="muted small">{HELP[m.value]}</span></span>
              </label>
            ))}
          </div>
          {!data.server_auto_translate && (
            <div className="callout callout-amber">The server setting <code>AUTO_TRANSLATE=false</code> currently stops automatic writing, whatever the mode.</div>
          )}
          {data.mode === 'auto_approve' && !data.server_auto_approve && (
            <div className="callout callout-amber">The server setting <code>AUTO_APPROVE_TRANSLATIONS=false</code> currently stops automatic approval.</div>
          )}
          <p className="muted small">The Worker TV shows only approved Hindi and Tamil, always next to the English. A translation edited by an administrator is never replaced automatically.
            {data.updated_at && <> Last changed {fmtDateTime(data.updated_at)}.</>}</p>
          <div className="expl-actions">
            <button type="button" className="btn btn-primary" onClick={save} disabled={!!busy || mode === data.mode}>{busy === 'save' ? 'Saving…' : 'Save'}</button>
          </div>
          <h2>Failed translations</h2>
          <p className="muted small">Translations that could not be written (for example a rate limit or a timeout) are shown as Failed on their part. Automatic attempts stop after three failures; retry them here or on the part.</p>
          <button type="button" className="btn" onClick={retry} disabled={!!busy}>{busy === 'retry' ? 'Retrying…' : 'Retry failed translations'}</button>
        </section>
      )}
    </AdminShell>
  )
}
