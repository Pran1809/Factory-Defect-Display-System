import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import Logo from '../components/Logo'
import Slide from './Slide'
import useFeed from './useFeed'
import { usePreloadNext } from './preload'
import { reloadHours, takeResume, useSafeReload } from './reload'
import { EMBED, SLIDE_SECONDS, SPEED, TvContext, forget } from './tv'

// Virtual canvas: always 1920x1080 (true 16:9), scaled to the screen with letterboxing.
const W = 1920, H = 1080
const DEFAULT_HOLD = 180 // longest a complaint waits for a video a worker is playing (seconds); the server setting overrides this
const NONE = []

export default function Display() {
  // A 'soft' reload (used in full-screen mode, where a real reload would leave full screen) rebuilds the whole screen.
  const [generation, setGeneration] = useState(0)
  const soft = useCallback(() => { forget(); setGeneration((g) => g + 1) }, [])
  return <TvScreen key={generation} onSoftReload={soft} />
}

function TvScreen({ onSoftReload }) {
  const { feed, online, live } = useFeed()
  const complaints = useMemo(() => (feed?.complaints || NONE).filter((c) => Array.isArray(c.parts) && c.parts.length), [feed])
  const [scale, setScale] = useState(() => Math.min(window.innerWidth / W, window.innerHeight / H))
  const [fontsReady, setFontsReady] = useState(false)

  useLayoutEffect(() => {
    const fit = () => setScale(Math.min(window.innerWidth / W, window.innerHeight / H))
    fit()
    window.addEventListener('resize', fit)
    return () => window.removeEventListener('resize', fit)
  }, [])
  useEffect(() => { // text is measured, so wait for the fonts
    Promise.all([
      document.fonts.load('400 32px "Instrument Sans Variable"'),
      document.fonts.load('400 32px "Noto Sans Tamil Variable"', 'தமிழ்'),
      document.fonts.load('400 32px "Noto Sans Devanagari Variable"', 'हिंदी'),
    ]).catch(() => {}).finally(() => document.fonts.ready.then(() => setFontsReady(true)))
  }, [])

  const tryReload = useSafeReload({ hours: reloadHours(feed?.settings?.reload_hours), online, onSoft: onSoftReload })
  const { index, go, tv, playing } = useRotation(complaints, feed?.settings?.video_max_hold_seconds, tryReload)
  // Nothing published: no rotation, so look for a safe moment every minute.
  useEffect(() => {
    if (complaints.length) return undefined
    const t = setInterval(() => tryReload(null), 60 * 1000)
    return () => clearInterval(t)
  }, [complaints.length, tryReload])
  usePreloadNext(complaints, index)   // the next complaint's photos load while this one is shown
  const c = fontsReady ? complaints[index] : null
  const idle = useIdleCursor()
  return (
    <div className={`tv-viewport ${EMBED ? 'is-embed' : ''} ${idle ? 'is-idle' : ''}`}>
      <div className="tv-stage" style={{ width: W, height: H, transform: `translate(-50%, -50%) scale(${scale})` }}>
        {c
          ? <TvContext.Provider value={tv}><Slide key={c.id} c={c} /></TvContext.Provider>
          : <Empty ready={!!feed && !complaints.length} online={online} />}
        <Footer index={index} total={complaints.length} go={go} playing={playing} online={online} live={live} />
      </div>
    </div>
  )
}

/**
 * Which complaint is shown. There is ONE timer: every start clears the previous one.
 * It restarts when the complaint changes, on Previous / Next, and when a worker uses a gallery or video.
 * A feed update that leaves the shown complaint in place does not touch it.
 */
function useRotation(list, holdSetting, beforeAutoAdvance) {
  const [pos, setPos] = useState(() => ({ id: takeResume(), index: 0, turn: 0 })) // after a reload: the next complaint
  const [held, setHeld] = useState(false)
  const [playing, setPlaying] = useState(false)
  const found = list.findIndex((c) => c.id === pos.id)
  const index = found >= 0 ? found : Math.max(0, Math.min(pos.index, list.length - 1)) // a removed complaint: its successor
  const id = list[index]?.id ?? null

  const now = useRef({})
  now.current = { list, index, hold: Math.max(SLIDE_SECONDS, holdSetting || DEFAULT_HOLD), beforeAutoAdvance }
  const timer = useRef(null)
  const engaged = useRef(new Set()) // videos a worker is playing
  const slot = useRef(null)
  const alive = useRef(true)

  // Remember the shown complaint by id, so complaints published before or after it do not move the screen.
  useEffect(() => { if (id !== pos.id || index !== pos.index) setPos((p) => ({ ...p, id, index })) }, [id, index, pos.id, pos.index])

  const go = useCallback((step) => {
    const { list: l, index: i } = now.current
    if (!l.length) return
    const n = (i + step + l.length) % l.length
    setHeld(false)
    setPos((p) => ({ id: l[n].id, index: n, turn: p.turn + 1 }))
  }, [])
  const start = useCallback(() => {
    clearTimeout(timer.current)
    if (!alive.current) return
    const seconds = engaged.current.size ? now.current.hold : SLIDE_SECONDS
    timer.current = setTimeout(() => {
      engaged.current.clear()
      setPlaying(false)
      // The only moment a periodic reload may happen: between two complaints, moving on by itself.
      const { list: l, index: i, beforeAutoAdvance: hook } = now.current
      if (l.length && hook?.(l[(i + 1) % l.length].id)) return
      go(1)
    }, seconds * SPEED * 1000)
  }, [go])

  useEffect(() => {
    if (id == null) return
    alive.current = true
    engaged.current.clear()
    setPlaying(false)
    setHeld(false)
    start()
    return () => clearTimeout(timer.current)
  }, [id, pos.turn, start])
  useEffect(() => () => { alive.current = false; clearTimeout(timer.current) }, [])

  const touch = useCallback(() => { setHeld(true); start() }, [start])
  const engage = useCallback((v) => { if (!engaged.current.has(v)) { engaged.current.add(v); setHeld(true); setPlaying(true); start() } }, [start])
  const release = useCallback((v) => { if (engaged.current.delete(v)) { setPlaying(engaged.current.size > 0); start() } }, [start])

  // Remote control and keyboard: arrows or Page Up / Page Down, unless a gallery or video has the focus.
  useEffect(() => {
    const onKey = (e) => {
      if (e.ctrlKey || e.altKey || e.metaKey || e.target.closest?.('.tv-gallery')) return
      const step = { ArrowLeft: -1, PageUp: -1, ArrowRight: 1, PageDown: 1 }[e.key]
      if (step) { e.preventDefault(); go(step) }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [go])

  const tv = useMemo(() => ({ held, touch, engage, release, slot }), [held, touch, engage, release])
  return { index, go, tv, playing }
}

function Footer({ index, total, go, playing, online, live }) {
  const [now, setNow] = useState(new Date())
  useEffect(() => { const t = setInterval(() => setNow(new Date()), 15000); return () => clearInterval(t) }, [])
  const toggleFull = useFullScreen()
  return (
    <footer className="tv-footer">
      <span className={`tv-conn ${!online ? 'is-off' : live ? 'is-live' : ''}`}>
        <span className="tv-conn-dot" />
        {!online ? 'Offline: showing the last update' : live ? 'Live' : 'Updating automatically'}
      </span>
      {total > 0 && (
        <nav className="tv-nav" aria-label="Complaints">
          <button type="button" onClick={() => go(-1)} disabled={total < 2}>‹ PREVIOUS</button>
          <span className="tv-position" aria-live="polite">Complaint {index + 1} of {total}{playing && <em>Waiting for the video</em>}</span>
          <button type="button" onClick={() => go(1)} disabled={total < 2}>NEXT ›</button>
        </nav>
      )}
      <span className="tv-right">
        {!EMBED && <><button type="button" className="tv-chip" onClick={toggleFull}>Full screen (F)</button><a className="tv-chip" href="/">Exit</a></>}
        <span className="tv-clock">{now.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</span>
      </span>
    </footer>
  )
}

function Empty({ ready, online }) {
  return (
    <div className="tv-empty fade-in">
      <Logo />
      <h1>{ready ? 'No active quality alerts' : online ? 'Connecting to the server' : 'Cannot reach the server'}</h1>
      <p>{ready ? 'Published customer complaints appear here automatically.' : 'The display will start as soon as the connection is back.'}</p>
    </div>
  )
}

/** The pointer disappears after a few seconds without movement. */
function useIdleCursor() {
  const [idle, setIdle] = useState(false)
  useEffect(() => {
    let t
    const move = () => { setIdle(false); clearTimeout(t); t = setTimeout(() => setIdle(true), 4000) }
    move()
    window.addEventListener('mousemove', move)
    return () => { clearTimeout(t); window.removeEventListener('mousemove', move) }
  }, [])
  return idle
}

/** F toggles full screen. The screen is kept awake where the browser supports it. */
function useFullScreen() {
  const toggle = useCallback(() => {
    if (document.fullscreenElement) document.exitFullscreen?.()
    else document.documentElement.requestFullscreen?.().catch(() => {})
  }, [])
  useEffect(() => {
    if (EMBED) return
    const onKey = (e) => { if ((e.key === 'f' || e.key === 'F') && !e.ctrlKey && !e.metaKey) toggle() }
    window.addEventListener('keydown', onKey)
    let lock
    const wake = async () => { try { lock = await navigator.wakeLock?.request('screen') } catch { /* unsupported */ } }
    wake()
    const onVis = () => document.visibilityState === 'visible' && wake()
    document.addEventListener('visibilitychange', onVis)
    return () => {
      window.removeEventListener('keydown', onKey)
      document.removeEventListener('visibilitychange', onVis)
      lock?.release?.()
    }
  }, [toggle])
  return toggle
}
