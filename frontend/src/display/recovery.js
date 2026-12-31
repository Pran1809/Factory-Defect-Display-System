import { count, event, reloadReason } from './diagnostics'

/**
 * Automatic recovery of the TV page. When the screen keeps failing, a fresh page load is asked for; the reload
 * itself only happens at a safe moment (see reload.js: between two complaints, the server answering, the page
 * itself downloading) and never in a loop.
 *
 * A recovery is asked for when
 *   - videos failed (gave up) in RECOVER_VIDEOS showings in a row       ?recover_videos=N (default 3)
 *   - the page reported RECOVER_ERRORS errors within 10 minutes          ?recover_errors=N (default 5)
 *   - the complaint rotation did not move for RECOVER_STUCK_MIN minutes  ?recover_stuck_min=N (default 5)
 * Loop protection: at most RECOVER_PER_HOUR recovery reloads per hour and at least 10 minutes apart
 * (remembered on the TV across reloads).                                ?recover_per_hour=N (default 3)
 * ?recover=0 switches recovery off (the planned reload of reload.js still works).
 * ?recover_hard=1: a recovery is always a real page load, also in browser full-screen mode (which a real load
 * leaves); by default full-screen mode gets the screen rebuilt in place, as for the planned reload.
 */
const params = new URLSearchParams(location.search)
const num = (name, fallback, min) => {
  const n = Number(params.get(name))
  return params.has(name) && Number.isFinite(n) && n >= min ? n : fallback
}
export const RECOVER = params.get('recover') !== '0'
export const RECOVER_HARD = params.get('recover_hard') === '1'
export const RECOVER_VIDEOS = num('recover_videos', 3, 1)
export const RECOVER_ERRORS = num('recover_errors', 5, 1)
export const RECOVER_STUCK_MIN = num('recover_stuck_min', 5, 2)
export const RECOVER_PER_HOUR = num('recover_per_hour', 3, 1)
const MIN_GAP_MS = 10 * 60 * 1000
const ERROR_WINDOW_MS = 10 * 60 * 1000
const BUDGET_KEY = 'defect-display-recoveries'

let failedShowings = 0
let errorTimes = []
let pending = null

const history = () => { try { return JSON.parse(localStorage.getItem(BUDGET_KEY)) || [] } catch { return [] } }

/** Ask for a recovery reload (done at the next safe moment). */
export function requestRecovery(reason) {
  if (!RECOVER || pending) return
  pending = reason
  count('recoveryRequested')
  event('recoveryRequested', { reason })
}

/** The reason a recovery is waiting, or null. */
export function pendingRecovery() { return pending }

/** May a recovery reload happen now (loop protection)? */
export function recoveryAllowed() {
  if (!pending) return false
  const now = Date.now()
  const recent = history().filter((t) => now - t < 3600 * 1000)
  if (recent.length >= RECOVER_PER_HOUR || (recent.length && now - Math.max(...recent) < MIN_GAP_MS)) {
    if (!recoveryAllowed.noted) { recoveryAllowed.noted = true; count('recoveryHeldBack'); event('recoveryHeldBack', { reason: pending }) }
    return false
  }
  return true
}

/** Called right before the recovery reload (or in-place rebuild) is done. */
export function recoveryDone() {
  const now = Date.now()
  try { localStorage.setItem(BUDGET_KEY, JSON.stringify([...history().filter((t) => now - t < 3600 * 1000), now])) } catch { /* unavailable */ }
  reloadReason(`recovery:${pending}`)
  pending = null
  failedShowings = 0
  errorTimes = []
  recoveryAllowed.noted = false
}

/** A planned reload happened while a recovery was waiting: the fresh page covers both (no second reload). */
export function clearRecovery() {
  pending = null
  failedShowings = 0
  errorTimes = []
  recoveryAllowed.noted = false
}

/** A video gave up for this showing (all retries used). */
export function videoFailed(id) {
  failedShowings += 1
  count('videoGaveUp')
  event('videoGaveUp', { id, inARow: failedShowings })
  if (failedShowings >= RECOVER_VIDEOS) requestRecovery('video-failures')
}

/** A video played properly: the failures are no longer "in a row". */
export function videoOk() { failedShowings = 0 }

/** A page error (script error, crashed slide). */
export function pageError() {
  const now = Date.now()
  errorTimes = [...errorTimes.filter((t) => now - t < ERROR_WINDOW_MS), now]
  if (errorTimes.length >= RECOVER_ERRORS) requestRecovery('page-errors')
}

let listening = false
/** Script errors and unhandled promise errors count as page errors (photo and video load errors do not). */
export function startRecovery() {
  if (listening) return
  listening = true
  window.addEventListener('error', (e) => { if (!e.target || e.target === window || !e.target.tagName) pageError() }, true)
  window.addEventListener('unhandledrejection', () => pageError())
}
