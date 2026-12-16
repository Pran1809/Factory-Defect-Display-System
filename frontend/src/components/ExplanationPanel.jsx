import { useEffect, useRef, useState } from 'react'
import { api, fmtDateTime } from '../api'
import { useToast } from './Toast'
import { TranslationStatusPill } from './Status'
import Modal from './Modal'

const COPY = {
  ta: { name: 'Tamil', base: 'translation', field: 'tamil_text', key: 'translation', state: 'translation_state', status: 'tamil_status', lang: 'ta', cls: 'ta' },
  hi: { name: 'Hindi', base: 'hindi', field: 'hindi_text', key: 'hindi_translation', state: 'hindi_translation_state', status: 'hindi_status', lang: 'hi', cls: 'hi' },
}

// Whether the server can generate with AI, and the translation mode (asked once per page load).
let aiStatusRequest = null
export function loadAiStatus(fresh = false) {
  if (fresh) aiStatusRequest = null
  aiStatusRequest ??= api('/api/admin/ai-status').catch(() => { aiStatusRequest = null; return { available: true } })
  return aiStatusRequest
}

/**
 * Hindi or Tamil explanation of ONE defective part: generate, edit, save, approve.
 * Status: Pending, Generated, Approved, Failed or Needs Review (from the server).
 * A translation written or edited by an administrator is never replaced without a confirmation.
 * A failure here never blocks publishing; the display just skips a language that has no approved text.
 */
export default function ExplanationPanel({ lang, part, onDetail, ensureSaved, partDirty }) {
  const c = COPY[lang]
  const toast = useToast()
  const stored = part[c.key]
  const state = part[c.state] || 'none'
  const st = part[c.status] || { status: 'pending', problems: [] }
  const [text, setText] = useState(stored?.[c.field] || '')
  const [busy, setBusy] = useState('')
  const [error, setError] = useState(null)
  const [warnings, setWarnings] = useState([])
  const [ai, setAi] = useState({ available: true })
  const [ask, setAsk] = useState(false)
  const lastId = useRef(stored?.id ?? null)
  const area = useRef(null)
  const path = `/api/admin/parts/${part.id}/${c.base}`

  // Replace the box only when the stored text is a different version (keeps unsaved typing otherwise).
  useEffect(() => {
    const id = stored?.id ?? null
    if (id !== lastId.current) { setText(stored?.[c.field] || ''); lastId.current = id }
  }, [stored?.id]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    let live = true
    loadAiStatus().then((s) => { if (live && s) setAi(s) })
    return () => { live = false }
  }, [])
  const aiOff = ai.available === false

  const dirty = text.trim() !== (stored?.[c.field] || '').trim()

  const run = async (kind, fn) => {
    setBusy(kind)
    try { await fn() } catch (e) { return e } finally { setBusy('') }
    return null
  }

  const generate = async (confirm = false) => {
    if (partDirty && !(await ensureSaved())) return
    setError(null); setWarnings([]); setAsk(false)
    const e = await run('generate', async () => {
      const d = await api(`${path}/generate${confirm ? '?confirm_replace=true' : ''}`, { method: 'POST', timeout: 150000 })
      onDetail(d)
      setWarnings(d.warnings || [])
      toast(`${c.name} explanation generated. Review it, then approve.`)
      setTimeout(() => area.current?.focus(), 50)
    })
    if (e?.code === 'confirm_replace') { setAsk(true); return }
    if (e) setError({ message: e.message, retryable: e.body?.retryable ?? e.status === 0 })
  }
  const save = async () => {
    const e = await run('save', async () => {
      const d = await api(path, { method: 'PUT', json: { [c.field]: text } })
      onDetail(d)
      const approved = d.parts?.find((p) => p.id === part.id)?.[c.status]?.status === 'approved'
      toast(approved ? `${c.name} saved and approved.` : `${c.name} saved. It still needs approval.`)
    })
    if (e) toast(e.message, 'error')
  }
  const approve = async () => {
    const e = await run('approve', async () => {
      onDetail(await api(`${path}/approve`, { method: 'POST', json: { [c.field]: text } }))
      setWarnings([])
      toast(`${c.name} explanation approved`)
    })
    if (e) toast(e.message, 'error')
  }

  return (
    <div className="expl">
      <div className="expl-head">
        <strong>{c.name}</strong>
        <TranslationStatusPill status={st.status} name={c.name} />
        {st.protected && <span className="pill pill-muted" title="Written or edited by an administrator: never replaced automatically">Edited by admin</span>}
        {stored?.auto_approved && st.status === 'approved' && <span className="pill pill-muted" title="Written and approved automatically after passing every check. Edit and save if something is wrong.">Approved automatically</span>}
      </div>
      <div className="expl-tools">
        <button type="button" className="btn btn-sm" onClick={() => generate(false)} disabled={!!busy || aiOff}
          title={aiOff ? 'AI translation is turned off on this server' : undefined}>
          {busy === 'generate' ? 'Generating…' : stored ? `Generate ${c.name} again` : `Generate ${c.name}`}
        </button>
        {partDirty && !aiOff && <span className="muted small">Part changes are saved first.</span>}
      </div>
      {aiOff && (
        <div className="callout callout-amber" role="status">
          <strong>AI translation is off.</strong> {ai.message || `Type the ${c.name} explanation manually, then save and approve it as usual.`}
        </div>
      )}
      {ai.auto_translate && !aiOff && st.status === 'pending' && !busy && <p className="muted small">Written automatically when the part is saved.</p>}
      {busy === 'generate' && <div className="progress-note" role="status"><span className="spinner" aria-hidden="true" />Writing {c.name}. This takes 10 to 40 seconds.</div>}
      {error && (
        <div className="callout callout-reject" role="alert">
          <strong>{c.name} was not generated.</strong> {error.message}
          <div className="callout-actions">
            {error.retryable && <button type="button" className="btn btn-sm" onClick={() => generate(false)}>Retry</button>}
            <button type="button" className="btn btn-sm" onClick={() => { setError(null); area.current?.focus() }}>Type it manually</button>
          </div>
        </div>
      )}
      {!error && st.status === 'failed' && st.error && (
        <div className="callout callout-reject" role="alert">
          <strong>{c.name} could not be written automatically.</strong> {st.error.message}
          <div className="callout-actions">
            {!aiOff && <button type="button" className="btn btn-sm" onClick={() => generate(false)} disabled={!!busy}>Retry</button>}
            <button type="button" className="btn btn-sm" onClick={() => area.current?.focus()}>Type it manually</button>
          </div>
        </div>
      )}
      {st.status === 'needs_review' && warnings.length === 0 && (
        <div className="callout callout-amber">
          <strong>Needs review before approval.</strong>
          {st.problems?.length > 0 && <ul>{st.problems.map((w) => <li key={w}>{w}</li>)}</ul>}
          {state === 'stale' && (st.protected
            ? <span className="small">It was edited by an administrator, so it is not replaced automatically. Correct it, or generate a new version.</span>
            : <span className="small">{aiOff ? 'Correct it' : 'Generate it again or correct it'}, then approve.</span>)}
        </div>
      )}
      {warnings.length > 0 && <div className="callout callout-amber"><strong>Check before approving</strong><ul>{warnings.map((w) => <li key={w}>{w}</li>)}</ul></div>}
      <textarea ref={area} lang={c.lang} className={`${c.cls} tamil-area`} rows={7} value={text} aria-label={`${c.name} explanation text`}
        onChange={(e) => setText(e.target.value)} disabled={busy === 'generate'} />
      {text.trim().length > 200 && (
        <p className="muted small">{text.trim().length} characters. About 160 characters fit in 2 lines on the TV; longer text is still shown in full, in smaller letters.</p>
      )}
      <div className="expl-actions">
        {stored?.is_approved && !dirty && st.status === 'approved' && <span className="muted small">Approved {fmtDateTime(stored.approved_at)}</span>}
        {dirty && <span className="muted small">Edited, not saved</span>}
        <button type="button" className="btn btn-sm" onClick={save} disabled={!dirty || !text.trim() || !!busy}>{busy === 'save' ? 'Saving…' : 'Save'}</button>
        <button type="button" className="btn btn-sm btn-pass" onClick={approve}
          disabled={!text.trim() || !!busy || partDirty || (st.status === 'approved' && !dirty)}
          title={partDirty ? 'Save the part first' : undefined}>
          {busy === 'approve' ? 'Approving…' : st.status === 'approved' && !dirty ? 'Approved' : `Approve ${c.name}`}
        </button>
      </div>
      <Modal open={ask} onClose={() => setAsk(false)} title={`Replace the edited ${c.name}?`} size="sm"
        footer={<><button type="button" className="btn" data-autofocus onClick={() => setAsk(false)}>Keep the edited text</button>
          <button type="button" className="btn btn-primary" onClick={() => generate(true)}>Replace with a new AI version</button></>}>
        <p>This {c.name} text was written or edited by an administrator. A new AI version will replace it; the edited text stays in the history.</p>
      </Modal>
    </div>
  )
}
