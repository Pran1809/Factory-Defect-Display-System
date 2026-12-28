import { useLayoutEffect, useRef, useState } from 'react'

// The ✓ / ✕ marker is a UI overlay only; the stored photograph is never modified.
export function PhotoBadge({ kind, size = 'md', label = true, style }) {
  const correct = kind === 'correct'
  return (
    <span className={`photo-badge ${correct ? 'is-pass' : 'is-reject'} badge-${size}`} role="img" style={style}
      aria-label={correct ? 'Correct part' : 'Defective part'}>
      <span className="photo-badge-symbol" aria-hidden="true">{correct ? '✓' : '✕'}</span>
      {label && <span className="photo-badge-text">{correct ? 'CORRECT' : 'INCORRECT'}</span>}
    </span>
  )
}

/**
 * Shows an image fully (object-fit: contain) and pins the badge to the bottom-left corner
 * of the visible picture itself, not the empty letterbox around it.
 */
export function FittedImage({ src, alt, kind, badgeSize = 'md', label = true, className = '', onLoad, onError }) {
  const boxRef = useRef(null)
  const [natural, setNatural] = useState(null)
  const [box, setBox] = useState(null)

  useLayoutEffect(() => {
    const el = boxRef.current
    if (!el) return
    const update = () => setBox({ w: el.clientWidth, h: el.clientHeight })
    update()
    const ro = new ResizeObserver(update)
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  let size = null
  if (natural && box && box.w && box.h) {
    const scale = Math.min(box.w / natural.w, box.h / natural.h)
    size = { width: Math.floor(natural.w * scale), height: Math.floor(natural.h * scale) }
  }
  // 'auto' badges scale with the visible picture so they never overflow it or hide too much of it
  let badgeStyle, showLabel = label
  if (badgeSize === 'auto' && size) {
    const fs = Math.max(11, Math.min(26, Math.min(size.width, size.height) * 0.08))
    badgeStyle = { fontSize: fs, left: fs * 0.6, bottom: fs * 0.6 }
    showLabel = label && size.width > fs * 10
  }

  return (
    <div ref={boxRef} className={`fitted ${className}`}>
      <div className={`fitted-frame frame-${kind}`} style={size || { width: '100%', height: '100%', visibility: natural ? 'visible' : 'hidden' }}>
        <img src={src} alt={alt} draggable="false"
          onLoad={(e) => { setNatural({ w: e.currentTarget.naturalWidth, h: e.currentTarget.naturalHeight }); onLoad?.() }} onError={onError} />
        {natural && <PhotoBadge kind={kind} size={badgeSize} label={showLabel} style={badgeStyle} />}
      </div>
    </div>
  )
}
