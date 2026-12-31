import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { FittedImage } from '../components/PhotoMark'
import { SLIDE_SECONDS, recall, remember, useCycle, useTv } from './tv'
import { count, event } from './diagnostics'
import { videoFailed, videoOk } from './recovery'

/**
 * Photos and videos of ONE defective part (or of the whole complaint) inside the complaint slide.
 *   split (default when the files have categories): two columns, every CORRECT file on the left and every INCORRECT
 *     file on the right, nothing moves by itself. Older unclassified files get a third column.
 *   compare (older media without categories): every file at once in one grid.
 *   sequence (compare={false}, or a single unclassified photo): one large file plus a strip.
 * Only the items passed in are shown: a gallery never shows another part's files.
 */
export default function Gallery({ compare = true, ...props }) {
  const { items } = props
  if (compare && items.some((m) => m.label === 'correct' || m.label === 'defective')) return <SplitGallery {...props} />
  const photos = items.filter((m) => m.media_type === 'image').length
  if (compare && photos >= 1 && items.length >= 2) return <CompareGallery {...props} />
  return <SequenceGallery {...props} />
}

const PHOTO_ASPECT = 4 / 3 // typical camera photo; only used to choose the number of columns
const MARK = {
  correct: { cls: 'is-correct', symbol: '✓', text: 'CORRECT' },
  defective: { cls: 'is-incorrect', symbol: '✕', text: 'INCORRECT' },
}
/** A photo that did not load is asked for once more at a new address: the server then signs a fresh link. */
export function withRetry(url, tag) {
  return `${url}${url.includes('?') ? '&' : '?'}retry=${tag}`
}
function retryPhotoOnce(e) {
  const img = e.currentTarget
  if (img.dataset.retried) return
  img.dataset.retried = '1'
  count('photoRetry')
  img.src = withRetry(img.getAttribute('src'), Date.now().toString(36))
}

const counts = (list) => {
  const photos = list.filter((m) => m.media_type === 'image').length
  const videos = list.length - photos
  return [photos && `${photos} PHOTO${photos > 1 ? 'S' : ''}`, videos && `${videos} VIDEO${videos > 1 ? 'S' : ''}`].filter(Boolean).join(' · ')
}

function useBox() {
  const ref = useRef(null)
  const [box, setBox] = useState({ w: 0, h: 0 })
  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    const update = () => setBox({ w: el.clientWidth, h: el.clientHeight })
    update()
    const ro = new ResizeObserver(update)
    ro.observe(el)
    return () => ro.disconnect()
  }, [])
  return [ref, box]
}

/** Columns that give each tile the largest picture in a w x h area. */
function bestColumns(n, w, h, ribbon, minCols) {
  const first = Math.min(minCols, n)
  let best = first, area = -1
  for (let cols = first; cols <= n; cols++) {
    const rows = Math.ceil(n / cols)
    const tw = w / cols, th = h / rows - ribbon
    if (th <= 0) continue
    const pw = Math.min(tw, th * PHOTO_ASPECT)
    const a = pw * (pw / PHOTO_ASPECT)
    if (a > area + 1) { area = a; best = cols }
  }
  return best
}

/** All files of a list in one grid, as large as the space allows. bare: no ribbon per tile (the column has one). */
function TileGrid({ items, minCols, bare = false, onOpen, className = '' }) {
  const [ref, box] = useBox()
  const n = items.length
  const small = box.h > 0 && box.h / Math.ceil(n / Math.max(1, minCols)) < 260 // short tiles get a smaller ribbon
  const ribbon = bare ? 0 : small ? 40 : 58
  const cols = box.w ? bestColumns(n, box.w, box.h, ribbon, minCols) : Math.min(minCols, n)
  const rows = Math.ceil(n / cols)
  return (
    <div className={`tv-compare ${small ? 'is-small' : ''} ${className}`} ref={ref}
      style={{ gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))`, gridTemplateRows: `repeat(${rows}, minmax(0, 1fr))` }}>
      {items.map((m, k) => <CompareTile key={m.id} item={m} n={k + 1} bare={bare}
        onOpen={m.media_type === 'image' ? () => onOpen(m, k) : undefined} />)}
    </div>
  )
}

/** A tapped photo shown over the whole gallery; tap again to close. */
function Zoom({ item, n, onClose }) {
  return (
    <div className="tv-compare-zoom fade-in" role="dialog" aria-label="Photo shown large" onClick={onClose}>
      <CompareTile item={item} n={n} large />
      <button type="button" className="tv-compare-close" aria-label="Close the large photo">✕ CLOSE</button>
    </div>
  )
}

/**
 * The files of ONE part in two columns: CORRECT on the left, INCORRECT on the right (each with all its photos and
 * videos), plus a third column for older unclassified files when there are any.
 */
function SplitGallery({ id, items, title }) {
  const { touch } = useTv()
  const [zoom, setZoom] = useState(null)
  useEffect(() => { setZoom(null) }, [id])
  const columns = [
    ['correct', items.filter((m) => m.label === 'correct')],
    ['defective', items.filter((m) => m.label === 'defective')],
  ]
  const other = items.filter((m) => m.label !== 'correct' && m.label !== 'defective')
  if (other.length) columns.push(['other', other])
  const open = (m, k) => { touch(); setZoom({ item: m, n: k + 1 }) }
  return (
    <section className="tv-gallery is-compare is-split" aria-label={title} onWheel={touch}>
      <div className="tv-gallery-bar">
        <span className="tv-gallery-title">{title}</span>
        <span className="tv-gallery-kind">{counts(items)}</span>
      </div>
      <div className="tv-split" style={{ gridTemplateColumns: `repeat(${columns.length}, minmax(0, 1fr))` }}>
        {columns.map(([key, list]) => {
          const mark = MARK[key]
          return (
            <div key={key} className={`tv-split-col ${mark ? mark.cls : 'is-plain'}`} data-category={key}>
              <div className="tv-split-head">
                {mark ? <><span className="tv-tile-symbol" aria-hidden="true">{mark.symbol}</span>{mark.text}</> : 'UNCLASSIFIED'}
                {list.length > 0 && <span className="tv-split-count">{counts(list)}</span>}
              </div>
              {list.length
                ? <TileGrid items={list} minCols={1} bare onOpen={open} />
                : <div className="tv-split-empty">No {mark ? mark.text : ''} photos or videos for this part</div>}
            </div>
          )
        })}
        {zoom && <Zoom item={zoom.item} n={zoom.n} onClose={() => { touch(); setZoom(null) }} />}
      </div>
    </section>
  )
}

/** Older files without categories: all side by side in one grid. A worker can tap a photo to see it large. */
function CompareGallery({ id, items, title }) {
  const { touch } = useTv()
  const [zoom, setZoom] = useState(null)
  useEffect(() => { setZoom(null) }, [id])
  const sorted = [...items].sort((a, b) => (a.media_type === 'video') - (b.media_type === 'video'))
  return (
    <section className="tv-gallery is-compare" aria-label={title} onWheel={touch}>
      <div className="tv-gallery-bar">
        <span className="tv-gallery-title">{title}</span>
        <span className="tv-gallery-kind">{counts(items)}</span>
      </div>
      <div className="tv-split" style={{ gridTemplateColumns: 'minmax(0, 1fr)' }}>
        <TileGrid items={sorted} minCols={2} onOpen={(m, k) => { touch(); setZoom({ item: m, n: k + 1 }) }} />
        {zoom && <Zoom item={zoom.item} n={zoom.n} onClose={() => { touch(); setZoom(null) }} />}
      </div>
    </section>
  )
}

function CompareTile({ item, n, onOpen, large = false, bare = false }) {
  const video = item.media_type === 'video'
  const mark = MARK[item.label]
  const Tag = onOpen ? 'button' : 'div'
  return (
    <Tag {...(onOpen ? { type: 'button', onClick: onOpen, 'aria-label': `Show photo ${n} large` } : {})}
      className={`tv-tile ${mark ? mark.cls : video ? 'is-video' : 'is-plain'} ${large ? 'is-large' : ''} ${bare ? 'is-bare' : ''}`}
      data-media={item.id}>
      {!bare && (
        <span className="tv-tile-ribbon">
          {mark
            ? <><span className="tv-tile-symbol" aria-hidden="true">{mark.symbol}</span>{mark.text}{video ? ' · VIDEO' : ''}</>
            : video ? '▶ VIDEO' : `PHOTO ${n}`}
        </span>
      )}
      <span className="tv-tile-media">
        {video
          ? <TvVideo item={item} single onBusy={() => {}} onDone={() => {}} />
          : <img src={item.url} alt={`${mark ? mark.text.toLowerCase() + ' part: ' : ''}${item.original_filename}`} draggable="false" onError={retryPhotoOnce} />}
        {bare && video && <span className="tv-tile-tag">▶ VIDEO</span>}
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
              {item.label ? <FittedImage src={item.url} alt={item.original_filename} kind={item.label} badgeSize="auto" onError={retryPhotoOnce} /> : <img src={item.url} alt={item.original_filename} draggable="false" onError={retryPhotoOnce} />}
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
 * Stops a video AND frees what the browser keeps for it (download buffer, decoder). Only pausing leaves all of that in
 * memory until the browser gets round to it; on a TV stick with little memory, hours of slides then fill it up and the
 * system closes the browser. Without its address the element holds nothing; load() makes the browser drop it now.
 * Only done while the element still shows this file (a re-used element may already have the next one).
 */
export function unloadVideo(v, url) {
  if (!v) return
  try { v.pause() } catch { /* already gone */ }
  if (v.getAttribute('src') !== url) return
  v.removeAttribute('src')
  try { v.load() } catch { /* nothing loaded */ }
}

// A TV browser can pause or freeze a video on its own after running for a while. The player is looked at every
// CHECK_MS; if a video that should be running has not moved, it is asked to play again, and then replaced (at a new
// address, so the server signs a fresh link). When the last replacement does not move either, the video gives up
// for this showing: the screen says so and recovery.js is told (several in a row lead to a fresh page load).
const CHECK_MS = 2000
const PLAY_AGAIN_AFTER = 2  // checks without movement (4 s)
const NEW_PLAYER_AFTER = 5  // checks without movement (10 s)
const MAX_NEW_PLAYERS = 2   // per showing, so a file that really cannot play is not reloaded for ever
const GIVE_UP_AFTER = 8     // checks without movement of the last replacement (16 s)
const PLAYED_OK_AFTER = 3   // seconds of real playback that count as "this video works"
// ?onedecoder=0 restores the earlier behaviour. Otherwise only ONE video uses the decoder: a video that does not
// start by itself loads nothing until a worker plays it (its tile stays black, with the same controls and label),
// and a video that starts playing pauses any other playing video.
const ONE_DECODER = new URLSearchParams(location.search).get('onedecoder') !== '0'

function pauseOtherVideos(v) {
  if (!ONE_DECODER) return
  document.querySelectorAll('video').forEach((o) => { if (o !== v && !o.paused) { try { o.pause() } catch { /* gone */ } } })
}

/**
 * A video with its own controls. It starts by itself (muted) when no other video is doing so and nobody is using the
 * screen, and repeats without stopping when it is the only file of its tile. When a worker plays it, the complaint
 * waits until it stops.
 */
function TvVideo({ item, single, onBusy, onDone }) {
  const { held, engage, release, touch, slot } = useTv()
  const ref = useRef(null)
  const heldRef = useRef(held)
  heldRef.current = held
  const [failed, setFailed] = useState(false)
  const [take, setTake] = useState(0) // a new number gives a completely new <video> element
  const gaveUp = useRef(false) // this showing has given up (once; the watch stops too)
  const mounted = useRef(Date.now().toString(36))
  const key = `v-${item.id}`
  const freeSlot = () => { if (slot.current === item.id) slot.current = null }
  // A replacement player asks at a new address, so the browser cannot answer from memory with the link that just
  // failed: the server hands out a fresh one. The first player keeps the normal address (and the browser's cache).
  const src = take ? withRetry(item.url, `${mounted.current}-${take}`) : item.url

  useEffect(() => {
    const v = ref.current
    v.muted = true
    let replaced = false
    const byItself = !heldRef.current && slot.current == null // this one should keep running
    if (ONE_DECODER && byItself) v.preload = 'metadata' // the others stay at 'none' and load nothing yet
    const seek = () => {
      // A short clip starts from its beginning every time: it fits in the slide anyway, and jumping into the middle
      // of a file is where weak TV players stick. Only a long video continues where it stopped.
      const at = v.duration > SLIDE_SECONDS ? recall(key) : 0
      if (at) v.currentTime = Math.min(at, v.duration - 1)
      else if (v.paused && (!ONE_DECODER || byItself)) v.currentTime = 0.05 // show a picture, not a black box
    }
    if (v.readyState >= 1) seek()
    else v.addEventListener('loadedmetadata', seek, { once: true })

    const play = () => {
      if (slot.current == null) slot.current = item.id
      Promise.resolve(v.play()).then(() => { if (slot.current === item.id) onBusy(true) }).catch(freeSlot)
    }
    if (byItself) play()

    let last = -1, lastDrawn = -1, still = 0, okSent = false
    const watch = byItself && setInterval(() => {
      if (gaveUp.current) { clearInterval(watch); return }
      if (heldRef.current || document.hidden || v.ended) { still = 0; return } // a worker is in charge
      // Running means the time moves AND pictures are decoded: a TV can count the seconds with a black picture.
      const drawn = v.getVideoPlaybackQuality?.().totalVideoFrames
      const moving = v.currentTime !== last && (drawn === undefined || drawn !== lastDrawn)
      last = v.currentTime
      lastDrawn = drawn
      if (moving) {
        still = 0
        if (!okSent && v.currentTime >= PLAYED_OK_AFTER) { okSent = true; videoOk() }
        return
      }
      still += 1
      count('videoStillSec', CHECK_MS / 1000)
      if (still === PLAY_AGAIN_AFTER) { count('videoStall'); play() }
      else if (still >= NEW_PLAYER_AFTER && take < MAX_NEW_PLAYERS) {
        replaced = true
        clearInterval(watch)
        count('videoNewPlayer')
        event('videoNewPlayer', { id: item.id, take: take + 1, readyState: v.readyState, networkState: v.networkState })
        setFailed(false)
        setTake(take + 1)
      } else if (still >= GIVE_UP_AFTER && take >= MAX_NEW_PLAYERS) {
        clearInterval(watch)
        giveUp()
      }
    }, CHECK_MS)

    return () => {
      clearInterval(watch)
      v.removeEventListener('loadedmetadata', seek)
      remember(key, v.ended || replaced ? 0 : v.currentTime)
      freeSlot()
      release(item.id)
      unloadVideo(v, src)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [item.id, take])

  // All retries used for this showing: say so on the screen, let go of the player, and move on.
  const giveUp = (advance = true) => {
    if (gaveUp.current) return
    gaveUp.current = true
    const v = ref.current
    freeSlot()
    release(item.id)
    onBusy(false)
    setFailed(true)
    videoFailed(item.id)
    if (v) unloadVideo(v, v.getAttribute('src'))
    if (advance && !single) onDone()
  }

  // A worker used the controls: wait for the video while it plays.
  const used = () => {
    touch()
    setTimeout(() => { const v = ref.current; if (v) (v.paused ? release : engage)(item.id) }, 300)
  }
  return (
    <div className="tv-video" onPointerDownCapture={used} onKeyDownCapture={used}>
      <video key={take} ref={ref} src={src} controls muted playsInline preload={ONE_DECODER ? 'none' : 'metadata'} loop={single && !held}
        onPlay={(e) => { pauseOtherVideos(e.currentTarget); if (heldRef.current) engage(item.id) }}
        onPlaying={() => count('videoPlaying')}
        onWaiting={() => count('videoWaiting')}
        onPause={(e) => { if (!e.currentTarget.ended) { release(item.id); freeSlot(); onBusy(false) } }}
        onEnded={(e) => {
          release(item.id)
          if (heldRef.current) { freeSlot(); onBusy(false); return }
          if (single) e.currentTarget.play().catch(() => {})
          else { freeSlot(); onDone() }
        }}
        onError={(e) => {
          const code = e.currentTarget.error?.code
          count('videoError')
          event('videoError', { id: item.id, code, take })
          freeSlot()
          release(item.id)
          onBusy(false)
          if (take < MAX_NEW_PLAYERS) setTake(take + 1) // often an expired link: ask for a fresh one first
          else giveUp(false) // as before: the message stays until the gallery moves on
        }} />
      {failed && <p className="tv-video-failed">This screen cannot play “{item.original_filename}”.</p>}
    </div>
  )
}
