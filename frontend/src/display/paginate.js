// Builds the slides of one complaint for the TV. Nothing is ever dropped:
//   - parts that fit legibly share a slide (up to 3 columns); the rest go to more slides
//   - text that does not fit one part's area is split over more slides at a readable size
//   - media is paged (4 photos, or 1 video, per page); extra pages become extra slides
// All measuring uses the same markup and CSS as the visible slide (see PartInfo in Display.jsx).

export const SECTION_LABEL = {
  desc: 'Defect description',
  requirements: 'Customer requirements',
  hi: 'हिंदी अनुवाद',
  ta: 'தமிழ் விளக்கம்',
}
const SECTION_CLASS = { desc: 'tv-sec-en', requirements: 'tv-sec-en', hi: 'tv-sec-hi', ta: 'tv-sec-ta' }
export const sectionClass = (s) => SECTION_CLASS[s] || 'tv-sec-en'
export const sectionLang = (s) => (s === 'hi' || s === 'ta' ? s : undefined)

export const CANVAS_W = 1840        // usable width inside the stage padding
export const COL_GAP = 24
export const MAX_COLS = 3
export const MEDIA_PAGE_IMAGES = 4  // photos per media page (each shown a few seconds)
const SIZES = { single: { max: 44, min: 28 }, multi: { max: 34, min: 26 }, split: 30 }

/** Paragraph units in reading order for one part: English description, requirements (first part only), translation. */
export function partUnits(c, part, index, lang) {
  const units = []
  const add = (sec, text) => {
    (text || '').replace(/\r\n/g, '\n').split(/\n+/).map((p) => p.trim()).filter(Boolean).forEach((p) => units.push({ sec, text: p }))
  }
  add('desc', part.description)
  if (index === 0) add('requirements', c.customer_requirements)
  if (lang) add(lang, lang === 'hi' ? part.hindi_text : part.tamil_text)
  return units
}

export function groupUnits(units, prevSec) {
  const groups = []
  for (const u of units) {
    const last = groups[groups.length - 1]
    if (last && last.sec === u.sec) last.paras.push(u)
    else groups.push({ sec: u.sec, paras: [u], cont: groups.length === 0 && prevSec === u.sec })
  }
  return groups
}

/** Photos in groups of up to 4, every video on its own page. An empty list gives one empty page. */
export function mediaPages(media) {
  const pages = []
  let imgs = []
  for (const m of media || []) {
    if (m.media_type === 'video') {
      if (imgs.length) { pages.push(imgs); imgs = [] }
      pages.push([m])
    } else {
      imgs.push(m)
      if (imgs.length === MEDIA_PAGE_IMAGES) { pages.push(imgs); imgs = [] }
    }
  }
  if (imgs.length) pages.push(imgs)
  return pages.length ? pages : [[]]
}

// ---- measuring ------------------------------------------------------------

/** Mirrors <PartInfo>: same classes, same structure. */
function render(el, item, units, size, prevSec, multiple) {
  el.style.setProperty('--tv-text', `${size}px`)
  el.replaceChildren()
  const head = document.createElement('div')
  head.className = 'tv-info-head'
  const bits = []
  if (multiple) bits.push(['tv-partchip', `PART ${item.index + 1}`])
  if (item.part.part_number) bits.push(['tv-pn', item.part.part_number])
  if (item.part.defect_category) bits.push(['tv-cat', item.part.defect_category])
  if (item.part.quantity_rejected != null) bits.push(['tv-qty', `${item.part.quantity_rejected} REJECTED`])
  for (const [cls, text] of bits) { const s = document.createElement('span'); s.className = cls; s.textContent = text; head.appendChild(s) }
  if (bits.length) el.appendChild(head)
  for (const g of groupUnits(units, prevSec)) {
    const sec = document.createElement('section')
    sec.className = `tv-sec ${sectionClass(g.sec)}`
    const h = document.createElement('h3')
    h.className = 'tv-sec-head'
    h.textContent = SECTION_LABEL[g.sec] + (g.cont ? ' (continued)' : '')
    sec.appendChild(h)
    for (const p of g.paras) {
      const e = document.createElement('p')
      e.className = 'tv-p' + (p.text.startsWith('•') ? ' tv-bullet' : '')
      if (sectionLang(g.sec)) e.lang = sectionLang(g.sec)
      e.textContent = p.text
      sec.appendChild(e)
    }
    el.appendChild(sec)
  }
}

const fitSize = (el, item, units, width, maxH, max, min, multiple) => {
  el.style.width = `${width}px`
  for (let size = max; size >= min; size -= 2) {
    render(el, item, units, size, null, multiple)
    if (el.scrollHeight <= maxH) return size
  }
  return 0
}

function splitUnit(u) {
  const sentences = (u.text.match(/.+?(?:[.!?।]+(?=\s|$)|$)/g) || [u.text]).map((t) => t.trim()).filter(Boolean)
  if (sentences.length > 1) return sentences.map((t) => ({ ...u, text: t }))
  const words = u.text.split(/\s+/)
  const half = Math.ceil(words.length / 2)
  return [{ ...u, text: words.slice(0, half).join(' ') }, { ...u, text: words.slice(half).join(' ') }]
}

/** Text pages for ONE part shown alone: one page if it fits, otherwise several at a readable size. */
function singlePages(el, item, units, width, maxH) {
  const { max, min } = SIZES.single
  const size = fitSize(el, item, units, width, maxH, max, min, item.multiple)
  if (size) return [{ units, size, prevSec: null }]
  const split = SIZES.split
  const queue = [...units]
  const pages = []
  let current = [], prevSec = null, guard = 0
  el.style.width = `${width}px`
  while (queue.length && guard++ < 5000) {
    render(el, item, [...current, queue[0]], split, prevSec, item.multiple)
    if (el.scrollHeight <= maxH) current.push(queue.shift())
    else if (current.length) { pages.push({ units: current, size: split, prevSec }); prevSec = current[current.length - 1].sec; current = [] }
    else {
      const parts = splitUnit(queue[0])
      if (parts.length < 2 || parts.some((p) => !p.text)) { current.push(queue.shift()); continue }
      queue.splice(0, 1, ...parts)
    }
  }
  if (current.length) pages.push({ units: current, size: split, prevSec })
  let best = split
  for (let s = max; s > split; s -= 2) {
    if (pages.every((p) => { render(el, item, p.units, s, p.prevSec, item.multiple); return el.scrollHeight <= maxH })) { best = s; break }
  }
  return pages.map((p) => ({ ...p, size: best }))
}

/** Column geometry for n parts side by side. */
export function geometry(n, hasMedia, bodyH) {
  if (n === 1) return hasMedia ? { infoW: 740, infoH: bodyH, mediaH: bodyH } : { infoW: 1500, infoH: bodyH, mediaH: 0 }
  const colW = Math.floor((CANVAS_W - COL_GAP * (n - 1)) / n)
  const mediaH = Math.round(bodyH * (n === 2 ? 0.58 : 0.56))
  return { infoW: colW, infoH: bodyH - mediaH - 12, mediaH, colW }
}

/**
 * Slides of one complaint for one language (lang null = English only).
 * A slide: { key, lang, cols:[{ part, index, page, media, mediaPageNo, mediaPageCount }], n, bodyH }
 */
export function buildSlides(el, c, lang, bodyH) {
  const items = c.parts.map((part, index) => ({
    part, index, multiple: c.parts.length > 1, hasMedia: part.media.length > 0, pages: mediaPages(part.media),
    units: partUnits(c, part, index, lang),
  }))
  const fitsTogether = (arr) => {
    const n = arr.length
    const sizes = []
    for (const it of arr) {
      const g = geometry(n, it.hasMedia, bodyH)
      const { max, min } = n === 1 ? SIZES.single : SIZES.multi
      const s = fitSize(el, it, it.units, g.infoW, g.infoH, max, min, it.multiple)
      if (!s) return null
      sizes.push(s)
    }
    return sizes
  }
  const groups = []
  let cur = []
  for (const it of items) {
    if (cur.length && cur.length < MAX_COLS && fitsTogether([...cur, it])) cur.push(it)
    else { if (cur.length) groups.push(cur); cur = [it] }
  }
  if (cur.length) groups.push(cur)

  const slides = []
  groups.forEach((group, gi) => {
    const n = group.length
    let textPages
    if (n === 1) {
      const it = group[0]
      const g = geometry(1, it.hasMedia, bodyH)
      textPages = [singlePages(el, it, it.units, g.infoW, g.infoH)]
    } else {
      const sizes = fitsTogether(group)
      const size = Math.min(...sizes)
      textPages = group.map((it) => [{ units: it.units, size, prevSec: null }])
    }
    const count = Math.max(...group.map((it, k) => Math.max(textPages[k].length, it.pages.length)))
    for (let k = 0; k < count; k++) {
      slides.push({
        key: `${c.id}-${lang || 'en'}-${gi}-${k}`, lang, n, bodyH, general: false,
        cols: group.map((it, j) => ({
          part: it.part, index: it.index, multiple: it.multiple,
          page: textPages[j][k % textPages[j].length],
          media: it.pages[k % it.pages.length], mediaPageNo: (k % it.pages.length) + 1, mediaPageCount: it.pages.length,
        })),
      })
    }
  })
  return slides
}

/** Slides for complaint-level photos and videos (shown once, after the language slides). */
export function generalSlides(c, bodyH) {
  const pages = mediaPages(c.general_media || [])
  if (!(c.general_media || []).length) return []
  return pages.map((media, k) => ({
    key: `${c.id}-general-${k}`, lang: null, n: 1, bodyH, general: true,
    cols: [{ part: null, index: 0, multiple: false, page: null, media, mediaPageNo: k + 1, mediaPageCount: pages.length }],
  }))
}
