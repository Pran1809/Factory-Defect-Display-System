import { useCallback, useEffect, useRef, useState } from 'react'

const CACHE_KEY = 'defect-display-feed-v2'
const readCache = () => { try { return JSON.parse(localStorage.getItem(CACHE_KEY)) } catch { return null } }
const writeCache = (d) => { try { localStorage.setItem(CACHE_KEY, JSON.stringify(d)) } catch { /* storage unavailable */ } }

/**
 * Published complaints for the TV. WebSocket pushes 'refresh' signals; polling is the fallback
 * (every 15 s while the socket is down, every 60 s as a safety net when it is up).
 */
export default function useFeed() {
  const [feed, setFeed] = useState(() => readCache())
  const [online, setOnline] = useState(true)
  const [live, setLive] = useState(false)
  const [checkedAt, setCheckedAt] = useState(null) // last successful contact with the server
  const versionRef = useRef(feed?.version)
  const inflight = useRef(null)

  const fetchFeed = useCallback(async () => {
    if (inflight.current) return inflight.current
    inflight.current = (async () => {
      try {
        const res = await fetch('/api/public/display', { cache: 'no-store' })
        if (!res.ok) throw new Error(String(res.status))
        const data = await res.json()
        setOnline(true)
        setCheckedAt(new Date())
        if (data.version !== versionRef.current) {
          versionRef.current = data.version
          setFeed(data)
          writeCache(data)
        }
      } catch {
        setOnline(false)
      } finally {
        inflight.current = null
      }
    })()
    return inflight.current
  }, [])

  // WebSocket with exponential back-off reconnect
  useEffect(() => {
    let ws, retry = 0, timer, closed = false
    const connect = () => {
      const proto = location.protocol === 'https:' ? 'wss' : 'ws'
      ws = new WebSocket(`${proto}://${location.host}/ws/display`)
      ws.onopen = () => { retry = 0; setLive(true); fetchFeed() }
      ws.onmessage = (e) => {
        try {
          const msg = JSON.parse(e.data)
          if (msg.type === 'refresh') fetchFeed()
          if (msg.type === 'ping') ws.send('ping')
        } catch { /* ignore malformed */ }
      }
      ws.onclose = () => {
        setLive(false)
        if (closed) return
        timer = setTimeout(connect, Math.min(30000, 1000 * 2 ** retry++))
      }
      ws.onerror = () => ws.close()
    }
    connect()
    return () => { closed = true; clearTimeout(timer); ws?.close() }
  }, [fetchFeed])

  // Polling fallback
  useEffect(() => {
    fetchFeed()
    const id = setInterval(fetchFeed, live ? 60000 : 15000)
    const onVisible = () => document.visibilityState === 'visible' && fetchFeed()
    document.addEventListener('visibilitychange', onVisible)
    return () => { clearInterval(id); document.removeEventListener('visibilitychange', onVisible) }
  }, [fetchFeed, live])

  return { feed, online, live, checkedAt }
}
