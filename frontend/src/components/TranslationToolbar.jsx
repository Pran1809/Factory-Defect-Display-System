import { useState } from 'react'
import { api, fmtDateTime } from '../api'
import { useToast } from './Toast'
import Modal from './Modal'

const NAME = { hi: 'Hindi', ta: 'Tamil' }
const SOURCE = { ai: 'AI', manual: 'Typed by admin', ai_edited: 'AI, edited by admin' }

/**
 * Above the Hindi and Tamil boxes of ONE part: the original English, "Regenerate both", "Approve both" and the
 * history of every version (who wrote / approved it, when).
 */
export default function TranslationToolbar({ part, onDetail, ensureSaved, partDirty }) {
  const toast = useToast()
  const [busy, setBusy] = useState('')
  const [ask, setAsk] = useState(null)        // langs that were edited by a person (replace needs confirmation)
  const [history, setHistory] = useState(null)
  const hi = part.hindi_status?.status, ta = part.tamil_status?.status
  const hasBoth = !!part.hindi_translation && !!part.translation
  const bothApproved = hi === 'approved' && ta === 'approved'

  const regenerate = async (confirm = false) => {
    if (partDirty && !(await ensureSaved())) return
    setAsk(null); setBusy('generate')
    try {
      const d = await api(`/api/admin/parts/${part.id}/translations/generate`,
        { method: 'POST', json: { langs: ['hi', 'ta'], confirm_replace: confirm }, timeout: 180000 })
      onDetail(d)
      const failed = Object.entries(d.results || {}).filter(([, r]) => !r.ok)
      if (failed.length) toast(failed.map(([lg, r]) => `${NAME[lg]}: ${r.message}`).join(' '), 'error')
      else toast('Hindi and Tamil generated. Review them, then approve.')
    } catch (e) {
      if (e.code === 'confirm_replace') setAsk(e.body?.langs || ['hi', 'ta'])
      else toast(e.message, 'error')
    } finally { setBusy('') }
  }

  const approveBoth = async () => {
    setBusy('approve')
    try {
      onDetail(await api(`/api/admin/parts/${part.id}/translations/approve`, { method: 'POST', json: {} }))
      toast('Hindi and Tamil approved')
    } catch (e) { toast(e.message, 'error') } finally { setBusy('') }
  }

  const openHistory = async () => {
    setBusy('history')
    try { setHistory(await api(`/api/admin/parts/${part.id}/translations/history`)) }
    catch (e) { toast(e.message, 'error') } finally { setBusy('') }
  }

  return (
    <div className="span-2 tr-toolbar">
      <div className="tr-english">
        <span className="muted small">Original English (translated from this, never changed by translation)</span>
        <p>{part.description}</p>
        {part.original_english && (
          <details className="small"><summary>TAFE Channel's own text</summary><p>{part.original_english}</p></details>
        )}
      </div>
      <div className="expl-tools">
        <button type="button" className="btn btn-sm" onClick={() => regenerate(false)} disabled={!!busy}>
          {busy === 'generate' ? 'Generating both…' : 'Regenerate both'}
        </button>
        <button type="button" className="btn btn-sm btn-pass" onClick={approveBoth}
          disabled={!!busy || partDirty || !hasBoth || bothApproved}
          title={partDirty ? 'Save the part first' : 'Approves the saved Hindi and Tamil texts together'}>
          {busy === 'approve' ? 'Approving…' : bothApproved ? 'Both approved' : 'Approve both'}
        </button>
        <button type="button" className="btn btn-sm btn-ghost" onClick={openHistory} disabled={!!busy}>History</button>
      </div>

      <Modal open={!!ask} onClose={() => setAsk(null)} title="Replace edited translations?" size="sm"
        footer={<><button type="button" className="btn" data-autofocus onClick={() => setAsk(null)}>Keep the edited text</button>
          <button type="button" className="btn btn-primary" onClick={() => regenerate(true)}>Replace with new AI versions</button></>}>
        <p>{(ask || []).map((l) => NAME[l]).join(' and ')} was written or edited by an administrator. New AI versions will
          replace both texts; the edited text stays in the history.</p>
      </Modal>

      <Modal open={!!history} onClose={() => setHistory(null)} title="Translation history" size="lg">
        {history && (
          <>
            <h3 className="small">Versions (newest first)</h3>
            {history.versions.length === 0 && <p className="muted">No translation yet.</p>}
            <ul className="tr-history">
              {history.versions.map((v) => (
                <li key={`${v.lang}-${v.id}`}>
                  <div className="small">
                    <strong>{NAME[v.lang]}</strong> · {SOURCE[v.source] || v.source} · {fmtDateTime(v.created_at)} by {v.created_by}
                    {v.approved && <> · <span className="pill pill-pass">Approved {fmtDateTime(v.approved_at)} by {v.approved_by}</span></>}
                    {v.revoked_at && <> · <span className="pill pill-muted">Approval withdrawn: {v.revoked_reason}</span></>}
                    {!v.matches_current_english && <> · <span className="muted">older English</span></>}
                  </div>
                  <p lang={v.lang} className={v.lang}>{v.text}</p>
                </li>
              ))}
            </ul>
            <h3 className="small">Events</h3>
            <ul className="tr-history small">
              {history.events.map((e, i) => <li key={i}>{fmtDateTime(e.at)} · {e.by} · {e.action.replaceAll('_', ' ')} · {e.note}</li>)}
            </ul>
          </>
        )}
      </Modal>
    </div>
  )
}
