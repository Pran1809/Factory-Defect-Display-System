import { useRef, useState } from 'react'
import { api } from '../api'
import Modal, { ConfirmDialog } from './Modal'
import { FittedImage, PhotoBadge } from './PhotoMark'
import { useToast } from './Toast'

const TYPES = ['image/jpeg', 'image/png', 'image/webp']
const MAX_MB = 10

const COPY = {
  correct: { title: 'CORRECT PART', hint: 'Photographs of an acceptable part, for workers to compare against.' },
  defective: { title: 'DEFECTIVE PART', hint: 'Photographs of the rejected part. Show the defect clearly.' },
}

/** One independent upload area per classification, so correct and defective photos can never mix. */
export default function PhotoZone({ kind, complaintId, photos, onChange, disabled }) {
  const toast = useToast()
  const inputRef = useRef(null)
  const replaceRef = useRef(null)
  const [busy, setBusy] = useState(false)
  const [drag, setDrag] = useState(false)
  const [error, setError] = useState('')
  const [viewing, setViewing] = useState(null)
  const [replacing, setReplacing] = useState(null)
  const [removing, setRemoving] = useState(null)
  const copy = COPY[kind]

  const check = (files) => {
    for (const f of files) {
      if (!TYPES.includes(f.type)) return `"${f.name}" is not a JPEG, PNG or WEBP image.`
      if (f.size > MAX_MB * 1024 * 1024) return `"${f.name}" is larger than ${MAX_MB} MB.`
    }
    return ''
  }

  const upload = async (fileList) => {
    const files = Array.from(fileList || [])
    if (!files.length || disabled) return
    const problem = check(files)
    if (problem) { setError(problem); return }
    setError('')
    setBusy(true)
    const form = new FormData()
    form.append('classification', kind)
    files.forEach((f) => form.append('files', f))
    try {
      const detail = await api(`/api/admin/complaints/${complaintId}/photos`, { method: 'POST', form, timeout: 120000 })
      onChange(detail)
      toast(`${files.length} ${kind} photograph${files.length > 1 ? 's' : ''} added`)
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy(false)
      if (inputRef.current) inputRef.current.value = ''
    }
  }

  const replace = async (file) => {
    if (!file || !replacing) return
    const problem = check([file])
    if (problem) { setError(problem); return }
    setBusy(true)
    const form = new FormData()
    form.append('file', file)
    try {
      onChange(await api(`/api/admin/photos/${replacing.id}`, { method: 'PUT', form, timeout: 120000 }))
      toast('Photograph replaced')
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy(false)
      setReplacing(null)
      if (replaceRef.current) replaceRef.current.value = ''
    }
  }

  const remove = async () => {
    setBusy(true)
    try {
      const detail = await api(`/api/admin/photos/${removing.id}`, { method: 'DELETE' })
      onChange(detail)
      toast(detail.notice ? 'Photograph removed. The complaint was taken off the display.' : 'Photograph removed', detail.notice ? 'warn' : 'ok')
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy(false)
      setRemoving(null)
    }
  }

  return (
    <section className={`photo-zone zone-${kind}`} aria-labelledby={`zone-${kind}-title`}>
      <header className="zone-head">
        <PhotoBadge kind={kind} size="sm" label={false} />
        <div>
          <h3 id={`zone-${kind}-title`}>{copy.title}</h3>
          <p className="muted small">{copy.hint}</p>
        </div>
        <span className="zone-count">{photos.length}</span>
      </header>

      {disabled ? (
        <div className="dropzone is-disabled">Save the complaint details first, then add photographs.</div>
      ) : (
        <label
          className={`dropzone ${drag ? 'is-drag' : ''} ${busy ? 'is-busy' : ''}`}
          onDragOver={(e) => { e.preventDefault(); setDrag(true) }}
          onDragLeave={() => setDrag(false)}
          onDrop={(e) => { e.preventDefault(); setDrag(false); upload(e.dataTransfer.files) }}
        >
          <input ref={inputRef} type="file" accept={TYPES.join(',')} multiple className="sr-only"
            onChange={(e) => upload(e.target.files)} disabled={busy} />
          <span className="dropzone-main">{busy ? 'Uploading…' : 'Drop photographs here or choose files'}</span>
          <span className="muted small">JPEG, PNG or WEBP, up to {MAX_MB} MB each</span>
        </label>
      )}

      {error && <p className="field-error" role="alert">{error}</p>}

      {photos.length > 0 && (
        <ul className="thumbs">
          {photos.map((p) => (
            <li key={p.id} className={`thumb thumb-${kind}`}>
              <button className="thumb-img" onClick={() => setViewing(p)} aria-label={`View ${p.original_filename}`}>
                <img src={p.url} alt="" loading="lazy" />
                <PhotoBadge kind={kind} size="sm" label={false} />
              </button>
              <div className="thumb-actions">
                <button className="link-btn" onClick={() => { setReplacing(p); replaceRef.current?.click() }} disabled={busy}>Replace</button>
                <button className="link-btn danger" onClick={() => setRemoving(p)} disabled={busy}>Remove</button>
              </div>
            </li>
          ))}
        </ul>
      )}
      <input ref={replaceRef} type="file" accept={TYPES.join(',')} className="sr-only" tabIndex={-1}
        onChange={(e) => replace(e.target.files?.[0])} />

      <Modal open={!!viewing} onClose={() => setViewing(null)} title={viewing?.original_filename || ''} size="xl">
        {viewing && <div className="lightbox"><FittedImage src={viewing.url} alt={viewing.original_filename} kind={kind} badgeSize="lg" /></div>}
      </Modal>
      <ConfirmDialog open={!!removing} title="Remove photograph?" danger busy={busy}
        message={`This removes "${removing?.original_filename}" from the ${kind} photographs.`}
        confirmLabel="Remove" onConfirm={remove} onCancel={() => setRemoving(null)} />
    </section>
  )
}
