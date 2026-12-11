import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { FittedImage } from '../components/PhotoMark'
import { recall, remember, useCycle, useTv } from './tv'

/**
 * Photos and videos of one part (or of the whole complaint) inside the complaint slide.
 * compare (default): every file at once in a grid, correct photos first, then incorrect, then unmarked, so workers can
 * compare them side by side. Otherwise (or with only one photo and nothing else) the sequential gallery is used.
 */
export default function Gallery({ compare = true, ...props }) {
  const photos = props.items.filter((m) => m.media_type === 'image').length
  if (compare && photos >= 1 && props.items.length >= 2) return <CompareGallery {...props} />
  return <SequenceGallery {...props} />
}

const ORDER = { correct: 0, defective: 1 }
const rank = (m) => (m.media_type === 'video' ? 3 : ORDER[m.label] ?? 2)
const PHOTO_ASPECT = 4 / 3 // typical camera photo; only used to choose the number of columns

/** Columns that give each tile the largest picture in a w x h area (at least 2 columns when there are 2+ files). */
function bestColumns(n, w, h, ribbon) {
  let best = Math.min(2, n), area = -1
  for (let cols = Math.min(2, n); cols <= n; cols++) {
    const rows = Math.ceil(n / cols)
    const tw = w / cols, th = h / rows - ribbon
    if (th <= 0) continue
    const pw = Math.min(tw, th * PHOTO_ASPECT)
    const a = pw * (pw / PHOTO_ASPECT)
    if (a > area + 1) { area = a; best = cols }
  }
  return best
}

const MARK = {
  correct: { cls: 'is-correct', symbol: '✓', text: 'CORRECT' },
  defective: { cls: 'is-incorrect', symbol: '✕', text: 'INCORRECT' },
}

/** All files of the block side by side. Nothing moves by itself; a worker can tap a photo to see it large. */
function CompareGallery({ id, items, title }) {
  const { touch } = useTv()
  const sorted = [...items].sort((a, b) => rank(a) - rank(b))
  const area = useRef(null)
  const [box, setBox] = useState({ w: 0, h: 0 })
  const [zoom, setZoom] = useState(null) // index into sorted

  useLayoutEffect(() => {
    const el = area.current
    if (!el) return
    const update = () => setBox({ w: el.clientWidth, h: el.clientHeight })
    update()
    const ro = new ResizeObserver(update)
    ro.observe(el)
    return () => ro.disconnect()
  }, [])
  useEffect(() => { setZoom(null) }, [id])

  const n = sorted.length
  const small = box.h > 0 && box.h / Math.ceil(n / 2) < 260 // short tiles get a smaller ribbon
  const ribbon = small ? 40 : 58
  const cols = box.w ? bestColumns(n, box.w, box.h, ribbon) : Math.min(2, n)
  const rows = Math.ceil(n / cols)
  const photos = sorted.filter((m) => m.media_type === 'image').length
  const videos = n - photos
  const zoomed = zoom != null ? sorted[zoom] : null

  return (
    <section className="tv-gallery is-compare" aria-label={title} onWheel={touch}>
      <div className="tv-gallery-bar">
        <span className="tv-gallery-title">{title}</span>
        <span className="tv-gallery-kind">
          {[photos && `${photos} PHOTO${photos > 1 ? 'S' : ''}`, videos && `${videos} VIDEO${videos > 1 ? 'S' : ''}`].filter(Boolean).join(' · ')}
        </span>
      </div>
      <div className={`tv-compare ${small ? 'is-small' : ''}`} ref={area}
        style={{ gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))`, gridTemplateRows: `repeat(${rows}, minmax(0, 1fr))` }}>
        {sorted.map((m, k) => <CompareTile key={m.id} item={m} n={k + 1}
          onOpen={m.media_type === 'image' ? () => { touch(); setZoom(k) } : undefined} />)}
        {zoomed && (
          <div className="tv-compare-zoom fade-in" role="dialog" aria-label="Photo shown large" onClick={() => { touch(); setZoom(null) }}>
            <CompareTile item={zoomed} n={zoom + 1} large />
            <button type="button" className="tv-compare-close" aria-label="Close the large photo">✕ CLOSE</button>
          </div>
        )}
      </div>
    </section>
  )
}

function CompareTile({ item, n, onOpen, large = false }) {
  const video = item.media_type === 'video'
  const mark = !video && MARK[item.label]
  const Tag = onOpen ? 'button' : 'div'
  return (
    <Tag {...(onOpen ? { type: 'button', onClick: onOpen, 'aria-label': `Show photo ${n} large` } : {})}
      className={`tv-tile ${mark ? mark.cls : video ? 'is-video' : 'is-plain'} ${large ? 'is-large' : ''}`}>
      <span className="tv-tile-ribbon">
        {mark
          ? <><span className="tv-tile-symbol" aria-hidden="true">{mark.symbol}</span>{mark.text}</>
          : video ? '▶ VIDEO' : `PHOTO ${n}`}
      </span>
      <span className="tv-tile-media">
        {video
          ? <TvVideo item={item} single onBusy={() => {}} onDone={() => {}} />
          : <img src={item.url} alt={`${mark ? mark.text.toLowerCase() + ' part: ' : ''}${item.original_filename}`} draggable="false" />}
      </span>
    </Tag>
  )
}

/** One large file plus a strip with every file. It moves by itself; a worker can pick any file. */
function SequenceGallery({ id, items, title, side = false, pick, onShow }) {
  const { touch } = useTv()
  const [busy, setBusy] = useState(false) // the shown video is playing by itself
  const hasVideo = items.some((m) => m.media_type === 'video')
  const [i, setI] = useCycle(`g-${id}`, items.length, { min: 3.5, max: 6, wait: busy, resume: hasVideo })
  const strip = useRef(null)
  const item = items[i]
  const many = items.length > 1
  const show = (n) => { touch(); setBusy(false); setI((n + items.length) % items.length) }

  // The parent asks for a file (a worker tapped a part card).
  const handled = useRef(pick) // a request made before this gallery appeared is not for it
  useEffect(() => { if (pick && pick !== handled.current) { handled.current = pick; show(pick.index) } }, [pick]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { onShow?.(item) }, [item?.id]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const el = strip.current
    const thumb = el?.children[i]
    if (thumb) { // only the strip scrolls, never the page
      el.scrollTop = thumb.offsetTop - (el.clientHeight - thumb.offsetHeight) / 2
      el.scrollLeft = thumb.offsetLeft - (el.clientWidth - thumb.offsetWidth) / 2
    }
    const next = items[(i + 1) % items.length]
    if (many && next.media_type === 'image') new Image().src = next.url
  }, [i, items.length]) // eslint-disable-line react-hooks/exhaustive-deps

  if (!item) return null
  const video = item.media_type === 'video'
  return (
    <section className={`tv-gallery ${side && many ? 'is-side' : ''}`} aria-label={title} onWheel={touch}>
      <div className="tv-gallery-bar">
        <span className="tv-gallery-title">{item.owner || title}</span>
        <span className={`tv-gallery-kind ${video ? 'is-video' : ''}`}>{video ? '▶ VIDEO' : 'PHOTO'}{many ? ` ${i + 1} / ${items.length}` : ''}</span>
      </div>
      <div className="tv-gallery-main">
        {video
          ? <TvVideo key={item.id} item={item} single={!many} onBusy={setBusy} onDone={() => { setBusy(false); setI((i + 1) % items.length) }} />
          : <div key={item.id} className="tv-photo fade-in">
              {item.label ? <FittedImage src={item.url} alt={item.original_filename} kind={item.label} badgeSize="auto" /> : <img src={item.url} alt={item.original_filename} draggable="false" />}
            </div>}
      </div>
      {many && (
        <div className="tv-strip">
          <button type="button" className="tv-strip-nav" onClick={() => show(i - 1)} aria-label="Previous photo or video">‹</button>
          <div className="tv-strip-list" ref={strip} onPointerDown={touch}>
            {items.map((m, n) => (
              <button type="button" key={m.id} className={`tv-thumb ${n === i ? 'is-on' : ''}`} onClick={() => show(n)}
                aria-label={`${m.owner ? m.owner + ', ' : ''}${m.media_type === 'video' ? 'video' : 'photo'} ${n + 1} of ${items.length}`} aria-current={n === i}>
                {m.media_type === 'video' ? <span className="tv-thumb-video">▶</span> : <img src={m.url} alt="" draggable="false" />}
                {m.tag && <span className="tv-thumb-tag">{m.tag}</span>}
                {m.label && <span className={`tv-thumb-mark is-${m.label}`}>{m.label === 'correct' ? '✓' : '✕'}</span>}
              </button>
            ))}
          </div>
          <button type="button" className="tv-strip-nav" onClick={() => show(i + 1)} aria-label="Next photo or video">›</button>
        </div>
      )}
    </section>
  )
}

/**
 * A video with its own controls. It starts by itself (muted) when no other video is doing so and nobody is using the
 * screen. When a worker plays it, the complaint waits until it stops.
 */
function TvVideo({ item, single, onBusy, onDone }) {
  const { held, engage, release, touch, slot } = useTv()
  const ref = useRef(null)
  const heldRef = useRef(held)
  heldRef.current = held
  const [failed, setFailed] = useState(false)
  const key = `v-${item.id}`
  const freeSlot = () => { if (slot.current === item.id) slot.current = null }

  useEffect(() => {
    const v = ref.current
    v.muted = true
    const seek = () => { v.currentTime = Math.min(recall(key) || 0.05, Math.max(0, (v.duration || 0) - 1)) }
    if (v.readyState >= 1) seek()
    else v.addEventListener('loadedmetadata', seek, { once: true })
    if (!heldRef.current && slot.current == null) {
      slot.current = item.id
      Promise.resolve(v.play()).then(() => { if (slot.current === item.id) onBusy(true) }).catch(freeSlot)
    }
    return () => {
      v.removeEventListener('loadedmetadata', seek)
      remember(key, v.ended ? 0 : v.currentTime)
      freeSlot()
      release(item.id)
      v.pause()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [item.id])

  // A worker used the controls: wait for the video while it plays.
  const used = () => {
    touch()
    setTimeout(() => { const v = ref.current; if (v) (v.paused ? release : engage)(item.id) }, 300)
  }
  return (
    <div className="tv-video" onPointerDownCapture={used} onKeyDownCapture={used}>
      <video ref={ref} src={item.url} controls playsInline preload="metadata"
        onPlay={() => { if (heldRef.current) engage(item.id) }}
        onPause={(e) => { if (!e.currentTarget.ended) { release(item.id); freeSlot(); onBusy(false) } }}
        onEnded={(e) => {
          release(item.id)
          if (heldRef.current) { freeSlot(); onBusy(false); return }
          if (single) e.currentTarget.play().catch(() => {})
          else { freeSlot(); onDone() }
        }}
        onError={() => { setFailed(true); freeSlot(); release(item.id); onBusy(false) }} />
      {failed && <p className="tv-video-failed">This screen cannot play “{item.original_filename}”.</p>}
    </div>
  )
}
