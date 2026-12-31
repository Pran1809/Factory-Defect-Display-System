// Loading the NEXT complaint's photos while the current one is on screen, so the next slide appears
// complete instead of filling in after it changes.
//
// ?preload=light (default): the next complaint's photos are DOWNLOADED in the background but not unpacked in
//   advance; only that one complaint's photos are held, and they are let go a few seconds after it is shown.
//   Nothing is preloaded while a video is starting or waiting for data (it gets the connection first).
// ?preload=full: the earlier behaviour (photos also unpacked in advance, the last 24 kept).
// ?preload=off: nothing is loaded in advance.
// Videos are NOT prepared in advance: a second, hidden video player can take the decoder away from the video that
// is playing, and many TVs have only one.
import { useEffect } from 'react'

const MODE = (() => {
  const m = new URLSearchParams(location.search).get('preload')
  return m === 'full' || m === 'off' ? m : 'light'
})()
const START_AFTER_MS = 3000   // the photos already on screen get the connection first
const KEEP = 24               // full mode: photos kept warm
const RELEASE_AFTER_MS = 5000 // light mode: the shown slide's own <img> elements have the photos by then
const VIDEO_WAIT_MS = 2000    // light mode: a busy video is asked again after this
const VIDEO_WAIT_TRIES = 5

const warm = new Map()        // full mode: url -> Image, so a downloaded photo is not thrown away before it is shown
const held = new Set()        // light mode: the Images of the next complaint (and of the one just shown, briefly)

function mediaOf(c) {
  if (!c) return []
  return [...(c.parts || []).flatMap((p) => p.media || []), ...(c.general_media || [])]
}

function warmPhoto(url) {
  if (warm.has(url)) { const img = warm.get(url); warm.delete(url); warm.set(url, img); return }
  const img = new Image()
  img.decoding = 'async'
  img.src = url
  img.decode?.().catch(() => {})
  warm.set(url, img)
  while (warm.size > KEEP) warm.delete(warm.keys().next().value)
}

/** Let go of an Image: a download still running is stopped, a finished one is left to the browser to free. */
function release(img) {
  held.delete(img)
  if (!img.complete) img.removeAttribute('src')
}

/** A video on screen is starting or waiting for data. */
function videoBusy() {
  return [...document.querySelectorAll('video')].some((v) => !v.paused && v.readyState < 3)
}

/** Forget every photo kept in advance (used when the whole screen is rebuilt). */
export function releaseWarm() {
  warm.clear()
  ;[...held].forEach(release)
}

/** While complaint `index` is shown, get the next complaint's photos ready. */
export function usePreloadNext(list, index) {
  const next = list.length > 1 ? list[(index + 1) % list.length] : null
  const key = next ? `${next.id}:${next.updated_at}` : ''
  useEffect(() => {
    if (!next || MODE === 'off') return undefined
    const urls = mediaOf(next).filter((m) => m?.url && m.media_type !== 'video').map((m) => m.url)
    if (MODE === 'full') {
      const t = setTimeout(() => urls.forEach(warmPhoto), START_AFTER_MS)
      return () => clearTimeout(t)
    }
    const mine = []
    let tries = 0, t
    const go = () => {
      if (videoBusy() && tries++ < VIDEO_WAIT_TRIES) { t = setTimeout(go, VIDEO_WAIT_MS); return }
      for (const url of urls) {
        const img = new Image()
        img.decoding = 'async'
        img.src = url
        held.add(img)
        mine.push(img)
      }
    }
    t = setTimeout(go, START_AFTER_MS)
    return () => {
      clearTimeout(t)
      setTimeout(() => mine.forEach(release), RELEASE_AFTER_MS)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])
}
