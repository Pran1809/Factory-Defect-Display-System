import { fmtSize } from '../api'

/** Small read-only row of photo and video thumbnails. */
export function MediaStrip({ items = [] }) {
  if (!items.length) return <p className="muted small">No photos or videos.</p>
  return (
    <ul className="media-grid media-strip">
      {items.map((m) => (
        <li key={m.id} className="media-tile">
          <a className="media-thumb" href={m.url} target="_blank" rel="noreferrer" aria-label={`Open ${m.original_filename}`}>
            {m.media_type === 'image' ? <img src={m.url} alt="" loading="lazy" /> : <video src={`${m.url}#t=0.5`} preload="metadata" muted playsInline />}
            {m.media_type === 'video' && <span className="media-play" aria-hidden="true">▶</span>}
            {m.label && <span className={`media-label is-${m.label}`}>{m.label === 'correct' ? '✓ Correct' : '✕ Defective'}</span>}
          </a>
          <div className="media-meta"><span className="media-name">{m.original_filename}</span><span className="muted small">{fmtSize(m.size_bytes)}</span></div>
        </li>
      ))}
    </ul>
  )
}
