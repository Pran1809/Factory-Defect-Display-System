import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import FitText from './FitText'
import Gallery from './Gallery'
import Logo from '../components/Logo'
import { useCycle, useTv } from './tv'

// ONE complaint = ONE slide: the header, every defective part, every photo and video, and English, Hindi and Tamil
// together. The layout depends on the content:
//   1 part              text left, large media right, Hindi and Tamil below
//   2 to 3 blocks       columns, each with its own media
//   4 blocks            2 x 2, each with its own media
//   more                part cards on the right, one very large gallery on the left that names the part it shows
//   no media at all     text cards using the whole screen
// (a block is a defective part, or the general photos and videos of the complaint)

const PER_PAGE = 6 // part cards visible together; more parts than that turn pages inside the slide
// Font sizes in px of the 1920x1080 canvas. English is always larger than Hindi and Tamil.
const SIZE = {
  single: { en: [60, 34], sub: [30, 24] },
  singleText: { en: [76, 34], sub: [32, 26] },
  // one part, no photos or videos, short / medium English: Hindi and Tamil fill the empty screen
  bareShort: { en: [100, 34], sub: [80, 26] },
  bareMedium: { en: [76, 34], sub: [48, 26] },
  cols2: { en: [40, 30], sub: [26, 22], cap: 225 },
  cols3: { en: [34, 28], sub: [24, 20], cap: 190 },
  quad: { en: [32, 26], sub: [22, 19] },
  cards: { en: [29, 23], sub: [21, 20] },
  text2: { en: [48, 30], sub: [27, 22] },
  text3: { en: [40, 27], sub: [24, 20] },
}
const isImage = (m) => m.media_type === 'image'
/** Smaller fonts for a slide whose complete texts do not fit otherwise (step 1 or 2; 0 = the normal sizes). */
const squeeze = (s, k) => (k <= 0 ? s : { ...s, en: [s.en[0], Math.max(18, s.en[1] - 4 * k)], sub: [Math.min(s.sub[0], 20 - k), 18 - k] })

/**
 * Gives part cards more room, in steps, until every card shows its complete English, Hindi and Tamil: after each
 * layout it looks for a card whose text spills out or whose English had to be split into pages, and if it finds one
 * it moves to the next level (the caller makes the media narrower at each level). Starts again for a new complaint.
 */
function useTextRoom(levels, key) {
  const ref = useRef(null)
  const [level, setLevel] = useState(0)
  useEffect(() => { setLevel(0) }, [key])
  useEffect(() => {
    const el = ref.current
    if (!el || level >= levels - 1) return
    let timer
    const check = () => {
      clearTimeout(timer)
      timer = setTimeout(() => {
        const tight = !!el.querySelector('.tv-text.is-en .tv-chip[aria-label^="Text page"]')
          || [...el.querySelectorAll('.tv-card')].some((card) => card.scrollHeight > card.clientHeight + 1)
        if (tight) setLevel((l) => Math.min(l + 1, levels - 1))
      }, 400)
    }
    check()
    const ro = new ResizeObserver(check)
    el.querySelectorAll('.tv-card, .tv-text').forEach((n) => ro.observe(n))
    return () => { clearTimeout(timer); ro.disconnect() }
  }, [level, levels, key])
  return [ref, level]
}
const partName = (p) => `PART ${p.number}${p.part_number ? ` · ${p.part_number}` : ''}`

export default function Slide({ c }) {
  const general = c.general_media || []
  const parts = c.parts
  const anyMedia = general.length > 0 || parts.some((p) => p.media.length)
  const blocks = parts.length + (general.length ? 1 : 0)
  let body
  if (parts.length === 1) body = <Single c={c} part={parts[0]} general={general} />
  else if (!anyMedia) body = <Cards c={c} text />
  else if (blocks <= 4) body = <Blocks c={c} general={general} blocks={blocks} />
  else body = <Cards c={c} general={general} />
  return (
    <div className="tv-slide fade-in" data-complaint={c.id}>
      <Header c={c} />
      <div className="tv-body">{body}</div>
    </div>
  )
}

function Header({ c }) {
  const l = c.legacy || {}
  const day = (iso) => (iso ? new Date(iso.length === 10 ? iso + 'T00:00:00' : iso).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' }) : null)
  const meta = [
    ['TAFE no.', c.notification_no && (c.notification_count > 1 ? `${c.notification_no} +${c.notification_count - 1}` : c.notification_no)],
    ['Type', c.notification_type_label],
    ['Repeat', c.repeat?.count_6m ? `${c.repeat.count_6m} earlier in 6 months` : null],
    ['Material', c.material], [c.source === 'tafe' ? 'Notified' : 'Inspected', day(c.inspection_date)], ['Published', day(c.published_at)], ['Supplied', l.quantity_supplied],
    ['Product ID', l.product_id], ['Part', c.plant ? l.part_name : null], ['Customer', l.customer_name], ['Drawing no.', l.drawing_number],
    ['Machine no.', l.machine_number], ['Batch no.', l.batch_number],
  ].filter(([, v]) => v !== null && v !== undefined && v !== '')
  const title = c.plant || l.part_name || 'Quality alert'
  return (
    <header className="tv-header">
      <Logo />
      <div className="tv-header-info">
        <div className="tv-title">
          {c.plant && <span className="tv-plantlabel">PLANT</span>}
          <h1 className={title.length > 24 ? 'is-long' : ''}>{title}</h1>
          <span className="tv-type">{c.complaint_type === 'multiple' || c.parts.length > 1 ? `MULTIPLE-PART: ${c.parts.length} DEFECTIVE ${c.parts.length === 1 ? 'PART' : 'PARTS'}` : 'SINGLE-PART'}</span>
          <span className="tv-code">{c.complaint_code}</span>
        </div>
        <dl className="tv-meta">{meta.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{String(v)}</dd></div>)}</dl>
      </div>
    </header>
  )
}

function PartHead({ part, multiple, small }) {
  return (
    <div className="tv-part-head">
      {multiple && <span className="tv-partchip">{small ? 'P' : 'PART '}{part.number}</span>}
      {part.part_number && <span className="tv-pn">{part.part_number}</span>}
      {part.defect_category && <span className="tv-cat">{part.defect_category}</span>}
      {part.quantity_rejected != null && <span className="tv-qty">{part.quantity_rejected} REJECTED</span>}
      {part.occurrences > 1 && <span className="tv-qty tv-repeat" title="Times TAFE reported this defect">REPORTED {part.occurrences}×</span>}
    </div>
  )
}

const English = ({ part, size, cap, extra, lines }) => <FitText extra={extra} id={`${part.id}-en`} label="English" text={part.description} max={size.en[0]} min={size.en[1]} cap={cap} lines={lines} />

/**
 * Hindi, then Tamil, each COMPLETE in one block (never split into pages): the same size for both, two lines when that
 * fits, otherwise a smaller size and, if needed, more lines. A language without approved text is left out.
 */
function Translations({ part, size, lines = 2 }) {
  const [found, setFound] = useState({})
  const onFit = useCallback((lang, value) => setFound((old) => (old[lang] === value ? old : { ...old, [lang]: value })), [])
  const limit = Math.min(part.hindi_text ? found.hi || 99 : 99, part.tamil_text ? found.ta || 99 : 99)
  return [['hi', 'हिंदी', part.hindi_text], ['ta', 'தமிழ்', part.tamil_text]].filter(([, , t]) => t).map(([lang, label, text]) => (
    <FitText key={lang} id={`${part.id}-${lang}`} lang={lang} label={label} text={text} max={size.sub[0]} min={size.sub[1]} lines={lines} side whole limit={limit} onFit={onFit} />
  ))
}

function Single({ part, general }) {
  const media = part.media.length > 0 || general.length > 0
  const [room, level] = useTextRoom(3, part.id)
  const n = part.description.length
  // No photos or videos: the screen below the English was empty. Hindi and Tamil then grow into it, as large as
  // the English leaves room for (English stays the largest text; FitText still shrinks anything that does not fit).
  const big = !media && level === 0 ? (n <= 90 ? SIZE.bareShort : n <= 180 ? SIZE.bareMedium : null) : null
  const size = squeeze(media ? SIZE.single : big || SIZE.singleText, level)
  // Short translations fit beside the media, which then gets the full height. Longer ones use the full width below.
  const short = media && Math.max((part.hindi_text || '').length, (part.tamil_text || '').length) <= 70
  const width = !media ? '100%' : n < 120 && !short ? 560 : n < 420 ? 680 : 800
  const both = part.media.length > 0 && general.length > 0
  return (
    <div ref={room} className={`tv-single ${big === SIZE.bareShort ? 'is-bare' : ''}`}>
      <div className="tv-single-top">
        <div className="tv-single-text" style={{ width }}>
          <PartHead part={part} />
          <English part={part} size={size} lines={big === SIZE.bareShort ? 2 : undefined} />
          {short && <Translations part={part} size={size} />}
        </div>
        {media && (
          <div className={`tv-single-media ${both ? 'is-two' : ''}`}>
            {part.media.length > 0 && <Gallery id={`p${part.id}`} items={part.media} title="Photos and videos of this part" side={!both} />}
            {general.length > 0 && <Gallery id={`c${part.id}`} items={general} title="General photos and videos" side={!both} />}
          </div>
        )}
      </div>
      {!short && <Translations part={part} size={size} lines={big === SIZE.bareMedium ? 3 : 2} />}
    </div>
  )
}

/** 2 to 4 blocks side by side, each part with its own media. */
function Blocks({ c, general, blocks }) {
  const quad = blocks === 4
  // 4 blocks: first the photos get narrower (steps 1-2), then the fonts smaller. 2-3 blocks: the fonts smaller.
  const [room, level] = useTextRoom(quad ? 5 : 3, c.id)
  const size = squeeze(quad ? SIZE.quad : blocks === 3 ? SIZE.cols3 : SIZE.cols2, quad ? level - 2 : level)
  return (
    <div ref={room} className={`tv-grid ${quad ? 'is-quad' : `is-cols-${blocks}`} room-${quad ? Math.min(level, 2) : 0}`}>
      {c.parts.map((p) => {
        const media = p.media.length > 0
        const gallery = media && <Gallery id={`p${p.id}`} items={p.media} title="Photos and videos" side={!quad} />
        return (
          <article key={p.id} className={`tv-card ${quad && media ? 'is-row' : ''}`} data-part={p.id}>
            {quad && gallery}
            <div className={`tv-card-text ${!quad && media ? 'has-media' : ''}`}>
              <PartHead part={p} multiple />
              {!quad && gallery}
              <English part={p} size={size} cap={!quad && media ? size.cap : undefined} />
              <Translations part={p} size={size} />
            </div>
          </article>
        )
      })}
      {general.length > 0 && <article className="tv-card is-general"><Gallery id={`c${c.id}`} items={general} title="General photos and videos" side={false} /></article>}
    </div>
  )
}

/**
 * Many parts: every part as a card. With media, one large gallery shows ONE part at a time, with that part's own
 * CORRECT and INCORRECT columns, and moves on to the next part by itself. Files of different parts are never mixed.
 */
function Cards({ c, general = [], text = false }) {
  const { touch } = useTv()
  // Steps when the complete texts do not fit: 1-3 the gallery gets narrower, 4-5 the fonts smaller, 6 fewer part
  // cards are shown together (the rest on the next page of this slide, as with more than 6 parts).
  const [room, level] = useTextRoom(7, c.id)
  const perPage = level >= 6 ? 3 : PER_PAGE
  const pages = Math.ceil(c.parts.length / perPage)
  const [page, setPage] = useCycle(`pages-${c.id}-${perPage}`, pages, { min: 7, max: 10 })
  const parts = c.parts.slice(page * perPage, (page + 1) * perPage)

  const groups = useMemo(() => {
    const out = parts.filter((p) => p.media.length).map((p) => ({ key: `p${p.id}`, partId: p.id, title: partName(p), items: p.media }))
    if (general.length) out.push({ key: 'general', partId: null, title: 'General photos and videos', items: general })
    return out
  }, [c, page]) // eslint-disable-line react-hooks/exhaustive-deps
  const [gi, setGi] = useCycle(`cards-media-${c.id}-${page}`, groups.length, { min: 6, max: 10 })
  const group = groups[gi]
  const shown = group?.partId ?? null

  const cols = text ? (parts.length === 2 || parts.length === 4 ? 2 : Math.min(3, parts.length)) : 2
  const size = squeeze(!text ? SIZE.cards : cols === 2 ? SIZE.text2 : SIZE.text3, Math.min(2, level - 3))
  const rows = Math.ceil((pages > 1 ? perPage : parts.length) / cols)
  const open = (p) => {
    const index = groups.findIndex((g) => g.partId === p.id)
    if (index >= 0) { touch(); setGi(index) }
  }
  return (
    <div ref={room} className={`tv-many ${groups.length ? '' : 'is-text'} room-${Math.min(level, 3)}`}>
      {group && <Gallery key={group.key} id={`m${c.id}-${group.key}`} items={group.items} title={group.title} />}
      <div className="tv-many-parts">
        {pages > 1 && (
          <nav className="tv-index" aria-label="All defective parts">
            {c.parts.map((p, n) => {
              const at = Math.floor(n / perPage)
              return <button type="button" key={p.id} className={at === page ? 'is-on' : ''} title={partName(p)} aria-label={`Show ${partName(p)}`}
                onClick={() => { touch(); setPage(at) }}>{c.parts.length <= 12 && p.part_number ? p.part_number : `P${p.number}`}</button>
            })}
          </nav>
        )}
        <div className="tv-cards" style={{ gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))`, gridTemplateRows: `repeat(${rows}, minmax(0, 1fr))` }}>
          {parts.map((p) => {
            const photos = p.media.filter(isImage).length
            const videos = p.media.length - photos
            return (
              <article key={p.id} className={`tv-card ${shown === p.id ? 'is-shown' : ''}`} data-part={p.id}>
                <div className="tv-card-text">
                  <PartHead part={p} multiple small={!text} />
                  <English part={p} size={size} extra={p.media.length > 0 && (
                      <button type="button" className="tv-chip" onClick={() => open(p)} aria-label={`Show photos and videos of ${partName(p)}`}>
                        {[photos && `${photos} photo${photos > 1 ? 's' : ''}`, videos && `${videos} video${videos > 1 ? 's' : ''}`].filter(Boolean).join(', ')} ›
                      </button>
                  )} />
                  <Translations part={p} size={size} />
                </div>
              </article>
            )
          })}
        </div>
      </div>
    </div>
  )
}
