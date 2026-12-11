import { useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useCycle, useTv } from './tv'

const LINE = { en: 1.22, hi: 1.4, ta: 1.4 }

/** Whole sentences (or lines) with their trailing space. "50.00 mm" is not split: the dot needs a space after it. */
const sentences = (text) => text.match(/[\s\S]+?(?:[.!?।]+\s+|\n+|$)/g) || [text]

// Keeps a number with its unit and tolerance: "50.00 +/- 0.10 mm" never breaks across lines or pages.
const GLUE = '\u00A0' // no-break space
const JOIN = '\u2060' // invisible; stops the line break browsers allow after a hyphen
const keepMeasurements = (text) => text
  .replace(/ *(\+\/-|±) */g, (m, sign) => `${m.startsWith(' ') ? GLUE : ''}${sign}${JOIN}${m.endsWith(' ') ? GLUE : ''}`)
  .replace(/(\d[-–])(?=\d)/g, `$1${JOIN}`)
  .replace(/(\d) (?=(?:mm|cm|m|µm|um|kg|g|N|Nm|MPa|bar|%|°C?)(?![A-Za-z0-9]))/g, `$1${GLUE}`)

/** For a sentence that does not fit one page: the longest start that fits, ending at a comma if there is one in its second half. */
function firstPage(s, fits) {
  const stops = []
  for (const m of s.matchAll(/ +/g)) if (m.index + m[0].length < s.length) stops.push(m.index + m[0].length)
  let lo = 0, hi = stops.length
  while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (fits(s.slice(0, stops[mid - 1]).trim())) lo = mid; else hi = mid - 1 }
  if (!lo) return stops[0] || Math.max(1, Math.ceil(s.length / 2))
  const at = stops[lo - 1]
  for (let k = lo - 1; k >= 0 && stops[k] > at / 2; k--) if (/[,;:] +$/.test(s.slice(0, stops[k]))) return stops[k]
  return at
}

function pack(text, fits) {
  const queue = sentences(text)
  const pages = []
  let cur = ''
  while (queue.length) {
    if (fits((cur + queue[0]).trim())) { cur += queue.shift(); continue }
    if (cur.trim()) { pages.push(cur.trim()); cur = ''; continue }
    const s = queue[0]
    const at = firstPage(s, fits)
    pages.push(s.slice(0, at).trim())
    if (s.slice(at).trim()) queue[0] = s.slice(at)
    else queue.shift()
  }
  if (cur.trim()) pages.push(cur.trim())
  return pages
}

/**
 * Text that always fits its place and is never cut off. It uses the largest size between max and min that fits.
 * If even min is too large, the text becomes pages that change by themselves inside the same complaint slide.
 * `limit` caps the shown size (so two texts can match) and `onFit` reports the size found; `extra` sits beside the label.
 * Space: `lines` (at most that many lines), `cap` (at most that many px) or neither (the height left over).
 * whole: the text is NEVER split into pages (used for Hindi and Tamil). It uses the largest size from max down to min
 * that fits the space; if even min does not fit, the complete text wraps onto more lines and its block grows taller,
 * taking room from the flexible parts of the slide (the slide makes media narrower or fonts smaller if needed).
 */
export default function FitText({ id, text, lang = 'en', label, max, min, lines, cap, side = false, className = '', extra, limit, onFit, whole = false }) {
  const clean = useMemo(() => keepMeasurements((text || '').replace(/\r\n/g, '\n').replace(/[ \t]*\n\s*/g, '\n').trim()), [text])
  const box = useRef(null)
  const probe = useRef(null)
  const [fit, setFit] = useState(null)

  useLayoutEffect(() => {
    const measure = () => {
      const el = probe.current
      if (!box.current?.clientWidth) return
      const room = lines ? 0 : cap || box.current.clientHeight
      const fits = (str, size) => {
        el.style.fontSize = `${size}px`
        el.textContent = str
        const line = LINE[lang] * size
        return el.offsetHeight <= (lines ? lines * line : Math.max(room, line)) + 2
      }
      let size = max
      while (size > min && !fits(clean, size)) size -= 1
      const pages = whole || fits(clean, size) ? [clean] : pack(clean, (s) => fits(s, size))
      el.textContent = ''
      setFit((old) => (old && old.size === size && old.pages.join('\f') === pages.join('\f') ? old : { size, pages }))
    }
    measure()
    const ro = new ResizeObserver(measure)
    ro.observe(box.current)
    return () => ro.disconnect()
  }, [clean, lang, max, min, lines, cap, whole])

  useLayoutEffect(() => { if (fit) onFit?.(lang, fit.size) }, [fit?.size]) // eslint-disable-line react-hooks/exhaustive-deps

  const pages = fit?.pages || [clean]
  const size = Math.min(fit?.size || min, limit || Infinity)
  const paged = !whole && pages.length > 1
  const reserve = paged && (lines || cap) ? (lines ? Math.ceil(lines * LINE[lang] * size) : cap) : undefined
  return (
    <div className={`tv-text is-${lang} ${side ? 'is-side' : ''} ${lines || cap ? '' : 'is-fill'} ${whole ? 'is-whole' : ''} ${className}`} data-lang={lang}>
      {paged
        ? <Pages key={pages.length} id={id} pages={pages} label={label} extra={extra} box={box} style={{ fontSize: size, minHeight: reserve }} lang={lang} />
        : <><div className="tv-text-label"><span lang={lang}>{label}</span>{extra}</div>
            <div ref={box} className="tv-text-box"><p lang={lang} style={{ fontSize: size, lineHeight: LINE[lang] }}>{whole ? clean : pages[0]}</p></div></>}
      <div className="tv-text-probe"><span className="tv-text-label" /><div><p ref={probe} lang={lang} style={{ lineHeight: LINE[lang] }} /></div></div>
    </div>
  )
}

function Pages({ id, pages, label, extra, box, style, lang }) {
  const { touch } = useTv()
  const [i, setI] = useCycle(id, pages.length, { min: 5, max: 10 })
  return (
    <>
      <div className="tv-text-label">
        <span lang={lang}>{label}</span>
        <button type="button" className="tv-chip" aria-label={`Text page ${i + 1} of ${pages.length}. Show the next page`}
          onClick={() => { touch(); setI((i + 1) % pages.length) }}>{i + 1}/{pages.length} ›</button>
        {extra}
      </div>
      <div ref={box} className="tv-text-box" style={{ minHeight: style.minHeight }}>
        <p lang={lang} style={{ fontSize: style.fontSize, lineHeight: LINE[lang] }}>{pages[i]}</p>
      </div>
    </>
  )
}
