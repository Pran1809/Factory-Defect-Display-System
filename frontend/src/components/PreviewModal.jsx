import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api'
import Modal from './Modal'
import { MediaStrip } from './MediaStrip'
import { StatusPill, TamilPill, TranslationPill } from './Status'
import { useToast } from './Toast'

/** Read-only preview before publication with the main actions. Never traps: Close, Escape and backdrop all work. */
export default function PreviewModal({ complaintId, open, onClose, onUpdated }) {
  const toast = useToast()
  const navigate = useNavigate()
  const [c, setC] = useState(null)
  const [loadError, setLoadError] = useState('')
  const [busy, setBusy] = useState('')
  const [blockers, setBlockers] = useState([])

  useEffect(() => {
    if (!open || !complaintId) return
    let alive = true
    setC(null); setLoadError(''); setBlockers([])
    api(`/api/admin/complaints/${complaintId}`)
      .then((d) => alive && setC(d))
      .catch((e) => alive && setLoadError(e.message))
    return () => { alive = false }
  }, [open, complaintId])

  const act = async (name, path, body, okMsg) => {
    setBusy(name)
    setBlockers([])
    try {
      const d = await api(path, { method: 'POST', json: body })
      setC(d)
      onUpdated?.(d)
      toast(okMsg)
    } catch (e) {
      if (e.body?.blockers) setBlockers(e.body.blockers)
      else toast(e.message, 'error')
    } finally {
      setBusy('')
    }
  }

  const footer = c && (
    <>
      <button className="btn" onClick={onClose}>Cancel preview</button>
      <span className="spacer" />
      <button className="btn" onClick={() => { onClose(); navigate(`/admin/complaints/${c.id}`) }}>Edit complaint</button>
      {c.status === 'published' ? (
        <button className="btn btn-danger-quiet" disabled={!!busy}
          onClick={() => act('unpublish', `/api/admin/complaints/${c.id}/unpublish`, undefined, 'Removed from the display')}>
          {busy === 'unpublish' ? 'Unpublishing…' : 'Unpublish'}
        </button>
      ) : c.status !== 'archived' && (
        <button className="btn btn-primary" disabled={!!busy}
          onClick={() => act('publish', `/api/admin/complaints/${c.id}/publish`, undefined, 'Published to the display')}>
          {busy === 'publish' ? 'Publishing…' : 'Publish'}
        </button>
      )}
    </>
  )

  return (
    <Modal open={open} onClose={onClose} title={c ? `Preview ${c.complaint_code}` : 'Preview'} size="xl" footer={footer}>
      {!c && !loadError && <div className="loading-block" aria-busy="true">Loading complaint…</div>}
      {loadError && <p className="field-error">{loadError}</p>}
      {c && (
        <div className="preview">
          <div className="preview-head">
            <div>
              <div className="preview-code">{c.complaint_code}</div>
              <h3 className="preview-part">{c.plant ? `Plant ${c.plant}` : 'No plant recorded'}</h3>
              <p className="muted">
                {c.complaint_type === 'multiple' ? `Multiple-Part, ${c.parts.length} parts` : 'Single-Part'}
                {c.material ? `, ${c.material}` : ''}
                {c.legacy?.product_id ? `, earlier Product ID ${c.legacy.product_id}` : ''}
              </p>
            </div>
            <div className="pill-row"><StatusPill status={c.status} /><TamilPill state={c.translation_state} /><TranslationPill state={c.hindi_translation_state} lang="hi" /></div>
          </div>

          {(blockers.length > 0 || (c.publish_blockers.length > 0 && c.status !== 'published')) && (
            <div className="callout callout-amber" role="alert">
              <strong>Before publishing</strong>
              <ul>{(blockers.length ? blockers : c.publish_blockers).map((b) => <li key={b}>{b}</li>)}</ul>
            </div>
          )}

          {c.customer_requirements && <section className="preview-block"><h4>Customer requirements</h4><p className="prewrap">{c.customer_requirements}</p></section>}

          {c.parts.map((p) => (
            <section key={p.id} className="preview-part-block">
              <h4>Part {p.number}{p.part_number ? `: ${p.part_number}` : ''}
                <span className="muted small"> {p.defect_category || 'No category'}{p.quantity_rejected != null ? `, ${p.quantity_rejected} rejected` : ''}</span></h4>
              <p className="prewrap">{p.description}</p>
              <div className="preview-text">
                <section lang="hi"><h5 lang="en">Hindi</h5>{p.hindi_translation?.hindi_text ? <p className="prewrap hi">{p.hindi_translation.hindi_text}</p> : <p className="muted" lang="en">None yet.</p>}</section>
                <section lang="ta"><h5 lang="en">Tamil</h5>{p.translation?.tamil_text ? <p className="prewrap ta">{p.translation.tamil_text}</p> : <p className="muted" lang="en">None yet.</p>}</section>
              </div>
              <MediaStrip items={p.media} />
            </section>
          ))}
          {c.general_media?.length > 0 && <section className="preview-part-block"><h4>General photos and videos</h4><MediaStrip items={c.general_media} /></section>}
        </div>
      )}
    </Modal>
  )
}
