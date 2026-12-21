import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from 'react'
import { api, fmtSize, upload, uploadDirect } from '../api'
import Modal, { ConfirmDialog } from './Modal'
import { shrinkImage } from '../imageShrink'

export const DEFAULT_LIMITS = {
  max_image_mb: 10, max_video_mb: 150, max_images_per_part: 20, max_videos_per_part: 5, tv_video_max_hold_seconds: 180,
}
const IMAGE_EXT = ['jpg', 'jpeg', 'png', 'webp']
const VIDEO_EXT = ['mp4', 'webm']
const ACCEPT = '.jpg,.jpeg,.png,.webp,.mp4,.webm,image/jpeg,image/png,image/webp,video/mp4,video/webm'

const kindOf = (file) => {
  const ext = (file.name.split('.').pop() || '').toLowerCase()
  if (IMAGE_EXT.includes(ext) || ['image/jpeg', 'image/png', 'image/webp'].includes(file.type)) return 'image'
  if (VIDEO_EXT.includes(ext) || ['video/mp4', 'video/webm'].includes(file.type)) return 'video'
  return null
}
let counter = 0

export const CATEGORIES = {
  correct: { text: 'CORRECT', symbol: '✓', cls: 'is-correct', other: 'defective' },
  defective: { text: 'INCORRECT', symbol: '✕', cls: 'is-incorrect', other: 'correct' },
}
const markText = (label) => (label ? `${CATEGORIES[label].symbol} ${CATEGORIES[label].text}` : '')

/** Category of an older, unclassified file: CORRECT, INCORRECT or none. The file itself is never changed. */
function MarkSelect({ value, name, onChange, disabled }) {
  return (
    <select className="media-mark" value={value || ''} aria-label={`Category of ${name}`} disabled={disabled} onChange={(e) => onChange(e.target.value || null)}>
      <option value="">Unclassified</option>
      <option value="correct">✓ CORRECT</option>
      <option value="defective">✕ INCORRECT</option>
    </select>
  )
}

/**
 * Photos and videos of ONE defective part in ONE category (category 'correct' = CORRECT, 'defective' = INCORRECT).
 * Every file added here is sent with this part and this category; it never goes to another part.
 * Files can be chosen before the complaint exists: they are kept with a preview and sent when it is saved (flush).
 * Once the part exists each file uploads on its own with a progress bar, so one failure never affects the others.
 * upload={false}: no new files, only the existing ones (older unclassified or general media), which can be
 * classified or removed.
 */
const MediaManager = forwardRef(function MediaManager(
  { title = 'Photos and videos', hint, complaintId, partId = null, category = null, upload: canUpload = true, ready, items = [], limits, onDetail }, ref,
) {
  const cat = category ? CATEGORIES[category] : null
  const lim = limits || DEFAULT_LIMITS
  const [queue, setQueue] = useState([])
  const queueRef = useRef([])
  const target = useRef({ complaintId, partId })
  const pumping = useRef(null)
  const controllers = useRef({})
  const [notices, setNotices] = useState([])
  const [drag, setDrag] = useState(false)
  const [viewing, setViewing] = useState(null)
  const [removing, setRemoving] = useState(null)
  const [removeBusy, setRemoveBusy] = useState(false)
  const [removeError, setRemoveError] = useState('')
  const [marking, setMarking] = useState(null)
  const inputRef = useRef(null)
  const propsRef = useRef({})
  propsRef.current = { onDetail, direct: !!lim.direct_upload }

  useEffect(() => { if (complaintId != null) target.current = { complaintId, partId } }, [complaintId, partId])

  const commit = (next) => { queueRef.current = next; setQueue(next) }
  const patch = (id, p) => commit(queueRef.current.map((q) => (q.id === id ? { ...q, ...p } : q)))

  useEffect(() => () => {
    Object.values(controllers.current).forEach((c) => c.abort())
    queueRef.current.forEach((q) => URL.revokeObjectURL(q.preview))
  }, [])

  const run = async () => {
    const failed = []
    for (;;) {
      const next = queueRef.current.find((q) => q.status === 'waiting')
      if (!next) break
      const { complaintId: cid, partId: pid } = target.current
      const ctrl = new AbortController()
      controllers.current[next.id] = ctrl
      patch(next.id, { status: 'uploading', progress: 0, error: '' })
      if (next.kind === 'image' && !next.shrunk) {
        // a large phone photo is made smaller first (see imageShrink.js); kept for a retry
        const file = await shrinkImage(next.file)
        next.file = file
        next.shrunk = true
        patch(next.id, { file, shrunk: true })
      }
      const opts = { signal: ctrl.signal, onProgress: (p) => patch(next.id, { progress: p }) }
      try {
        let detail
        if (propsRef.current.direct && pid != null && next.label) {
          // Straight to the storage bucket (large videos would exceed the hosting request limit otherwise)
          detail = await uploadDirect(cid, { partId: pid, label: next.label, file: next.file }, opts)
        } else {
          const form = new FormData()
          if (pid != null) form.append('part_id', String(pid))
          if (next.label) form.append('label', next.label)
          form.append('files', next.file)
          detail = await upload(`/api/admin/complaints/${cid}/media`, form, opts)
        }
        URL.revokeObjectURL(next.preview)
        commit(queueRef.current.filter((q) => q.id !== next.id))
        propsRef.current.onDetail?.(detail)
      } catch (e) {
        if (e.code === 'cancelled') continue
        patch(next.id, { status: 'error', error: e.message })
        failed.push({ name: next.file.name, message: e.message })
      } finally {
        delete controllers.current[next.id]
      }
    }
    return failed
  }

  const pump = () => {
    if (!pumping.current) pumping.current = run().finally(() => { pumping.current = null })
    return pumping.current
  }

  useImperativeHandle(ref, () => ({
    /** Upload everything that is waiting to the (now saved) complaint / part. Resolves with the failures. */
    flush: async (cid, pid) => {
      target.current = { complaintId: cid, partId: pid }
      const failed = await pump()
      return failed
    },
    hasWaiting: () => queueRef.current.some((q) => q.status !== 'error'),
  }))

  const count = (kind) => items.filter((m) => m.media_type === kind).length
    + queueRef.current.filter((q) => q.kind === kind && q.status !== 'error').length

  const add = (fileList) => {
    const files = Array.from(fileList || [])
    if (!files.length) return
    const problems = []
    const accepted = []
    const counts = { image: count('image'), video: count('video') }
    for (const file of files) {
      const kind = kindOf(file)
      if (!kind) { problems.push(`"${file.name}" is not a supported file. Use JPG, PNG, WEBP, MP4 or WEBM.`); continue }
      const maxMb = kind === 'video' ? lim.max_video_mb : lim.max_image_mb
      if (file.size > maxMb * 1048576) { problems.push(`"${file.name}" is ${fmtSize(file.size)}, over the ${maxMb} MB limit for a ${kind === 'video' ? 'video' : 'photo'}.`); continue }
      if (file.size === 0) { problems.push(`"${file.name}" is empty.`); continue }
      const max = kind === 'video' ? lim.max_videos_per_part : lim.max_images_per_part
      if (counts[kind] + 1 > max) { problems.push(`"${file.name}" was not added: at most ${max} ${kind === 'video' ? 'videos' : 'photos'} here.`); continue }
      counts[kind] += 1
      accepted.push({ id: `q${++counter}`, file, kind, preview: URL.createObjectURL(file), label: category, status: 'waiting', progress: 0, error: '' })
    }
    setNotices(problems)
    if (accepted.length) {
      commit([...queueRef.current, ...accepted])
      if (ready) pump()
    }
    if (inputRef.current) inputRef.current.value = ''
  }

  const dropQueued = (q) => {
    controllers.current[q.id]?.abort()
    URL.revokeObjectURL(q.preview)
    commit(queueRef.current.filter((x) => x.id !== q.id))
  }
  const retry = (q) => { patch(q.id, { status: 'waiting', error: '', progress: 0 }); if (ready) pump() }

  const removeServer = async () => {
    setRemoveBusy(true); setRemoveError('')
    try {
      onDetail(await api(`/api/admin/media/${removing.id}`, { method: 'DELETE' }))
      setRemoving(null)
    } catch (e) { setRemoveError(e.message) } finally { setRemoveBusy(false) }
  }

  const setMark = async (m, label) => {
    setMarking(m.id)
    try { onDetail(await api(`/api/admin/media/${m.id}`, { method: 'PUT', json: { label } })) }
    catch (e) { setNotices([`The category of "${m.original_filename}" was not changed. ${e.message}`]) } finally { setMarking(null) }
  }

  const photos = items.filter((m) => m.media_type === 'image').length
  const videos = items.length - photos

  return (
    <div className={`media-mgr ${cat ? `media-cat ${cat.cls}` : ''}`}>
      <div className="media-head">
        <h4>{cat ? <><span className="media-cat-symbol" aria-hidden="true">{cat.symbol}</span>{title}</> : title}</h4>
        <span className="muted small">{photos} photo{photos === 1 ? '' : 's'}, {videos} video{videos === 1 ? '' : 's'}</span>
      </div>
      {hint && <p className="muted small media-hint">{hint}</p>}
      {canUpload && (
        <label className={`dropzone dropzone-sm ${drag ? 'is-drag' : ''}`}
          onDragOver={(e) => { e.preventDefault(); setDrag(true) }} onDragLeave={() => setDrag(false)}
          onDrop={(e) => { e.preventDefault(); setDrag(false); add(e.dataTransfer.files) }}>
          <input ref={inputRef} type="file" accept={ACCEPT} multiple className="sr-only" onChange={(e) => add(e.target.files)}
            aria-label={cat ? `Add ${cat.text} photos and videos` : 'Add photos and videos'} />
          <span className="dropzone-main">{cat ? `Drop ${cat.text} photos and videos here, or choose files` : 'Drop photos and videos here, or choose files'}</span>
          <span className="muted small">
            {ready ? 'Each file uploads as soon as you add it.' : 'They are uploaded when you save.'}
            {' '}JPG, PNG, WEBP up to {lim.max_image_mb} MB. MP4, WEBM up to {lim.max_video_mb} MB.
            Up to {lim.max_images_per_part} photos and {lim.max_videos_per_part} videos here.
            {' '}Videos must be H.264: set the phone camera to &lsquo;Most Compatible&rsquo; (iPhone) or turn off
            &lsquo;HEVC / High efficiency&rsquo; (Android). HEVC videos are refused because the factory TV cannot play them.
          </span>
        </label>
      )}
      {notices.length > 0 && (
        <div className="callout callout-reject" role="alert">
          <ul>{notices.map((n) => <li key={n}>{n}</li>)}</ul>
          <button className="link-btn" onClick={() => setNotices([])}>Dismiss</button>
        </div>
      )}

      {(items.length > 0 || queue.length > 0) && (
        <ul className="media-grid">
          {items.map((m) => (
            <li key={m.id} className="media-tile">
              <button className="media-thumb" onClick={() => setViewing(m)} aria-label={`View ${m.original_filename}`}>
                {m.media_type === 'image'
                  ? <img src={m.url} alt="" loading="lazy" />
                  : <video src={`${m.url}#t=0.5`} preload="metadata" muted playsInline />}
                {m.media_type === 'video' && <span className="media-play" aria-hidden="true">▶</span>}
                {m.label && <span className={`media-label is-${m.label}`}>{markText(m.label)}</span>}
              </button>
              <div className="media-meta" title={m.original_filename}>
                <span className="media-name">{m.original_filename}</span>
                <span className="muted small">{m.media_type === 'video' ? 'Video' : 'Photo'}, {fmtSize(m.size_bytes)}</span>
              </div>
              {cat
                ? <button className="link-btn small" disabled={marking === m.id} onClick={() => setMark(m, cat.other)}>
                    Move to {CATEGORIES[cat.other].text}
                  </button>
                : <MarkSelect value={m.label} name={m.original_filename} disabled={marking === m.id} onChange={(v) => setMark(m, v)} />}
              <button className="link-btn danger small" onClick={() => { setRemoveError(''); setRemoving(m) }}>Remove</button>
            </li>
          ))}
          {queue.map((q) => (
            <li key={q.id} className={`media-tile is-queued is-${q.status}`}>
              <div className="media-thumb">
                {q.kind === 'image' ? <img src={q.preview} alt="" /> : <video src={q.preview} preload="metadata" muted playsInline />}
                {q.kind === 'video' && <span className="media-play" aria-hidden="true">▶</span>}
                {q.label && <span className={`media-label is-${q.label}`}>{markText(q.label)}</span>}
              </div>
              <div className="media-meta" title={q.file.name}>
                <span className="media-name">{q.file.name}</span>
                <span className="muted small">{q.kind === 'video' ? 'Video' : 'Photo'}, {fmtSize(q.file.size)}</span>
              </div>
              {q.status === 'uploading' && (
                <div className="media-progress" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(q.progress * 100)}>
                  <span style={{ width: `${Math.round(q.progress * 100)}%` }} />
                  <em>{q.progress >= 1 ? 'Processing…' : `${Math.round(q.progress * 100)}%`}</em>
                </div>
              )}
              {q.status === 'waiting' && <span className="muted small">{ready ? 'Waiting to upload…' : 'Uploads when saved'}</span>}
              {q.status === 'error' && <span className="field-error small" role="alert">{q.error}</span>}
              <span className="media-actions">
                {q.status === 'error' && ready && <button className="link-btn small" onClick={() => retry(q)}>Retry</button>}
                <button className="link-btn danger small" onClick={() => dropQueued(q)}>{q.status === 'uploading' ? 'Cancel' : 'Remove'}</button>
              </span>
            </li>
          ))}
        </ul>
      )}

      <Modal open={!!viewing} onClose={() => setViewing(null)} title={viewing?.original_filename || ''} size="xl">
        {viewing && (
          <div className="lightbox">
            {viewing.media_type === 'image'
              ? <img className="lightbox-media" src={viewing.url} alt={viewing.original_filename} />
              : <video className="lightbox-media" src={viewing.url} controls autoPlay muted playsInline />}
          </div>
        )}
      </Modal>
      <ConfirmDialog open={!!removing} title={`Remove ${removing?.media_type === 'video' ? 'video' : 'photo'}?`} danger busy={removeBusy}
        message={<>This removes “{removing?.original_filename}” only. Other photos and videos stay.{removeError && <span className="field-error"> {removeError}</span>}</>}
        confirmLabel="Remove" onConfirm={removeServer} onCancel={() => setRemoving(null)} />
    </div>
  )
})

export default MediaManager
