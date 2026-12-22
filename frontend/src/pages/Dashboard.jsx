import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, fmtDate, apiCached } from '../api'
import AdminShell from '../components/AdminShell'
import { ConfirmDialog } from '../components/Modal'
import PreviewModal from '../components/PreviewModal'
import { StatusPill, TamilPill, TranslationPill } from '../components/Status'
import { useToast } from '../components/Toast'
const TABS = [
  ['active', 'All', (s) => s.total - s.archived],
  ['published', 'On display', (s) => s.published],
  ['pending', 'Pending', (s) => s.pending],
  ['archived', 'Archived', (s) => s.archived],
]

const fmtDay = (iso) => new Date(iso + 'T00:00:00').toLocaleDateString('en-GB', { day: 'numeric', month: 'short' })

export default function Dashboard() {
  const toast = useToast()
  const navigate = useNavigate()
  const [stats, setStats] = useState(null)
  const [filters, setFilters] = useState({ status: 'active', q: '', category: '', plant: '', date_from: '', date_to: '', sort: 'updated', source: '', needs_photos: '', conflicts: '', auto_approved: '' })
  const [query, setQuery] = useState('')
  const [page, setPage] = useState(1)
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [categories, setCategories] = useState([])
  const [plants, setPlants] = useState([])
  const [preview, setPreview] = useState(null)
  const [confirm, setConfirm] = useState(null)
  const [busy, setBusy] = useState(false)
  const searchTimer = useRef(null)

  const load = useCallback(async () => {
    const params = new URLSearchParams({ page, page_size: 25 })
    Object.entries(filters).forEach(([k, v]) => v && params.set(k, v))
    try {
      const [list, s] = await Promise.all([api(`/api/admin/complaints?${params}`), api('/api/admin/stats')])
      setData(list); setStats(s); setError('')
    } catch (e) {
      setError(e.message)
    }
  }, [filters, page])

  useEffect(() => { load() }, [load])
  useEffect(() => { apiCached('/api/admin/defect-categories').then(setCategories).catch(() => {}); apiCached('/api/admin/plants').then(setPlants).catch(() => {}) }, [])

  const setFilter = (k, v) => { setPage(1); setFilters((f) => ({ ...f, [k]: v })) }
  const onSearch = (v) => {
    setQuery(v)
    clearTimeout(searchTimer.current)
    searchTimer.current = setTimeout(() => setFilter('q', v.trim()), 300)
  }

  const run = async (row, action) => {
    const labels = { publish: 'Published to the display', unpublish: 'Removed from the display', archive: 'Archived', restore: 'Restored' }
    try {
      await api(`/api/admin/complaints/${row.id}/${action}`, { method: 'POST' })
      toast(labels[action])
      load()
    } catch (e) {
      if (e.body?.blockers) {
        toast(`${row.complaint_code} cannot be published yet. Open the preview to see what is missing.`, 'error')
        setPreview(row.id)
      } else toast(e.message, 'error')
    }
  }

  const doDelete = async () => {
    setBusy(true)
    try {
      await api(`/api/admin/complaints/${confirm.id}`, { method: 'DELETE' })
      toast(`${confirm.complaint_code} deleted`)
      setConfirm(null)
      load()
    } catch (e) {
      toast(e.message, 'error')
    } finally {
      setBusy(false)
    }
  }

  const filtersActive = filters.q || filters.category || filters.plant || filters.date_from || filters.date_to || filters.source || filters.needs_photos || filters.conflicts || filters.auto_approved
  const pages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1

  return (
    <AdminShell actions={<Link to="/admin/complaints/new" className="btn btn-primary">New complaint</Link>}>
      <div className="dash-head">
        <h1>Complaints</h1>
        {stats && <p className="muted">{stats.total} in total, {stats.published} on the factory display now.</p>}
      </div>

      <div className="tabs" role="tablist" aria-label="Filter by status">
        {TABS.map(([key, label, count]) => (
          <button key={key} role="tab" aria-selected={filters.status === key}
            className={`tab ${filters.status === key ? 'is-active' : ''}`} onClick={() => setFilter('status', key)}>
            {label}<span className="tab-count">{stats ? count(stats) : '–'}</span>
          </button>
        ))}
      </div>

      <div className="toolbar">
        <input type="search" className="search" placeholder="Search complaint ID, TAFE no., plant, part number or defect"
          value={query} onChange={(e) => onSearch(e.target.value)} aria-label="Search complaints" />
        <select value={filters.category} onChange={(e) => setFilter('category', e.target.value)} aria-label="Defect category">
          <option value="">All defect categories</option>
          {categories.map((c) => <option key={c}>{c}</option>)}
        </select>
        <select value={filters.plant} onChange={(e) => setFilter('plant', e.target.value)} aria-label="Plant">
          <option value="">All plants</option>
          {plants.map((c) => <option key={c}>{c}</option>)}
        </select>
        <label className="date-filter"><span>Inspected from</span>
          <input type="date" value={filters.date_from} onChange={(e) => setFilter('date_from', e.target.value)} /></label>
        <label className="date-filter"><span>to</span>
          <input type="date" value={filters.date_to} onChange={(e) => setFilter('date_to', e.target.value)} /></label>
        <select value={filters.source} onChange={(e) => setFilter('source', e.target.value)} aria-label="Source">
          <option value="">All sources</option>
          <option value="tafe">From TAFE Channel</option>
          <option value="manual">Entered by hand</option>
        </select>
        <label className="check-filter"><input type="checkbox" checked={!!filters.needs_photos} onChange={(e) => setFilter('needs_photos', e.target.checked ? 'true' : '')} /> Waiting for photos</label>
        <label className="check-filter" title="Hindi or Tamil was approved automatically. Glance through them once a day."><input type="checkbox" checked={!!filters.auto_approved} onChange={(e) => setFilter('auto_approved', e.target.checked ? 'true' : '')} /> Hindi/Tamil approved automatically</label>
        <label className="check-filter"><input type="checkbox" checked={!!filters.conflicts} onChange={(e) => setFilter('conflicts', e.target.checked ? 'true' : '')} /> TAFE changed an edited field</label>
        <select value={filters.sort} onChange={(e) => setFilter('sort', e.target.value)} aria-label="Sort">
          <option value="updated">Recently updated</option>
          <option value="created">Recently created</option>
          <option value="inspection">Inspection date</option>
          <option value="code">Complaint ID</option>
        </select>
        {filtersActive && <button className="link-btn" onClick={() => { setQuery(''); setFilters((f) => ({ ...f, q: '', category: '', plant: '', date_from: '', date_to: '', source: '', needs_photos: '', conflicts: '', auto_approved: '' })) }}>Clear filters</button>}
      </div>

      {error && <div className="callout callout-reject" role="alert">{error} <button className="link-btn" onClick={load}>Retry</button></div>}

      {data && data.items.length === 0 && (
        <div className="empty">
          {filtersActive || filters.status !== 'active'
            ? <p>No complaints match these filters.</p>
            : <><p>No complaints yet. Run the TAFE sync to bring in rejections automatically, or create one by hand.</p>
                <Link to="/admin/sync" className="btn">Open TAFE sync</Link>
                <Link to="/admin/complaints/new" className="btn btn-primary">New complaint</Link></>}
        </div>
      )}

      {data && data.items.length > 0 && (
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th>Complaint</th><th>Plant</th><th>Parts</th><th>Inspected</th>
                <th>Media</th><th>Status</th><th><span className="sr-only">Actions</span></th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((r) => (
                <tr key={r.id} onDoubleClick={() => navigate(`/admin/complaints/${r.id}`)}>
                  <td data-label="Complaint">
                    <Link to={`/admin/complaints/${r.id}`} className="code-link">{r.complaint_code}</Link>
                    {r.source === 'tafe'
                      ? <div className="small"><span className="pill pill-neutral tafe-pill" title={r.notification_type_label || ''}>TAFE {r.notification_no}{r.tips_level ? ` · TIPS ${r.tips_level}` : ''}</span></div>
                      : <div className="muted small">{r.complaint_type === 'multiple' ? 'Multiple-Part' : 'Single-Part'}</div>}
                    {r.tafe_conflicts > 0 && <div><span className="pill pill-amber">TAFE changed {r.tafe_conflicts} edited field{r.tafe_conflicts === 1 ? '' : 's'}</span></div>}
                  </td>
                  <td data-label="Plant">{r.plant ? <span className="plant-tag">{r.plant}</span> : <span className="muted small">{r.legacy?.product_id ? `Product ID ${r.legacy.product_id}` : 'Not recorded'}</span>}</td>
                  <td data-label="Parts">
                    <div className="strong">{r.part_count} part{r.part_count === 1 ? '' : 's'}{r.quantity_rejected != null ? `, ${r.quantity_rejected} rejected` : ''}</div>
                    <div className="muted small">{r.part_numbers.length ? r.part_numbers.slice(0, 3).join(', ') + (r.part_numbers.length > 3 ? ` +${r.part_numbers.length - 3}` : '') : (r.legacy?.part_name || 'No part number')}{r.source === 'tafe' && r.part_name ? ` · ${r.part_name}` : ''}</div>
                    {r.defect_categories.length > 0 && <div className="muted small">{r.defect_categories.join(', ')}</div>}
                  </td>
                  <td data-label="Inspected">{fmtDate(r.inspection_date) || <span className="muted">Not set</span>}</td>
                  <td data-label="Media">
                    <span className={`count-chip ${r.media.images ? 'is-pass' : ''}`} title="Photos">🖼 {r.media.images}</span>
                    <span className={`count-chip ${r.media.videos ? 'is-pass' : ''}`} title="Videos">▶ {r.media.videos}</span>
                    {r.needs_photos && r.status !== 'archived' && <div><span className="pill pill-amber">Waiting for photos</span></div>}
                  </td>
                  <td data-label="Status"><div className="pill-stack"><StatusPill status={r.status} />{r.status !== 'published' && <><TranslationPill state={r.hindi_translation_state} lang="hi" /><TamilPill state={r.translation_state} /></>}{r.archive_after && <span className="pill pill-amber" title="A TAFE complaint nobody publishes is archived automatically (not deleted; restorable from the Sync page) at the next sync on or after this date">Archived {fmtDay(r.archive_after)} if not published</span>}</div></td>
                  <td className="row-actions">
                    <button className="btn btn-sm" onClick={() => setPreview(r.id)}>Preview</button>
                    <Link className="btn btn-sm" to={`/admin/complaints/${r.id}`}>Edit</Link>
                    <RowMenu row={r} onAction={(a) => a === 'delete' ? setConfirm(r) : run(r, a)} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {data && pages > 1 && (
        <div className="pager">
          <button className="btn btn-sm" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</button>
          <span className="muted">Page {page} of {pages}</span>
          <button className="btn btn-sm" disabled={page >= pages} onClick={() => setPage(page + 1)}>Next</button>
        </div>
      )}

      <PreviewModal open={!!preview} complaintId={preview} onClose={() => setPreview(null)} onUpdated={load} />
      <ConfirmDialog open={!!confirm} danger busy={busy} title={`Delete ${confirm?.complaint_code}?`}
        message="The complaint, its parts, photos, videos and explanations are permanently deleted. Archive it instead if you may need it later."
        confirmLabel="Delete permanently" onConfirm={doDelete} onCancel={() => setConfirm(null)} />
    </AdminShell>
  )
}

function RowMenu({ row, onAction }) {
  const ref = useRef(null)
  const close = () => ref.current?.removeAttribute('open')
  const item = (action, label, cls = '') => (
    <button className={cls} onClick={() => { close(); onAction(action) }}>{label}</button>
  )
  useEffect(() => {
    const onDoc = (e) => { if (ref.current && !ref.current.contains(e.target)) close() }
    document.addEventListener('mousedown', onDoc)
    return () => document.removeEventListener('mousedown', onDoc)
  }, [])
  return (
    <details className="row-menu" ref={ref}>
      <summary className="btn btn-sm" aria-label={`More actions for ${row.complaint_code}`}>More</summary>
      <div className="row-menu-pop">
        {row.status === 'published' && item('unpublish', 'Unpublish')}
        {(row.status === 'draft' || row.status === 'unpublished') && item('publish', 'Publish')}
        {row.status === 'archived' ? item('restore', 'Restore') : item('archive', 'Archive')}
        {item('delete', 'Delete', 'danger')}
      </div>
    </details>
  )
}
