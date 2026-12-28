import { useCallback, useEffect, useRef } from 'react'
import { EMBED } from './tv'
import { count, reloadReason } from './diagnostics'
import { RECOVER_HARD, clearRecovery, recoveryAllowed, recoveryDone } from './recovery'

/**
 * Safe periodic reload of the TV page.
 *
 * Some TV browsers (Silk on Fire TV) slow down or are closed by the system after running for many hours. A fresh page
 * load gives the browser a clean start. It is only done when ALL of these are true:
 *   - the page has been open for at least `hours` (server TV_RELOAD_HOURS, default 6; ?reload=HOURS overrides; 0 = never)
 *   - the last reload of this TV was at least 90 % of that time ago (a reload can never repeat in a loop)
 *   - the rotation is moving to the next complaint by itself (nobody pressed anything for a full complaint)
 *   - no video on the screen is playing
 *   - the server answered the last feed request, and the page itself downloaded fine in the last 5 minutes, so the
 *     reload cannot leave the TV with an error page when the network is down
 * After the reload the TV continues with the complaint that was next. In browser full-screen mode a reload would
 * leave full screen (a browser only enters it after a button press), so there the screen is rebuilt in place instead.
 * A recovery asked for by recovery.js uses the same safe moment and checks, without waiting for `hours`.
 */
const LAST_KEY = 'defect-display-last-reload'
const RESUME_KEY = 'defect-display-resume'
const CHECK_EVERY = 4 * 60 * 1000   // how often the page itself is test-downloaded once a reload is due
const CHECK_VALID = 5 * 60 * 1000   // how long such a test counts
const RESUME_VALID = 2 * 60 * 1000  // a saved position older than this is ignored
const PAGE_CHECK_TIMEOUT = 20 * 1000 // a test download that hangs counts as failed

const store = (s) => { try { return window[s] } catch { return null } }
const read = (s, k) => { try { return store(s)?.getItem(k) } catch { return null } }
const write = (s, k, v) => { try { store(s)?.setItem(k, v) } catch { /* storage unavailable */ } }

export function reloadHours(serverValue) {
  const fromUrl = new URLSearchParams(location.search).get('reload')
  const h = Number(fromUrl ?? serverValue ?? 6)
  return Number.isFinite(h) && h > 0 ? h : 0
}

/** A video that is really playing (a stalled one, waiting for data it does not get, does not count). */
export function anyVideoPlaying(root = document) {
  return [...root.querySelectorAll('video')].some((v) => !v.paused && !v.ended && v.readyState >= 3)
}

/** The complaint the TV should continue with after a reload (null if none or older than 2 minutes). */
export function takeResume() {
  const raw = read('sessionStorage', RESUME_KEY)
  if (!raw) return null
  try {
    const { id, at } = JSON.parse(raw)
    return Date.now() - at < RESUME_VALID ? id : null
  } catch { return null }
}

export function useSafeReload({ hours, online, onSoft }) {
  const started = useRef(Date.now())
  const pageOk = useRef(0)
  const state = useRef({})
  state.current = { hours: EMBED ? 0 : hours, online, onSoft }

  const scheduled = useCallback(() => {
    const { hours: h } = state.current
    if (!h) return false
    const ms = h * 3600 * 1000, now = Date.now()
    const last = Number(read('localStorage', LAST_KEY)) || 0
    return now - started.current >= ms && now - last >= ms * 0.9
  }, [])
  const due = useCallback(() => scheduled() || (!EMBED && recoveryAllowed()), [scheduled])

  // Once a reload is due, check now and then that the page itself still downloads.
  useEffect(() => {
    const check = () => {
      const every = state.current.hours ? Math.min(CHECK_EVERY, (state.current.hours * 3600 * 1000) / 2) : CHECK_EVERY
      if (!due() || Date.now() - pageOk.current < every) return
      const ctrl = typeof AbortController === 'function' ? new AbortController() : null
      const timer = ctrl && setTimeout(() => ctrl.abort(), PAGE_CHECK_TIMEOUT)
      fetch(location.pathname + location.search, { cache: 'no-store', signal: ctrl?.signal })
        .then((r) => { if (r.ok) pageOk.current = Date.now() })
        .catch(() => count('pageCheckFailed'))
        .finally(() => clearTimeout(timer))
    }
    check()
    const t = setInterval(check, state.current.hours ? Math.min(60 * 1000, Math.max(1000, (state.current.hours * 3600 * 1000) / 4)) : 60 * 1000)
    return () => clearInterval(t)
  }, [due, hours])

  /** Called by the rotation just before it moves on by itself. true: the page is being reloaded (do not move). */
  const tryReload = useCallback((nextId) => {
    if (!due() || !state.current.online || Date.now() - pageOk.current > CHECK_VALID) return false
    if (anyVideoPlaying()) return false
    const recovery = !scheduled() // otherwise it is the planned reload
    if (recovery) recoveryDone()
    else { write('localStorage', LAST_KEY, String(Date.now())); clearRecovery(); reloadReason('scheduled') }
    if (nextId != null) write('sessionStorage', RESUME_KEY, JSON.stringify({ id: nextId, at: Date.now() }))
    if (document.fullscreenElement && state.current.onSoft && !(recovery && RECOVER_HARD)) { state.current.onSoft(); return true }
    location.reload()
    return true
  }, [due, scheduled])

  return tryReload
}
