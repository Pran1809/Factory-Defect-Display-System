import { useCallback, useEffect, useState } from 'react'
import { api, fmtDateTime } from '../api'
import { useToast } from './Toast'

const TEXT = [['occurrence_root_cause', 'Occurrence root cause'], ['escape_root_cause', 'Escape root cause (why it was not caught)'], ['system_root_cause', 'System root cause']]
const LISTS = [['five_why', '5-Why'], ['containment', 'Containment'], ['corrective_actions', 'Corrective actions'], ['preventive_actions', 'Preventive actions']]
const toLines = (v) => (Array.isArray(v) ? v.join('\n') : v || '')
const fromLines = (s) => s.split('\n').map((x) => x.trim()).filter(Boolean)

/** AI root-cause suggestion for one part: generated from the PFD / Control Plan and past cases, then reviewed. */
export default function RootCausePanel({ part, index, multiple }) {
  const toast = useToast()
  const [info, setInfo] = useState(null)
  const [draft, setDraft] = useState(null)
  const [form, setForm] = useState(null)
  const [busy, setBusy] = useState('')

  const load = useCallback(async () => {
    try {
      const r = await api(`/api/admin/parts/${part.id}/root-cause`)
      setInfo(r)
      const d = r.drafts[0] || null
      setDraft(d); setForm(d ? d.content : null)
    } catch (e) { toast(e.message, 'error') }
  }, [part.id, toast])
  useEffect(() => { load() }, [load])

  const generate = async () => {
    setBusy('gen')
    try { const d = await api(`/api/admin/parts/${part.id}/root-cause/generate`, { method: 'POST', timeout: 200000 }); setDraft(d); setForm(d.content); toast('Root-cause suggestion ready. Check it before using it.') }
    catch (e) { toast(e.message, 'error') } finally { setBusy('') }
  }
  const save = async (then) => {
    setBusy('save')
    try {
      let d = await api(`/api/admin/root-cause/${draft.id}`, { method: 'PUT', json: { content: form } })
      if (then) d = await api(`/api/admin/root-cause/${draft.id}/${then}`, { method: 'POST' })
      setDraft(d); setForm(d.content)
      toast(then === 'accept' ? 'Accepted' : then === 'discard' ? 'Discarded' : 'Saved')
      if (then === 'discard') load()
    } catch (e) { toast(e.message, 'error') } finally { setBusy('') }
  }
  const copy = async () => {
    const f = form
    const text = [
      `Occurrence root cause: ${f.occurrence_root_cause || ''}`, `Escape root cause: ${f.escape_root_cause || ''}`,
      `System root cause: ${f.system_root_cause || ''}`,
      `CAPA:\n${[...(f.corrective_actions || []).map((x) => `- Corrective: ${x}`), ...(f.preventive_actions || []).map((x) => `- Preventive: ${x}`)].join('\n')}`,
    ].join('\n\n')
    try { await navigator.clipboard.writeText(text); toast('Copied. Paste it into TAFE Channel yourself after checking it.') } catch { toast('Copy failed. Select the text instead.', 'error') }
  }

  if (!info) return null
  const set = (k, v) => setForm((x) => ({ ...x, [k]: v }))
  const ev = draft?.evidence || {}

  return (
    <section className="panel rca-panel">
      <div className="panel-title-row">
        <h2>Root cause suggestion{multiple ? `: part ${index}` : ''}</h2>
        {draft && <span className={`pill pill-${draft.status === 'accepted' ? 'pass' : 'amber'}`}>{draft.status === 'accepted' ? 'Accepted' : 'AI suggestion, review required'}</span>}
      </div>
      <p className="muted small">
        Reads {info.documents.length ? `${info.documents.length} process document(s)${info.generic_documents ? ' (generic, not for this part)' : ''}` : 'no process documents (add the PFD and Control Plan for better suggestions)'},
        {' '}similar past TAFE cases with your team’s root causes, and the part’s complaint history. It is never sent to TAFE.
      </p>
      {!info.ai.available && <div className="callout callout-amber">{info.ai.message}</div>}
      <button className="btn" disabled={!!busy || !info.ai.available || !part.id} onClick={generate}>
        {busy === 'gen' ? 'Thinking… (up to a minute)' : draft ? 'Make a new suggestion' : 'Suggest root cause with AI'}
      </button>

      {draft && form && (
        <div className="rca-form">
          <p className="muted small">Made {fmtDateTime(draft.created_at)} · used {ev.doc_rows || 0} document rows, {ev.cases?.length || 0} past case(s){ev.cases?.length ? ` (${ev.cases.join(', ')})` : ''}, {ev.part_history || 0} earlier complaint(s) on this part
            {ev.repeat ? ` · ${ev.repeat.last_12_months} complaint(s) on this part in the last 12 months` : ''}.</p>
          {form.confidence && <p className="small"><strong>Confidence: {form.confidence}.</strong> {form.confidence_reason}</p>}
          {TEXT.map(([k, l]) => (
            <label key={k} className="field"><span>{l}</span><textarea rows={2} value={form[k] || ''} onChange={(e) => set(k, e.target.value)} /></label>
          ))}
          {Array.isArray(form.process_steps) && form.process_steps.length > 0 && (
            <div className="field"><span>Process steps to check</span>
              <ul className="small">{form.process_steps.map((s, i) => <li key={i}><strong>Op {s.op} {s.operation}</strong>: {s.why}{s.control_plan_check ? ` (Control Plan: ${s.control_plan_check})` : ''}</li>)}</ul></div>
          )}
          <div className="grid-2">
            {LISTS.map(([k, l]) => (
              <label key={k} className="field"><span>{l}</span><small className="muted">One per line</small>
                <textarea rows={5} value={toLines(form[k])} onChange={(e) => set(k, fromLines(e.target.value))} /></label>
            ))}
          </div>
          <label className="field"><span>How to verify</span><textarea rows={2} value={form.verification || ''} onChange={(e) => set('verification', e.target.value)} /></label>
          {form.missing_information?.length > 0 && <div className="callout callout-amber small"><strong>Missing information:</strong> {form.missing_information.join('; ')}</div>}
          {form.references?.length > 0 && <p className="muted small">Based on: {form.references.join(', ')}</p>}
          <div className="callout-actions">
            <button className="btn btn-primary" disabled={!!busy} onClick={() => save('accept')}>Save and accept</button>
            <button className="btn" disabled={!!busy} onClick={() => save()}>Save draft</button>
            <button className="btn" onClick={copy}>Copy for TAFE</button>
            <button className="btn btn-quiet danger" disabled={!!busy} onClick={() => save('discard')}>Discard</button>
          </div>
        </div>
      )}
    </section>
  )
}
