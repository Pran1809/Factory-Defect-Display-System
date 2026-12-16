import { useEffect, useRef, useState } from 'react'
import { api, fmtDateTime } from '../api'
import { useToast } from './Toast'
import { TranslationPill } from './Status'

const COPY = {
  ta: { name: 'Tamil', base: 'translation', field: 'tamil_text', key: 'translation', state: 'translation_state', lang: 'ta', cls: 'ta' },
  hi: { name: 'Hindi', base: 'hindi', field: 'hindi_text', key: 'hindi_translation', state: 'hindi_translation_state', lang: 'hi', cls: 'hi' },
}

// Whether the server can generate with AI (asked once per page load; the server refuses anyway when it cannot).
let aiStatusRequest = null
function loadAiStatus() {
  aiStatusRequest ??= api('/api/admin/ai-status').catch(() => { aiStatusRequest = null; return { available: true } })
  return aiStatusRequest
}

/**
 * Hindi or Tamil explanation of ONE defective part: generate, edit, save a draft, approve.
 * A failure here never blocks publishing; the display just skips a language that has no approved text.
 */
export default function ExplanationPanel({ lang, part, onDetail, ensureSaved, partDirty }) {
  const c = COPY[lang]
  const toast = useToast()
  const stored = part[c.key]
  const state = part[c.state] || 'none'
  const [text, setText] = useState(stored?.[c.field] || '')
  const [busy, setBusy] = useState('')
  const [error, setError] = useState(null)
  const [warnings, setWarnings] = useState([])
  const [ai, setAi] = useState({ available: true })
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

  const generate = async () => {
    if (partDirty && !(await ensureSaved())) return
    setError(null); setWarnings([])
    const e = await run('generate', async () => {
      const d = await api(`${path}/generate`, { method: 'POST', timeout: 150000 })
      onDetail(d)
      setWarnings(d.warnings || [])
      toast(`${c.name} explanation generated. Review it, then approve.`)
      setTimeout(() => area.current?.focus(), 50)
    })
    if (e) setError({ message: e.message, retryable: e.body?.retryable ?? e.status === 0 })
  }
  const save = async () => {
    const e = await run('save', async () => {
      onDetail(await api(path, { method: 'PUT', json: { [c.field]: text } }))
      toast(ai.auto_approve ? `${c.name} saved and approved.` : `${c.name} draft saved. It still needs approval.`)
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
        <TranslationPill state={state} lang={lang} />
        {stored?.auto_approved && state === 'approved' && <span className="pill pill-muted" title="Written and approved automatically after passing every check. Edit and save if something is wrong.">Approved automatically</span>}
      </div>
      <div className="expl-tools">
        <button type="button" className="btn btn-sm" onClick={generate} disabled={!!busy || aiOff}
          title={aiOff ? 'AI translation is turned off on this server' : undefined}>
          {busy === 'generate' ? 'Generating…' : stored ? 'Regenerate' : 'Generate'}
        </button>
        {partDirty && !aiOff && <span className="muted small">Part changes are saved first.</span>}
      </div>
      {aiOff && (
        <div className="callout callout-amber" role="status">
          <strong>AI translation is off.</strong> {ai.message || `Type the ${c.name} explanation manually, then save and approve it as usual.`}
        </div>
      )}
      {ai.auto_translate && !aiOff && state === 'none' && !busy && <p className="muted small">Written automatically when the part is saved.</p>}
      {busy === 'generate' && <div className="progress-note" role="status"><span className="spinner" aria-hidden="true" />Writing {c.name}. This takes 10 to 40 seconds.</div>}
      {error && (
        <div className="callout callout-reject" role="alert">
          <strong>{c.name} was not generated.</strong> {error.message}
          <div className="callout-actions">
            {error.retryable && <button type="button" className="btn btn-sm" onClick={generate}>Retry</button>}
            <button type="button" className="btn btn-sm" onClick={() => { setError(null); area.current?.focus() }}>Type it manually</button>
          </div>
        </div>
      )}
      {state === 'stale' && <div className="callout callout-amber">The English changed after this was written. {aiOff ? 'Correct it' : 'Regenerate or correct it'}, then approve again.</div>}
      {warnings.length > 0 && <div className="callout callout-amber"><strong>Check before approving</strong><ul>{warnings.map((w) => <li key={w}>{w}</li>)}</ul></div>}
      <textarea ref={area} lang={c.lang} className={`${c.cls} tamil-area`} rows={7} value={text} aria-label={`${c.name} explanation text`}
        onChange={(e) => setText(e.target.value)} disabled={busy === 'generate'} />
      {text.trim().length > 200 && (
        <p className="muted small">{text.trim().length} characters. About 160 characters fit in 2 lines on the TV; longer text is still shown in full, in smaller letters.</p>
      )}
      <div className="expl-actions">
        {stored?.is_approved && !dirty && state === 'approved' && <span className="muted small">Approved {fmtDateTime(stored.approved_at)}</span>}
        {dirty && <span className="muted small">Edited, not saved</span>}
        <button type="button" className="btn btn-sm" onClick={save} disabled={!dirty || !text.trim() || !!busy}>{busy === 'save' ? 'Saving…' : ai.auto_approve ? 'Save' : 'Save draft'}</button>
        <button type="button" className="btn btn-sm btn-pass" onClick={approve}
          disabled={!text.trim() || !!busy || partDirty || (state === 'approved' && !dirty)}
          title={partDirty ? 'Save the part first' : undefined}>
          {busy === 'approve' ? 'Approving…' : state === 'approved' && !dirty ? 'Approved' : `Approve ${c.name}`}
        </button>
      </div>
    </div>
  )
}
