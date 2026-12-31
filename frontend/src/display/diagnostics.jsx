import { useEffect, useState } from 'react'

/**
 * TV playback diagnostics, kept ONLY on the TV itself (browser storage). Nothing is sent anywhere.
 *
 *   ?diag=1      show the diagnostics panel over the screen (does not change the layout; it cannot be clicked)
 *   ?diag=0      do not record anything
 *   ?diag=clear  forget everything recorded so far, then record again
 *   (default)    record quietly, so the history is there when someone opens ?diag=1 later
 *
 * What it can tell apart: a page reload in the same browser tab, and a NEW browser session (Silk was closed and
 * opened again). The minute samples show memory figures where the browser reports them, page size, video counters
 * and errors, so the last minutes before a failure can be read on the TV.
 */
const params = new URLSearchParams(location.search)
const MODE = params.get('diag')
export const DIAG_PANEL = MODE === '1'
const OFF = MODE === '0' || params.get('embed') === '1' // never inside the admin pages' small previews

const LOG_KEY = 'defect-display-diag-log'         // events (newest last)
const SAMPLE_KEY = 'defect-display-diag-samples'  // one sample a minute
const ALIVE_KEY = 'defect-display-diag-alive'     // last sign of life of the last page
const TAB_KEY = 'defect-display-diag-tab'         // sessionStorage: survives a reload, not a new browser session
const REASON_KEY = 'defect-display-diag-reason'   // sessionStorage: why this page reloaded itself
const MAX_EVENTS = 300
const MAX_SAMPLES = 900                           // 15 hours of minutes
const SAMPLE_MS = 60 * 1000

const read = (s, k) => { try { return window[s].getItem(k) } catch { return null } }
const write = (s, k, v) => { try { window[s].setItem(k, v) } catch { /* storage full or unavailable */ } }
const remove = (s, k) => { try { window[s].removeItem(k) } catch { /* unavailable */ } }
const json = (s, k, fallback) => { try { return JSON.parse(read(s, k)) ?? fallback } catch { return fallback } }

if (MODE === 'clear') [LOG_KEY, SAMPLE_KEY, ALIVE_KEY].forEach((k) => remove('localStorage', k))

const started = Date.now()
const id = started.toString(36)
const counts = {}
let events = OFF ? [] : json('localStorage', LOG_KEY, [])
let lastSaved = 0

function save(force) {
  if (OFF) return
  const now = Date.now()
  if (!force && now - lastSaved < 5000) return // at most one storage write every 5 s
  lastSaved = now
  write('localStorage', LOG_KEY, JSON.stringify(events.slice(-MAX_EVENTS)))
}

/** Count something (shown in the panel and in every minute sample). */
export function count(name, n = 1) {
  counts[name] = (counts[name] || 0) + n
}

/** Record one event with a few details (kept short). */
export function event(type, data = {}) {
  if (OFF || !startDiagnostics.done) return // only on the TV page (other pages share some of its code)
  events.push({ t: Date.now(), s: id, type, ...data })
  if (events.length > MAX_EVENTS * 1.2) events = events.slice(-MAX_EVENTS)
  save(false)
}

/** Remember why the page is about to reload itself (read by the next page). */
export function reloadReason(reason) {
  write('sessionStorage', REASON_KEY, reason)
  event('reload', { reason })
  save(true)
}

function memory() {
  const m = performance.memory // Chromium only; not every TV browser reports it
  return m ? { heapMB: Math.round(m.usedJSHeapSize / 1e5) / 10, limitMB: Math.round(m.jsHeapSizeLimit / 1e6) } : {}
}

function sample() {
  const videos = [...document.querySelectorAll('video')]
  return {
    t: Date.now(), s: id, up: Math.round((Date.now() - started) / 60000), ...memory(),
    nodes: document.getElementsByTagName('*').length, imgs: document.images.length, videos: videos.length,
    playing: videos.filter((v) => !v.paused && !v.ended).length, c: { ...counts },
  }
}

function minute() {
  if (OFF) return
  const s = sample()
  const list = json('localStorage', SAMPLE_KEY, [])
  list.push(s)
  write('localStorage', SAMPLE_KEY, JSON.stringify(list.slice(-MAX_SAMPLES)))
  write('localStorage', ALIVE_KEY, JSON.stringify({ t: s.t, s: id, up: s.up }))
  save(true)
}

/** Called once when the TV page starts. */
export function startDiagnostics() {
  if (OFF || startDiagnostics.done) return
  startDiagnostics.done = true
  const sameTab = !!read('sessionStorage', TAB_KEY)
  write('sessionStorage', TAB_KEY, id)
  const reason = read('sessionStorage', REASON_KEY)
  remove('sessionStorage', REASON_KEY)
  const last = json('localStorage', ALIVE_KEY, null)
  event('start', {
    kind: sameTab ? 'reload' : 'new-browser-session', reason: sameTab ? (reason || 'reload-not-by-page') : undefined,
    lastAliveMinAgo: last ? Math.round((started - last.t) / 60000) : undefined, lastUpMin: last?.up,
    ua: navigator.userAgent.slice(0, 160), screen: `${screen.width}x${screen.height}`, dpr: devicePixelRatio,
    view: `${innerWidth}x${innerHeight}`, deviceMemoryGB: navigator.deviceMemory, ...memory(),
  })
  window.addEventListener('error', (e) => {
    const el = e.target
    if (el && el !== window && el.tagName) { // a photo or video file that did not load (does not bubble; seen here)
      count(`${el.tagName.toLowerCase()}LoadError`)
      return
    }
    count('jsError')
    event('jsError', { msg: String(e.message || '').slice(0, 160), at: `${(e.filename || '').split('/').pop()}:${e.lineno}` })
  }, true)
  window.addEventListener('unhandledrejection', (e) => {
    count('unhandledRejection')
    event('unhandledRejection', { msg: String(e.reason?.message || e.reason || '').slice(0, 160) })
  })
  document.addEventListener('visibilitychange', () => event(document.hidden ? 'hidden' : 'visible'))
  window.addEventListener('pagehide', () => { event('pagehide'); minute() })
  minute()
  setInterval(minute, SAMPLE_MS)
}

/** The panel shown with ?diag=1. Positioned over the screen; the TV layout underneath does not move. */
export function DiagPanel() {
  const [, tick] = useState(0)
  useEffect(() => { const t = setInterval(() => tick((n) => n + 1), 5000); return () => clearInterval(t) }, [])
  const s = sample()
  const samples = json('localStorage', SAMPLE_KEY, [])
  const starts = events.filter((e) => e.type === 'start').slice(-6).reverse()
  const recent = events.filter((e) => e.type !== 'start' && e.type !== 'hidden' && e.type !== 'visible').slice(-8).reverse()
  const time = (t) => new Date(t).toLocaleString([], { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })
  const firstHeap = samples.find((x) => x.s === id && x.heapMB)?.heapMB
  return (
    <div className="tv-diag" aria-hidden="true">
      <b>TV diagnostics</b> · page up {s.up} min · {s.heapMB != null ? `JS ${s.heapMB} MB (start ${firstHeap ?? '?'})` : 'memory not reported'} ·
      {' '}{s.nodes} elements · {s.imgs} photos · {s.videos} videos ({s.playing} playing)
      <div>{Object.entries(s.c).map(([k, v]) => `${k} ${v}`).join(' · ') || 'no problems counted'}</div>
      <div>Starts: {starts.map((e) => `${time(e.t)} ${e.kind === 'reload' ? `reload (${e.reason})` : `NEW SESSION${e.lastAliveMinAgo != null ? `, last page alive ${e.lastAliveMinAgo} min before, it ran ${e.lastUpMin} min` : ''}`}`).join(' | ')}</div>
      <div>Recent: {recent.map((e) => `${time(e.t)} ${e.type}${e.reason ? ` ${e.reason}` : ''}${e.code ? ` code ${e.code}` : ''}${e.msg ? ` ${e.msg}` : ''}`).join(' | ') || 'none'}</div>
      <div>Screen {screen.width}x{screen.height} · DPR {devicePixelRatio} · {samples.length} minute samples stored</div>
    </div>
  )
}
