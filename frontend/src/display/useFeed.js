import { useCallback, useEffect, useRef, useState } from 'react'
import { count, event } from './diagnostics'

const CACHE_KEY = 'defect-display-feed-v2'
const readCache = () => { try { return JSON.parse(localStorage.getItem(CACHE_KEY)) } catch { return null } }
const writeCache = (d) => { try { localStorage.setItem(CACHE_KEY, JSON.stringify(d)) } catch { /* storage unavailable */ } }

export const DEFAULT_POLL_SECONDS = 60 // the server's TV_POLL_SECONDS overrides this
const RETRY_SECONDS = 15              // while the server cannot be reached
const MAX_SOCKET_FAILURES = 3         // live connection never opened this often in a row: stop trying (poll only)
const FEED_TIMEOUT_MS = 20 * 1000     // a feed request that hangs is given up (otherwise polling would wait for ever)

/**
 * Published complaints for the TV.
 * Polling is the main way: every TV_POLL_SECONDS (default 60 s), every 15 s while the server cannot be reached, and at
 * once when the page becomes visible again. A new complaint is noticed by the feed's version.
 * Where the server can push (the PC), a WebSocket announces changes at once. Where it cannot (Vercel: the feed says
 * live_updates false), no WebSocket is opened at all; if the feed does not say, the TV stops trying after
 * MAX_SOCKET_FAILURES attempts that never connected, instead of retrying forever.
 */
export default function useFeed() {
  const [feed, setFeed] = useState(() => readCache())
  const [online, setOnline] = useState(true)
  const [live, setLive] = useState(false)
  const [checkedAt, setCheckedAt] = useState(null) // last successful contact with the server
  const versionRef = useRef(feed?.version)
  const inflight = useRef(null)
  const wasOnline = useRef(true)

  const fetchFeed = useCallback(async () => {
    if (inflight.current) return inflight.current
    inflight.current = (async () => {
      const ctrl = typeof AbortController === 'function' ? new AbortController() : null
      const timer = ctrl && setTimeout(() => ctrl.abort(), FEED_TIMEOUT_MS)
      try {
        // no-cache: always asks the server, which answers 304 (no body) when nothing changed
        const res = await fetch('/api/public/display', { cache: 'no-cache', signal: ctrl?.signal })
        if (!res.ok) throw new Error(String(res.status))
        const data = await res.json()
        if (!wasOnline.current) event('online')
        wasOnline.current = true
        setOnline(true)
        setCheckedAt(new Date())
        if (data.version !== versionRef.current) {
          versionRef.current = data.version
          setFeed(data)
          writeCache(data)
        }
      } catch (e) {
        count(e?.name === 'AbortError' ? 'feedTimeout' : 'feedFail')
        if (wasOnline.current) event('offline', { msg: String(e?.name === 'AbortError' ? 'timeout' : e?.message || e).slice(0, 80) })
        wasOnline.current = false
        setOnline(false)
      } finally {
        clearTimeout(timer)
        inflight.current = null
      }
    })()
    return inflight.current
  }, [])

  // true / false from the server; undefined with an older server. null: no feed yet, so not known (wait for it).
  const liveAllowed = feed ? feed.settings?.live_updates : null
  const pollSeconds = Math.max(RETRY_SECONDS, Number(feed?.settings?.poll_seconds) || DEFAULT_POLL_SECONDS)

  // WebSocket (only where the server supports it), with back-off; gives up if it never connects.
  useEffect(() => {
    if (liveAllowed === null || liveAllowed === false || typeof WebSocket === 'undefined') { setLive(false); return undefined }
    let ws, retry = 0, failures = 0, timer, closed = false
    const connect = () => {
      let opened = false
      const proto = location.protocol === 'https:' ? 'wss' : 'ws'
      try { ws = new WebSocket(`${proto}://${location.host}/ws/display`) } catch { return }
      ws.onopen = () => { opened = true; retry = 0; failures = 0; setLive(true); fetchFeed() }
      ws.onmessage = (e) => {
        try {
          const msg = JSON.parse(e.data)
          if (msg.type === 'refresh') fetchFeed()
          if (msg.type === 'ping') ws.send('ping')
        } catch { /* ignore malformed */ }
      }
      ws.onclose = () => {
        setLive(false)
        ws.onopen = ws.onmessage = ws.onclose = ws.onerror = null // nothing keeps the old socket alive
        if (closed) return
        if (!opened && ++failures >= MAX_SOCKET_FAILURES) return // not available here: polling only
        timer = setTimeout(connect, Math.min(30000, 1000 * 2 ** retry++))
      }
      ws.onerror = () => ws.close()
    }
    connect()
    return () => {
      closed = true
      clearTimeout(timer)
      if (ws) { ws.onclose = null; ws.close() }
      setLive(false)
    }
  }, [fetchFeed, liveAllowed])

  // Polling: the normal interval while the server answers, faster only while it does not.
  useEffect(() => {
    const id = setInterval(fetchFeed, (online ? pollSeconds : RETRY_SECONDS) * 1000)
    return () => clearInterval(id)
  }, [fetchFeed, online, pollSeconds])

  useEffect(() => {
    fetchFeed()
    const onVisible = () => document.visibilityState === 'visible' && fetchFeed()
    document.addEventListener('visibilitychange', onVisible)
    return () => document.removeEventListener('visibilitychange', onVisible)
  }, [fetchFeed])

  return { feed, online, live, checkedAt }
}
