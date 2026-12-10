import { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { FittedImage } from '../components/PhotoMark'
import useFeed from '../display/useFeed'
import { Mark } from './Landing'
import '../styles/user.css'

// Public, read-only view of the live display data.
// It only calls the public feed (/api/public/display) and the live-update socket that /display uses.
// No login, no forms that change data, no links into /admin.

const fmtDate = (iso) => (iso ? new Date(iso.length === 10 ? iso + 'T00:00:00' : iso)
  .toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' }) : '')
const fmtTime = (d) => d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
const fmtWhen = (iso) => {
  if (!iso) return ''
  const mins = Math.round((Date.now() - new Date(iso).getTime()) / 60000)
  if (mins < 1) return 'just now'
  if (mins < 60) return `${mins} min ago`
  if (mins < 24 * 60) return `${Math.round(mins / 60)} h ago`
  return fmtDate(iso)
}
const num = (n) => (n == null ? '' : n.toLocaleString())
const rejectedOf = (c) => { const q = c.parts.filter((p) => p.quantity_rejected != null); return q.length ? q.reduce((n, p) => n + p.quantity_rejected, 0) : null }
const categoriesOf = (c) => [...new Set(c.parts.map((p) => p.defect_category).filter(Boolean))]

export default function UserDashboard() {
  const { feed, online, live, checkedAt } = useFeed()
  const complaints = feed?.complaints
  const [q, setQ] = useState('')
  const [category, setCategory] = useState('')
  const [sort, setSort] = useState('newest')
  const [open, setOpen] = useState(null)
  const [changed, setChanged] = useState({})
  const seen = useRef(null)

  // Mark complaints that appeared or changed since the page loaded, for one minute.
  useEffect(() => {
    if (!complaints) return
    const now = Object.fromEntries(complaints.map((c) => [c.id, c.updated_at]))
    if (seen.current) {
      const fresh = {}
      for (const [id, at] of Object.entries(now)) if (seen.current[id] !== at) fresh[id] = Date.now()
      if (Object.keys(fresh).length) setChanged((old) => ({ ...old, ...fresh }))
    }
    seen.current = now
  }, [complaints])
  useEffect(() => {
    const t = setInterval(() => setChanged((old) => Object.fromEntries(Object.entries(old).filter(([, t0]) => Date.now() - t0 < 60000))), 5000)
    return () => clearInterval(t)
  }, [])

  const stats = useMemo(() => buildStats(complaints || []), [complaints])

  const shown = useMemo(() => {
    const term = q.trim().toLowerCase()
    let list = (complaints || []).filter((c) => !category || categoriesOf(c).includes(category))
    if (term) {
      list = list.filter((c) => [c.complaint_code, c.plant, c.material, c.legacy.part_name, c.legacy.product_id, c.legacy.machine_number,
        c.legacy.batch_number, c.legacy.drawing_number, c.legacy.customer_name,
        ...c.parts.flatMap((p) => [p.part_number, p.defect_category, p.description])].some((v) => (v || '').toLowerCase().includes(term)))
    }
    const by = {
      newest: (a, b) => (b.published_at || '').localeCompare(a.published_at || ''),
      rejected: (a, b) => (rejectedOf(b) || 0) - (rejectedOf(a) || 0),
      code: (a, b) => a.complaint_code.localeCompare(b.complaint_code),
    }[sort]
    return [...list].sort(by)
  }, [complaints, q, category, sort])

  return (
    <div className="u-page">
      <header className="u-bar">
        <span className="u-brand"><Mark /> Defect Display</span>
        <span className={`u-conn ${!online ? 'is-off' : live ? 'is-live' : ''}`} role="status" aria-live="polite">
          <span className="u-conn-dot" aria-hidden="true" />
          {!online ? 'Offline, showing the last update' : live ? 'Live' : 'Updating automatically'}
          {checkedAt && <span className="u-checked">Last checked {fmtTime(checkedAt)}</span>}
        </span>
        <span className="u-spacer" />
        <Link to="/display" className="u-link">Open TV display</Link>
      </header>

      <main className="u-main">
        <section className="u-intro">
          <h1>Quality alerts on the factory floor</h1>
          <p>Every customer complaint currently shown on the factory screens, with its plant, defective parts, photos and videos. This page updates by itself.</p>
        </section>

        {!feed && <div className="u-empty" aria-busy="true">{online ? 'Loading live data…' : 'Cannot reach the server. This page will load as soon as the connection is back.'}</div>}

        {feed && (
          <>
            <section className="u-stats" aria-label="Summary">
              <Stat value={stats.active} label={stats.active === 1 ? 'active quality alert' : 'active quality alerts'} />
              <Stat value={num(stats.rejected)} label="parts rejected" tone="reject" />
              <Stat value={stats.rate == null ? 'n/a' : num(stats.supplied)} label="parts supplied" />
              <Stat value={stats.rate == null ? 'n/a' : `${stats.rate.toFixed(1)}%`} label="rejection rate" tone={stats.rate > 0 ? 'reject' : ''} />
              <Stat value={stats.latest ? fmtWhen(stats.latest) : 'n/a'} label="latest alert" small />
            </section>

            {stats.active > 0 && (
              <section className="u-breakdown">
                <Breakdown title="By defect category" rows={stats.byCategory} unit="rejected" onPick={setCategory} active={category} />
                {stats.byPlant.some((r) => r.key !== 'Not specified') && <Breakdown title="By plant" rows={stats.byPlant} unit="rejected" />}
              </section>
            )}

            {stats.active === 0 ? (
              <div className="u-empty">
                <svg width="64" height="64" viewBox="0 0 32 32" aria-hidden="true"><path d="M7 16.5l3.2 3.2L16 13" stroke="var(--pass)" strokeWidth="2.4" fill="none" strokeLinecap="round" strokeLinejoin="round" /><path d="M19 12l6 6M25 12l-6 6" stroke="var(--reject)" strokeWidth="2.4" strokeLinecap="round" /></svg>
                <h2>No active quality alerts</h2>
                <p>When a complaint is published to the factory display, it appears here automatically.</p>
              </div>
            ) : (
              <section aria-label="Active complaints">
                <div className="u-tools">
                  <input type="search" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search complaints"
                    placeholder="Search plant, part number, defect or complaint ID" />
                  <select value={category} onChange={(e) => setCategory(e.target.value)} aria-label="Defect category">
                    <option value="">All defect categories</option>
                    {stats.byCategory.filter((r) => r.key !== 'Not specified').map((r) => <option key={r.key} value={r.key}>{r.key}</option>)}
                  </select>
                  <select value={sort} onChange={(e) => setSort(e.target.value)} aria-label="Sort">
                    <option value="newest">Newest first</option>
                    <option value="rejected">Most parts rejected</option>
                    <option value="code">Complaint ID</option>
                  </select>
                </div>
                <p className="u-count">{shown.length === complaints.length ? `${shown.length} complaint${shown.length === 1 ? '' : 's'}` : `${shown.length} of ${complaints.length} complaints`}</p>
                {shown.length === 0 && <div className="u-empty small">No complaints match the search.</div>}
                <ul className="u-list">
                  {shown.map((c) => (
                    <ComplaintRow key={c.id} c={c} open={open === c.id} fresh={!!changed[c.id]}
                      onToggle={() => setOpen(open === c.id ? null : c.id)} />
                  ))}
                </ul>
              </section>
            )}
          </>
        )}
      </main>
      <footer className="u-foot">View only. Complaints are managed by the quality team.</footer>
    </div>
  )
}

function Stat({ value, label, tone = '', small }) {
  return (
    <div className={`u-stat ${tone ? 'is-' + tone : ''}`}>
      <span className={`u-stat-value ${small ? 'is-small' : ''}`}>{value}</span>
      <span className="u-stat-label">{label}</span>
    </div>
  )
}

function Breakdown({ title, rows, unit, onPick, active }) {
  const max = Math.max(1, ...rows.map((r) => r.rejected))
  return (
    <div className="u-bd">
      <h2>{title}</h2>
      <ul>
        {rows.slice(0, 6).map((r) => {
          const pickable = onPick && r.key !== 'Not specified'
          const body = (
            <>
              <span className="u-bd-name">{r.key}</span>
              <span className="u-bd-track"><span className="u-bd-fill" style={{ width: `${(r.rejected / max) * 100}%` }} /></span>
              <span className="u-bd-num">{num(r.rejected)} {unit}<span className="u-bd-sub">, {r.count} alert{r.count === 1 ? '' : 's'}</span></span>
            </>
          )
          return (
            <li key={r.key}>
              {pickable
                ? <button className={`u-bd-row ${active === r.key ? 'is-active' : ''}`} aria-pressed={active === r.key}
                    onClick={() => onPick(active === r.key ? '' : r.key)}>{body}</button>
                : <div className="u-bd-row">{body}</div>}
            </li>
          )
        })}
      </ul>
    </div>
  )
}

function ComplaintRow({ c, open, fresh, onToggle }) {
  const id = `c-${c.id}`
  const qty = rejectedOf(c)
  const cats = categoriesOf(c)
  const nums = c.parts.map((p) => p.part_number).filter(Boolean)
  const supplied = c.legacy.quantity_supplied
  const meta = [
    ['Plant', c.plant], ['Material', c.material], ['Inspected', fmtDate(c.inspection_date)],
    ['Product ID (earlier)', c.legacy.product_id], ['Part name (earlier)', c.legacy.part_name], ['Machine', c.legacy.machine_number],
    ['Customer', c.legacy.customer_name], ['Drawing', c.legacy.drawing_number], ['Batch', c.legacy.batch_number],
    ['Rejected', qty != null ? (supplied != null ? `${num(qty)} of ${num(supplied)}` : num(qty)) : null],
  ].filter(([, v]) => v)
  return (
    <li className={`u-item ${open ? 'is-open' : ''} ${fresh ? 'is-fresh' : ''}`}>
      <button className="u-head" aria-expanded={open} aria-controls={id} onClick={onToggle}>
        <span className="u-head-main">
          <span className="u-code">{c.complaint_code}{c.plant && <span className="u-plant">Plant {c.plant}</span>}</span>
          <span className="u-part">{c.legacy.part_name || (nums.length ? nums.join(', ') : 'Defective part')}</span>
          <span className="u-sub">{c.complaint_type === 'multiple' ? `${c.parts.length} defective parts` : 'Single part'}{nums.length && c.legacy.part_name ? `, part no. ${nums.join(', ')}` : ''}</span>
        </span>
        <span className="u-head-side">
          {cats.slice(0, 2).map((x) => <span key={x} className="u-tag is-reject">{x}</span>)}
          {qty != null && <span className="u-tag">{num(qty)} rejected</span>}
          <span className="u-tag is-live"><span className="u-dot" aria-hidden="true" />On display {fmtWhen(c.published_at)}</span>
          {fresh && <span className="u-tag is-new">Updated</span>}
          <span className="u-chev" aria-hidden="true" />
        </span>
      </button>
      {open && (
        <div className="u-body" id={id}>
          <dl className="u-meta">{meta.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>
          {c.customer_requirements && <section className="u-text"><section><h3>Customer requirements</h3><p className="u-pre">{c.customer_requirements}</p></section></section>}
          {c.parts.map((p) => (
            <section key={p.id} className="u-partblock">
              <h3>Part {p.number}{p.part_number ? `: ${p.part_number}` : ''}
                <span className="u-sub"> {[p.defect_category, p.quantity_rejected != null ? `${num(p.quantity_rejected)} rejected` : ''].filter(Boolean).join(', ')}</span></h3>
              <div className="u-text">
                <section><h3>Defect description</h3><p className="u-pre">{p.description}</p></section>
                {p.hindi_text && <section className="u-ta" lang="hi"><h3>हिंदी अनुवाद</h3><p className="u-pre">{p.hindi_text}</p></section>}
                {p.tamil_text && <section className="u-ta" lang="ta"><h3>தமிழ் விளக்கம்</h3><p className="u-pre">{p.tamil_text}</p></section>}
              </div>
              <MediaGroup items={p.media} />
            </section>
          ))}
          {(c.general_media || []).length > 0 && <section className="u-partblock"><h3>General photos and videos</h3><MediaGroup items={c.general_media} /></section>}
        </div>
      )}
    </li>
  )
}

function MediaGroup({ items }) {
  if (!items.length) return null
  return (
    <div className="u-pg-grid">
      {items.map((m) => (m.media_type === 'video'
        ? <video key={m.id} className="u-video" src={m.url} controls muted playsInline preload="metadata" />
        : (
          <a key={m.id} className="u-shot" href={m.url} target="_blank" rel="noreferrer" aria-label="Open photograph full size">
            {m.label ? <FittedImage src={m.url} alt="" kind={m.label} badgeSize="auto" /> : <img className="u-img" src={m.url} alt="" loading="lazy" />}
          </a>
        )))}
    </div>
  )
}

function buildStats(list) {
  let rejected = 0, supplied = 0, rejForRate = 0, latest = null
  const cat = {}, plant = {}
  const add = (bucket, key, q, count) => {
    bucket[key] = bucket[key] || { key, count: 0, rejected: 0 }
    bucket[key].count += count
    bucket[key].rejected += q
  }
  for (const c of list) {
    const q = rejectedOf(c) || 0
    rejected += q
    if (c.legacy.quantity_supplied != null) { supplied += c.legacy.quantity_supplied; rejForRate += q }
    if (c.published_at && (!latest || c.published_at > latest)) latest = c.published_at
    add(plant, c.plant || 'Not specified', q, 1)
    for (const p of c.parts) add(cat, p.defect_category || 'Not specified', p.quantity_rejected || 0, 1)
  }
  const order = (o) => Object.values(o).sort((a, b) => b.rejected - a.rejected || b.count - a.count)
  return {
    active: list.length, rejected, supplied, latest,
    rate: supplied > 0 ? (rejForRate / supplied) * 100 : null,
    byCategory: order(cat), byPlant: order(plant),
  }
}
