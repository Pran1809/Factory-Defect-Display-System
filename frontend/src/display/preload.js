// Loading the NEXT complaint's photos and videos while the current one is on screen, so the next slide appears
// complete instead of filling in after it changes.
//
// Photos: downloaded and decoded in the background (the browser keeps them; the slide then shows them at once).
// Videos: only the start is prepared (the link and the video's index, "metadata"), never the whole file: whole
// videos would take the TV browser's memory, which is what made the Silk browser close before.
import { useEffect } from 'react'

const START_AFTER_MS = 3000   // the photos already on screen get the connection first
const KEEP = 24               // photos kept warm (the current and next slides' photos fit easily)

const warm = new Map()        // url -> Image, so a downloaded photo is not thrown away before it is shown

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

const videosDone = new Map()   // url -> when it was prepared; again after 20 min (the storage link renews)
function warmVideo(url) {
  const at = videosDone.get(url)
  if (at && Date.now() - at < 20 * 60 * 1000) return
  videosDone.set(url, Date.now())
  if (videosDone.size > 200) videosDone.delete(videosDone.keys().next().value)
  const v = document.createElement('video')
  v.muted = true
  v.preload = 'metadata'
  let timer
  const release = () => { clearTimeout(timer); v.removeAttribute('src'); v.load() }  // frees the decoder at once
  v.addEventListener('loadedmetadata', release, { once: true })
  v.addEventListener('error', release, { once: true })
  timer = setTimeout(release, 15000)
  v.src = url
}

/** While complaint `index` is shown, get the next complaint's media ready. */
export function usePreloadNext(list, index) {
  const next = list.length > 1 ? list[(index + 1) % list.length] : null
  const key = next ? `${next.id}:${next.updated_at}` : ''
  useEffect(() => {
    if (!next) return undefined
    const t = setTimeout(() => {
      for (const m of mediaOf(next)) {
        if (!m?.url) continue
        if (m.media_type === 'video') warmVideo(m.url)
        else warmPhoto(m.url)
      }
    }, START_AFTER_MS)
    return () => clearTimeout(t)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])
}
