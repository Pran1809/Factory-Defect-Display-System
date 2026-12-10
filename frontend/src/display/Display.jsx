import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { FittedImage } from '../components/PhotoMark'
import { buildSlides, generalSlides, geometry, groupUnits, sectionClass, sectionLang, SECTION_LABEL } from './paginate'
import useFeed from './useFeed'
import '../styles/display.css'

// Virtual canvas: always 1920x1080 (true 16:9), scaled to the screen with letterboxing.
const W = 1920, H = 1080
const PAD_TOP = 28, HEADER_GAP = 14, FOOTER = 56, FOOTER_GAP = 24
const SLIDE_SECONDS = 20  // every Hindi / Tamil / English-only slide stays exactly this long (unless a video is still playing)
const PHOTO_SECONDS = 5   // each photo of a media page
const DEFAULT_HOLD = 180  // longest a slide may wait for a video (seconds); the server setting overrides this

const params = new URLSearchParams(location.search)
const EMBED = params.get('embed') === '1'
const SPEED = Math.min(4, Math.max(0.25, Number(params.get('speed')) || 1))
const NONE = []
const LANG_NAME = { hi: 'हिंदी', ta: 'தமிழ்', null: 'English' }

export default function Display() {
  const { feed, online, live } = useFeed()
  const complaints = feed?.complaints || NONE
  const holdMax = Math.max(SLIDE_SECONDS, feed?.settings?.video_max_hold_seconds || DEFAULT_HOLD)
  const [scale, setScale] = useState(1)
  const [fontsReady, setFontsReady] = useState(false)
  const [deck, setDeck] = useState([])
  const [pos, setPos] = useState({ c: 0, p: 0, t: 0 })
  const currentKey = useRef(null)
  const measurer = useRef(null)
  const headerRefs = useRef({})
  const deckRef = useRef(deck)
  deckRef.current = deck
  const pending = useRef(new Map()) // slide key -> Set of videos still playing their first pass
  const gate = useRef({ key: null, minDone: false, go: null })

  useLayoutEffect(() => {
    const fit = () => setScale(Math.min(window.innerWidth / W, window.innerHeight / H))
    fit()
    window.addEventListener('resize', fit)
    return () => window.removeEventListener('resize', fit)
  }, [])

  useEffect(() => {
    Promise.all([
      document.fonts.load('400 32px "Instrument Sans Variable"'),
      document.fonts.load('400 32px "Noto Sans Tamil Variable"', 'தமிழ்'),
      document.fonts.load('400 32px "Noto Sans Devanagari Variable"', 'हिंदी'),
    ]).catch(() => {}).finally(() => document.fonts.ready.then(() => setFontsReady(true)))
  }, [])

  // Build the slides of every complaint once data and fonts are ready (only when the feed version changes).
  // Per complaint: Hindi slides, then Tamil slides, then general media. A language no part has is skipped.
  useLayoutEffect(() => {
    if (!fontsReady || !measurer.current) return
    const next = complaints.filter((c) => Array.isArray(c.parts) && c.parts.length).map((c) => {
      const headerH = headerRefs.current[c.id]?.offsetHeight || 120
      const bodyH = H - PAD_TOP - headerH - HEADER_GAP - FOOTER - FOOTER_GAP
      const langs = [c.parts.some((p) => p.hindi_text) ? 'hi' : null, c.parts.some((p) => p.tamil_text) ? 'ta' : null].filter(Boolean)
      const slides = []
      for (const lang of (langs.length ? langs : [null])) slides.push(...buildSlides(measurer.current, c, lang, bodyH))
      slides.push(...generalSlides(c, bodyH))
      return { c, slides }
    })
    setDeck(next)
    setPos((old) => {
      if (!next.length) return { c: 0, p: 0, t: old.t }
      const idx = next.findIndex((d) => d.c.id === currentKey.current?.cid)
      if (idx >= 0) {
        const k = next[idx].slides.findIndex((s) => s.key === currentKey.current.key)
        return { c: idx, p: k >= 0 ? k : Math.min(old.p, next[idx].slides.length - 1), t: old.t }
      }
      return { c: old.c % next.length, p: 0, t: old.t + 1 }
    })
  }, [complaints, fontsReady])

  const entry = deck[pos.c]
  const slide = entry?.slides[pos.p]
  currentKey.current = slide ? { cid: entry.c.id, key: slide.key } : null
  const slideId = slide ? `${slide.key}#${pos.t}` : null

  // ONE clock per slide. It ends the slide after SLIDE_SECONDS, but waits for a video that is still playing its first
  // pass (never longer than holdMax). Re-running only happens when the slide itself changes, never on feed polls.
  useEffect(() => {
    if (!slideId) return
    const id = slideId
    gate.current = { key: id, minDone: false }
    const go = () => {
      if (gate.current.key !== id) return
      gate.current.key = null
      pending.current.delete(id)
      setPos(({ c, p, t }) => {
        const d = deckRef.current
        if (!d.length) return { c: 0, p: 0, t: t + 1 }
        const cur = d[c % d.length]
        return p + 1 < cur.slides.length ? { c, p: p + 1, t: t + 1 } : { c: (c + 1) % d.length, p: 0, t: t + 1 }
      })
    }
    gate.current.go = go
    const minT = setTimeout(() => { gate.current.minDone = true; if (!(pending.current.get(id)?.size)) go() }, SLIDE_SECONDS * SPEED * 1000)
    const capT = setTimeout(go, holdMax * SPEED * 1000)
    return () => { clearTimeout(minT); clearTimeout(capT); pending.current.delete(id) }
  }, [slideId, holdMax])

  const videoHooks = {
    start: (vid) => { const s = pending.current.get(slideId) || new Set(); s.add(vid); pending.current.set(slideId, s) },
    end: (vid) => {
      const s = pending.current.get(slideId)
      s?.delete(vid)
      if (gate.current.key === slideId && gate.current.minDone && !(s?.size)) gate.current.go?.()
    },
  }

  return (
    <div className={`tv-viewport ${EMBED ? 'is-embed' : ''}`}>
      <div className="tv-stage" style={{ width: W, height: H, transform: `translate(-50%, -50%) scale(${scale})` }}>
        <div className="tv-measure" aria-hidden="true">
          <div ref={measurer} className="tv-info" />
          {complaints.filter((c) => Array.isArray(c.parts)).map((c) => (
            <div key={c.id} ref={(el) => { headerRefs.current[c.id] = el }}><Header c={c} lang={null} /></div>
          ))}
        </div>

        {!slide ? <Empty ready={!!feed} online={online} /> : (
          <>
            <div key={slideId} className="tv-slide fade-in" data-slide={slide.key}>
              <Header c={entry.c} lang={slide.lang} general={slide.general} />
              <div className="tv-body" style={{ height: slide.bodyH }}>
                {slide.general
                  ? <div className="tv-cols tv-cols-1"><MediaCol col={slide.cols[0]} h={slide.bodyH} wide hooks={videoHooks} label="General photos and videos" /></div>
                  : <div className={`tv-cols tv-cols-${slide.n}`}>
                      {slide.cols.map((col) => <PartColumn key={col.part.id} col={col} n={slide.n} bodyH={slide.bodyH} hooks={videoHooks} />)}
                    </div>}
              </div>
            </div>
            <Footer deck={deck} pos={pos} online={online} live={live} />
          </>
        )}
      </div>
      {!EMBED && <ScreenControls />}
    </div>
  )
}

function Header({ c, lang, general }) {
  const l = c.legacy || {}
  const when = c.inspection_date ? new Date(c.inspection_date + 'T00:00:00').toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' }) : null
  const meta = [
    ['Material', c.material], ['Inspected', when],
    ['Product ID', l.product_id], ['Part name', c.plant ? l.part_name : null], ['Customer', l.customer_name], ['Drawing no.', l.drawing_number],
    ['Machine no.', l.machine_number], ['Batch no.', l.batch_number], ['Supplied', l.quantity_supplied],
  ].filter(([, v]) => v !== null && v !== undefined && v !== '')
  const title = c.plant || l.part_name || 'Quality alert'
  return (
    <header className="tv-header">
      <div className="tv-title-row">
        <div className="tv-plantwrap">
          {c.plant && <span className="tv-plantlabel">PLANT</span>}
          <h1 className={`tv-plant ${title.length > 18 ? 'is-long' : ''}`}>{title}</h1>
        </div>
        <div className="tv-ids">
          {c.parts.length > 1 && <span className="tv-type">{c.parts.length} DEFECTIVE PARTS</span>}
          {lang !== undefined && <span className="tv-lang" lang={lang || 'en'}>{general ? 'Photos and videos' : LANG_NAME[lang]}</span>}
          <span className="tv-code">{c.complaint_code}</span>
        </div>
      </div>
      {meta.length > 0 && (
        <dl className="tv-meta">
          {meta.map(([k, v]) => <div key={k} className="tv-meta-item"><dt>{k}</dt><dd>{String(v)}</dd></div>)}
        </dl>
      )}
    </header>
  )
}

/** One defective part: its media and its information. One part = media left, text right. Several parts = columns. */
function PartColumn({ col, n, bodyH, hooks }) {
  const hasMedia = col.media.length > 0
  const g = geometry(n, hasMedia, bodyH)
  const single = n === 1
  return (
    <div className={`tv-col ${single ? 'is-row' : ''} ${hasMedia ? '' : 'no-media'}`}>
      {hasMedia && <MediaCol col={col} h={single ? bodyH : g.mediaH} hooks={hooks} />}
      <PartInfo col={col} width={g.infoW} />
    </div>
  )
}

function PartInfo({ col, width }) {
  const { part, index, multiple, page } = col
  return (
    <div className="tv-info" style={{ '--tv-text': `${page.size}px`, width }}>
      <div className="tv-info-head">
        {multiple && <span className="tv-partchip">PART {index + 1}</span>}
        {part.part_number && <span className="tv-pn">{part.part_number}</span>}
        {part.defect_category && <span className="tv-cat">{part.defect_category}</span>}
        {part.quantity_rejected != null && <span className="tv-qty">{part.quantity_rejected} REJECTED</span>}
      </div>
      {groupUnits(page.units, page.prevSec).map((g, i) => (
        <section key={i} className={`tv-sec ${sectionClass(g.sec)}`}>
          <h3 className="tv-sec-head">{SECTION_LABEL[g.sec]}{g.cont ? ' (continued)' : ''}</h3>
          {g.paras.map((p, j) => <p key={j} className={`tv-p${p.text.startsWith('•') ? ' tv-bullet' : ''}`} lang={sectionLang(g.sec)}>{p.text}</p>)}
        </section>
      ))}
    </div>
  )
}

/**
 * The media area of one part. A media page is up to four photos (shown one after another, each PHOTO_SECONDS)
 * or one video (muted, autoplay, with controls, plays to the end; the slide waits for it).
 * Photos keep their aspect ratio (contain), so nothing is cropped or stretched.
 */
function MediaCol({ col, h, hooks, wide, label }) {
  const items = col.media
  const video = items.length === 1 && items[0].media_type === 'video'
  const [i, setI] = useState(0)
  useEffect(() => {
    if (video || items.length < 2) return
    const t = setInterval(() => setI((x) => (x + 1) % items.length), PHOTO_SECONDS * SPEED * 1000)
    return () => clearInterval(t)
  }, [items, video])
  return (
    <section className={`tv-media ${wide ? 'is-wide' : ''}`} style={{ height: h }}>
      <div className="tv-media-bar">
        <span className="tv-media-kind">{label || (video ? 'VIDEO' : items.length > 1 ? `PHOTO ${i + 1} / ${items.length}` : 'PHOTO')}</span>
        {col.mediaPageCount > 1 && <span className="tv-media-page">Media {col.mediaPageNo} of {col.mediaPageCount}</span>}
      </div>
      <div className="tv-media-stage">
        {video
          ? <TvVideo item={items[0]} hooks={hooks} />
          : items.map((m, idx) => (
            <div key={m.id} className={`tv-img ${idx === i ? 'is-active' : ''}`} aria-hidden={idx !== i}>
              {m.label ? <FittedImage src={m.url} alt="" kind={m.label} badgeSize="auto" /> : <img src={m.url} alt="" draggable="false" />}
            </div>
          ))}
      </div>
    </section>
  )
}

function TvVideo({ item, hooks }) {
  const ref = useRef(null)
  const done = useRef(false)
  const hooksRef = useRef(hooks)
  hooksRef.current = hooks
  const finish = () => { if (!done.current) { done.current = true; hooksRef.current.end(item.id) } }
  useEffect(() => {
    hooksRef.current.start(item.id)
    const v = ref.current
    v.muted = true
    v.play().catch(finish) // autoplay refused: do not make the slide wait for it
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [item.id])
  return (
    <video ref={ref} className="tv-video" src={item.url} muted autoPlay playsInline controls preload="auto"
      onEnded={(e) => { finish(); e.currentTarget.currentTime = 0; e.currentTarget.play().catch(() => {}) }}
      onError={finish} />
  )
}

function Footer({ deck, pos, online, live }) {
  const [now, setNow] = useState(new Date())
  useEffect(() => { const t = setInterval(() => setNow(new Date()), 15000); return () => clearInterval(t) }, [])
  const pages = deck[pos.c]?.slides.length || 1
  return (
    <footer className="tv-footer">
      <span className={`tv-conn ${!online ? 'is-off' : live ? 'is-live' : ''}`}>
        <span className="tv-conn-dot" />
        {!online ? 'Offline: showing the last update' : live ? 'Live' : 'Updating automatically'}
      </span>
      <span className="tv-position">
        {deck.length <= 24
          ? deck.map((d, i) => <span key={d.c.id} className={`tv-dot ${i === pos.c ? 'is-on' : ''}`} />)
          : <>Complaint {pos.c + 1} of {deck.length}</>}
      </span>
      <span className="tv-right">
        {pages > 1 && <span className="tv-page">Slide {pos.p + 1} of {pages}</span>}
        <span className="tv-clock">{now.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</span>
      </span>
    </footer>
  )
}

function Empty({ ready, online }) {
  return (
    <div className="tv-empty fade-in">
      <svg width="120" height="120" viewBox="0 0 32 32" aria-hidden="true">
        <path d="M7 16.5l3.2 3.2L16 13" stroke="#2FC266" strokeWidth="2.2" fill="none" strokeLinecap="round" strokeLinejoin="round" />
        <path d="M19 12l6 6M25 12l-6 6" stroke="#FF4D40" strokeWidth="2.2" strokeLinecap="round" />
      </svg>
      <h1>{ready ? 'No active quality alerts' : online ? 'Connecting to the server' : 'Cannot reach the server'}</h1>
      <p>{ready ? 'Published customer complaints appear here automatically.' : 'The display will start as soon as the connection is back.'}</p>
    </div>
  )
}

/** Fullscreen button appears on mouse movement; F toggles fullscreen. Screen kept awake where supported. */
function ScreenControls() {
  const [visible, setVisible] = useState(true)
  const hideTimer = useRef(null)
  const toggle = useCallback(() => {
    if (document.fullscreenElement) document.exitFullscreen?.()
    else document.documentElement.requestFullscreen?.().catch(() => {})
  }, [])
  useEffect(() => {
    const show = () => {
      setVisible(true)
      clearTimeout(hideTimer.current)
      hideTimer.current = setTimeout(() => setVisible(false), 3000)
    }
    const onKey = (e) => { if (e.key === 'f' || e.key === 'F') toggle() }
    show()
    window.addEventListener('mousemove', show)
    window.addEventListener('keydown', onKey)
    let lock
    const wake = async () => { try { lock = await navigator.wakeLock?.request('screen') } catch { /* unsupported */ } }
    wake()
    const onVis = () => document.visibilityState === 'visible' && wake()
    document.addEventListener('visibilitychange', onVis)
    return () => {
      window.removeEventListener('mousemove', show)
      window.removeEventListener('keydown', onKey)
      document.removeEventListener('visibilitychange', onVis)
      lock?.release?.()
    }
  }, [toggle])
  return (
    <div className={`tv-controls ${visible ? 'is-visible' : ''}`}>
      <button onClick={toggle}>Full screen (F)</button>
      <a href="/">Exit</a>
    </div>
  )
}
