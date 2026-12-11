import { useCallback, useMemo, useState } from 'react'
import FitText from './FitText'
import Gallery from './Gallery'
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
  cols2: { en: [40, 30], sub: [26, 22], cap: 225 },
  cols3: { en: [34, 28], sub: [24, 20], cap: 190 },
  quad: { en: [32, 26], sub: [22, 19] },
  cards: { en: [29, 23], sub: [21, 20] },
  text2: { en: [48, 30], sub: [27, 22] },
  text3: { en: [40, 27], sub: [24, 20] },
}
const isImage = (m) => m.media_type === 'image'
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
      {c.customer_requirements && (
        <FitText id={`${c.id}-req`} className="tv-req" side label="Customer requirements" text={c.customer_requirements} max={32} min={28} lines={2} />
      )}
      <div className="tv-body">{body}</div>
    </div>
  )
}

function Header({ c }) {
  const l = c.legacy || {}
  const day = (iso) => (iso ? new Date(iso.length === 10 ? iso + 'T00:00:00' : iso).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' }) : null)
  const meta = [
    ['Material', c.material], ['Inspected', day(c.inspection_date)], ['Published', day(c.published_at)], ['Supplied', l.quantity_supplied],
    ['Product ID', l.product_id], ['Part name', c.plant ? l.part_name : null], ['Customer', l.customer_name], ['Drawing no.', l.drawing_number],
    ['Machine no.', l.machine_number], ['Batch no.', l.batch_number],
  ].filter(([, v]) => v !== null && v !== undefined && v !== '')
  const title = c.plant || l.part_name || 'Quality alert'
  return (
    <header className="tv-header">
      <div className="tv-title">
        {c.plant && <span className="tv-plantlabel">PLANT</span>}
        <h1 className={title.length > 24 ? 'is-long' : ''}>{title}</h1>
        <span className="tv-type">{c.complaint_type === 'multiple' || c.parts.length > 1 ? `MULTIPLE-PART: ${c.parts.length} DEFECTIVE ${c.parts.length === 1 ? 'PART' : 'PARTS'}` : 'SINGLE-PART'}</span>
        <span className="tv-code">{c.complaint_code}</span>
      </div>
      <dl className="tv-meta">{meta.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{String(v)}</dd></div>)}</dl>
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
    </div>
  )
}

const English = ({ part, size, cap, extra }) => <FitText extra={extra} id={`${part.id}-en`} label="English" text={part.description} max={size.en[0]} min={size.en[1]} cap={cap} />

/** Hindi, then Tamil: always the same size, at most two lines each. A language without approved text is left out. */
function Translations({ part, size }) {
  const [found, setFound] = useState({})
  const onFit = useCallback((lang, value) => setFound((old) => (old[lang] === value ? old : { ...old, [lang]: value })), [])
  const limit = Math.min(part.hindi_text ? found.hi || 99 : 99, part.tamil_text ? found.ta || 99 : 99)
  return [['hi', 'हिंदी', part.hindi_text], ['ta', 'தமிழ்', part.tamil_text]].filter(([, , t]) => t).map(([lang, label, text]) => (
    <FitText key={lang} id={`${part.id}-${lang}`} lang={lang} label={label} text={text} max={size.sub[0]} min={size.sub[1]} lines={2} side limit={limit} onFit={onFit} />
  ))
}

function Single({ part, general }) {
  const media = part.media.length > 0 || general.length > 0
  const size = media ? SIZE.single : SIZE.singleText
  // Short translations fit beside the media, which then gets the full height. Longer ones use the full width below.
  const short = media && Math.max((part.hindi_text || '').length, (part.tamil_text || '').length) <= 70
  const n = part.description.length
  const width = !media ? '100%' : n < 120 && !short ? 560 : n < 420 ? 680 : 800
  const both = part.media.length > 0 && general.length > 0
  return (
    <div className="tv-single">
      <div className="tv-single-top">
        <div className="tv-single-text" style={{ width }}>
          <PartHead part={part} />
          <English part={part} size={size} />
          {short && <Translations part={part} size={size} />}
        </div>
        {media && (
          <div className={`tv-single-media ${both ? 'is-two' : ''}`}>
            {part.media.length > 0 && <Gallery id={`p${part.id}`} items={part.media} title="Photos and videos of this part" side={!both} />}
            {general.length > 0 && <Gallery id={`c${part.id}`} items={general} title="General photos and videos" side={!both} />}
          </div>
        )}
      </div>
      {!short && <Translations part={part} size={size} />}
    </div>
  )
}

/** 2 to 4 blocks side by side, each part with its own media. */
function Blocks({ c, general, blocks }) {
  const quad = blocks === 4
  const size = quad ? SIZE.quad : blocks === 3 ? SIZE.cols3 : SIZE.cols2
  return (
    <div className={`tv-grid ${quad ? 'is-quad' : `is-cols-${blocks}`}`}>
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

/** Many parts: every part as a card. With media, one large gallery shows the files of the visible parts in turn. */
function Cards({ c, general = [], text = false }) {
  const { touch } = useTv()
  const pages = Math.ceil(c.parts.length / PER_PAGE)
  const [page, setPage] = useCycle(`pages-${c.id}`, pages, { min: 7, max: 10 })
  const parts = c.parts.slice(page * PER_PAGE, (page + 1) * PER_PAGE)
  const [shown, setShown] = useState(null)
  const [pick, setPick] = useState(null)

  // First file of every part, then every second file, ... so each part is seen early. General media comes last.
  const items = useMemo(() => {
    const out = []
    const most = Math.max(0, ...parts.map((p) => p.media.length))
    for (let k = 0; k < most; k++) for (const p of parts) if (p.media[k]) out.push({ ...p.media[k], owner: partName(p), tag: `P${p.number}` })
    for (const m of general) out.push({ ...m, owner: 'General photos and videos', tag: 'All' })
    return out
  }, [c, page]) // eslint-disable-line react-hooks/exhaustive-deps

  const cols = text ? (parts.length === 2 || parts.length === 4 ? 2 : Math.min(3, parts.length)) : 2
  const size = !text ? SIZE.cards : cols === 2 ? SIZE.text2 : SIZE.text3
  const rows = Math.ceil((pages > 1 ? PER_PAGE : parts.length) / cols)
  const open = (p) => {
    const index = items.findIndex((m) => m.part_id === p.id)
    if (index >= 0) setPick({ index })
  }
  return (
    <div className={`tv-many ${items.length ? '' : 'is-text'}`}>
      {items.length > 0 && <Gallery compare={false} key={page} id={`m${c.id}-${page}`} items={items} title="Photos and videos" pick={pick} onShow={(m) => setShown(m?.part_id ?? null)} />}
      <div className="tv-many-parts">
        {pages > 1 && (
          <nav className="tv-index" aria-label="All defective parts">
            {c.parts.map((p, n) => {
              const at = Math.floor(n / PER_PAGE)
              return <button type="button" key={p.id} className={at === page ? 'is-on' : ''} title={partName(p)} aria-label={`Show ${partName(p)}`}
                onClick={() => { touch(); setPick(null); setPage(at) }}>{c.parts.length <= 12 && p.part_number ? p.part_number : `P${p.number}`}</button>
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
