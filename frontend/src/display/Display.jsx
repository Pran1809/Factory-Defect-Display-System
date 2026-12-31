import { Component, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import Logo from '../components/Logo'
import Slide from './Slide'
import useFeed from './useFeed'
import { releaseWarm, usePreloadNext } from './preload'
import { reloadHours, takeResume, useSafeReload } from './reload'
import { EMBED, SLIDE_SECONDS, SPEED, TvContext, forget } from './tv'
import { DIAG_PANEL, DiagPanel, count, event, startDiagnostics } from './diagnostics'
import { RECOVER, RECOVER_STUCK_MIN, pageError, requestRecovery, startRecovery } from './recovery'
import { unloadVideo } from './Gallery'

if (!EMBED) { startDiagnostics(); startRecovery() } // not in the small previews inside the admin pages
// ?wakelock=0: do not ask the browser to keep the screen on
const WAKE_LOCK = new URLSearchParams(location.search).get('wakelock') !== '0'

// Virtual canvas: always 1920x1080 (true 16:9), scaled to the screen with letterboxing.
const W = 1920, H = 1080
const DEFAULT_HOLD = 180 // longest a complaint waits for a video a worker is playing (seconds); the server setting overrides this
const NONE = []

export default function Display() {
  // A 'soft' reload (used in full-screen mode, where a real reload would leave full screen) rebuilds the whole screen.
  const [generation, setGeneration] = useState(0)
  const soft = useCallback(() => { forget(); releaseWarm(); setGeneration((g) => g + 1) }, [])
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
  const { index, go, tv, playing, lastStart, hold } = useRotation(complaints, feed?.settings?.video_max_hold_seconds, tryReload)
  // Nothing published: no rotation, so look for a safe moment every minute.
  useEffect(() => {
    if (complaints.length) return undefined
    const t = setInterval(() => tryReload(null), 60 * 1000)
    return () => clearInterval(t)
  }, [complaints.length, tryReload])
  usePreloadNext(complaints, index)   // the next complaint's photos load while this one is shown
  const c = fontsReady ? complaints[index] : null
  const idle = useIdleCursor()
  useReleaseOnChange(c?.id)
  useMediaWhenHidden()
  // The rotation timer is restarted at least every complaint (20 s) or worker hold: if it has not been for minutes,
  // the screen is stuck. Ask for a recovery and try it at once (reload.js still checks that it is safe).
  const tryRef = useRef(tryReload)
  tryRef.current = tryReload
  useEffect(() => {
    if (!RECOVER || !complaints.length) return undefined
    const limit = Math.max(RECOVER_STUCK_MIN * 60, hold + 120) * SPEED * 1000
    // A hidden page (screensaver, another app) has its timers slowed by the browser: that is not a stuck screen.
    let visibleSince = Date.now()
    const onVis = () => { if (document.visibilityState === 'visible') visibleSince = Date.now() }
    document.addEventListener('visibilitychange', onVis)
    const t = setInterval(() => {
      const now = Date.now()
      if (document.hidden || now - visibleSince < limit || now - lastStart.current < limit) return
      requestRecovery('rotation-stuck')
      tryRef.current(null)
    }, 30 * 1000)
    return () => { clearInterval(t); document.removeEventListener('visibilitychange', onVis) }
  }, [complaints.length, hold, lastStart])
  return (
    <div className={`tv-viewport ${EMBED ? 'is-embed' : ''} ${idle ? 'is-idle' : ''}`}>
      <div className="tv-stage" style={{ width: W, height: H, transform: `translate(-50%, -50%) scale(${scale})` }}>
        {c
          ? <TvContext.Provider value={tv}><SlideGuard key={c.id} id={c.id}><Slide c={c} /></SlideGuard></TvContext.Provider>
          : <Empty ready={!!feed && !complaints.length} online={online} />}
        <Footer index={index} total={complaints.length} go={go} playing={playing} online={online} live={live} />
      </div>
      {DIAG_PANEL && <DiagPanel />}
    </div>
  )
}

/** A complaint whose screen fails to draw is left out (the rotation moves on) instead of blanking the whole TV. */
class SlideGuard extends Component {
  constructor(props) { super(props); this.state = { failed: false } }
  static getDerivedStateFromError() { return { failed: true } }
  componentDidCatch(error) {
    count('slideCrash')
    event('slideCrash', { id: this.props.id, msg: String(error?.message || error).slice(0, 160) })
    pageError()
  }
  render() { return this.state.failed ? null : this.props.children }
}

/** When the complaint changes, photos of the old one that are still downloading are stopped (nothing waits for them). */
function useReleaseOnChange(id) {
  useLayoutEffect(() => {
    if (id == null) return undefined
    const el = document.querySelector(`.tv-stage .tv-slide[data-complaint="${id}"]`)
    return () => {
      el?.querySelectorAll('img').forEach((img) => { if (!img.complete) img.removeAttribute('src') })
    }
  }, [id])
}

/** Hidden page (screensaver, another app): videos pause. Page closed: videos let go of everything they hold. */
function useMediaWhenHidden() {
  useEffect(() => {
    const onVis = () => {
      if (document.hidden) document.querySelectorAll('video').forEach((v) => { try { v.pause() } catch { /* gone */ } })
    }
    const onHide = () => document.querySelectorAll('video').forEach((v) => unloadVideo(v, v.getAttribute('src')))
    document.addEventListener('visibilitychange', onVis)
    window.addEventListener('pagehide', onHide)
    return () => { document.removeEventListener('visibilitychange', onVis); window.removeEventListener('pagehide', onHide) }
  }, [])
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
  const lastStart = useRef(Date.now()) // when the timer was last (re)started; watched for a stuck screen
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
    lastStart.current = Date.now()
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
  return { index, go, tv, playing, lastStart, hold: now.current.hold }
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
    if (EMBED) return undefined
    const onKey = (e) => { if ((e.key === 'f' || e.key === 'F') && !e.ctrlKey && !e.metaKey) toggle() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [toggle])
  useWakeLock()
  return toggle
}

/**
 * Keeps asking the browser to keep the screen on: at the start, whenever the page is visible again, when the
 * browser lets go of the lock by itself, and once a minute if it is not held. A browser without the feature or
 * one that refuses it is noted once in the diagnostics (not every minute).
 */
function useWakeLock() {
  useEffect(() => {
    if (EMBED || !WAKE_LOCK) return undefined
    if (!navigator.wakeLock) { event('wakeLockUnsupported'); return undefined }
    let lock = null, asking = false, stopped = false, refusedNoted = false, retry
    const acquire = async () => {
      if (stopped || asking || document.visibilityState !== 'visible' || (lock && !lock.released)) return
      asking = true
      try {
        const l = await navigator.wakeLock.request('screen')
        if (stopped) { l.release?.(); return }
        lock = l
        count('wakeLockOn')
        l.addEventListener?.('release', () => {
          if (lock === l) lock = null
          if (stopped) return
          count('wakeLockLost')
          clearTimeout(retry)
          retry = setTimeout(acquire, 1000)
        })
      } catch (e) {
        count('wakeLockRefused')
        if (!refusedNoted) { refusedNoted = true; event('wakeLockRefused', { msg: String(e?.name || e).slice(0, 80) }) }
      } finally {
        asking = false
      }
    }
    acquire()
    const t = setInterval(acquire, 60 * 1000)
    const onVis = () => { if (document.visibilityState === 'visible') acquire() }
    document.addEventListener('visibilitychange', onVis)
    return () => {
      stopped = true
      clearInterval(t)
      clearTimeout(retry)
      document.removeEventListener('visibilitychange', onVis)
      lock?.release?.()
    }
  }, [])
}
