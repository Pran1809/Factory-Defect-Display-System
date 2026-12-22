// Loading the NEXT complaint's photos while the current one is on screen, so the next slide appears
// complete instead of filling in after it changes.
//
// Photos: downloaded and decoded in the background (the browser keeps them; the slide then shows them at once).
// Videos are NOT prepared in advance: a second, hidden video player can take the decoder away from the video that
// is playing, and many TVs have only one.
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

/** While complaint `index` is shown, get the next complaint's photos ready. */
export function usePreloadNext(list, index) {
  const next = list.length > 1 ? list[(index + 1) % list.length] : null
  const key = next ? `${next.id}:${next.updated_at}` : ''
  useEffect(() => {
    if (!next) return undefined
    const t = setTimeout(() => {
      for (const m of mediaOf(next)) {
        if (!m?.url) continue
        if (m.media_type !== 'video') warmPhoto(m.url)
      }
    }, START_AFTER_MS)
    return () => clearTimeout(t)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])
}
