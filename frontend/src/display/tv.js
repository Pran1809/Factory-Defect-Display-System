import { createContext, useContext, useEffect, useRef, useState } from 'react'

// Shared pieces of the worker TV: timing, the "worker is using the screen" state, and resume positions.

export const SLIDE_SECONDS = 20 // one complaint, all languages together
const params = new URLSearchParams(location.search)
export const EMBED = params.get('embed') === '1'
export const SPEED = Math.min(4, Math.max(0.25, Number(params.get('speed')) || 1))

/**
 * held:   a worker touched a gallery, a video or a page button; everything that moves by itself stops
 * touch:  report such an interaction (restarts the complaint's 20 seconds)
 * engage / release: a worker is playing a video (the complaint waits for it)
 * slot:   the one video that may start by itself; many TVs can only decode one at a time
 */
export const TvContext = createContext(null)
export const useTv = () => useContext(TvContext)

// Where long galleries, texts and videos stopped. They continue there the next time the complaint is shown,
// so every file and every page gets its turn even when 20 seconds are not enough for all of them.
const memory = new Map()
export const recall = (key) => memory.get(key) || 0
export const remember = (key, value) => { memory.set(key, value) }
export const forget = () => { memory.clear() }

const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v))

/**
 * Index that moves by itself through `count` items while nobody is using the screen.
 * If one round fits in the 20 seconds it starts at the first item, otherwise it continues where it stopped.
 */
export function useCycle(key, count, { min, max, wait = false, resume = false }) {
  const { held } = useTv()
  const dwell = clamp(SLIDE_SECONDS / Math.max(1, count), min, max)
  const long = resume || dwell * count > SLIDE_SECONDS + 0.5
  const [index, setIndex] = useState(() => (long ? recall(key) : 0))
  const current = count ? index % count : 0
  useEffect(() => {
    if (held || wait || count < 2) return
    const t = setTimeout(() => setIndex((current + 1) % count), dwell * SPEED * 1000)
    return () => clearTimeout(t)
  }, [held, wait, count, current, dwell])
  const last = useRef({})
  last.current = { current, wait, count }
  // A video that was still playing has had its turn: the next showing starts with the file after it.
  useEffect(() => () => {
    const l = last.current
    remember(key, l.count ? (l.current + (l.wait ? 1 : 0)) % l.count : 0)
  }, [key])
  return [current, setIndex]
}
