import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, fmtDateTime, apiCached } from '../api'
import AdminShell from '../components/AdminShell'
import MediaManager, { DEFAULT_LIMITS } from '../components/MediaManager'
import { ConfirmDialog } from '../components/Modal'
import PartCard from '../components/PartCard'
import PreviewModal from '../components/PreviewModal'
import TafePanel from '../components/TafePanel'
import { StatusPill, TamilPill, TranslationPill } from '../components/Status'
import { useToast } from '../components/Toast'

const COMMON_EMPTY = { complaint_type: '', plant: '', material: '', inspection_date: '', quantity_supplied: '', customer_requirements: '' }
const PART_EMPTY = { part_number: '', defect_category: '', description: '', quantity_rejected: '' }
let keyCounter = 0
const newKey = () => `p${++keyCounter}`
const blankPart = () => ({ key: newKey(), id: null, form: { ...PART_EMPTY }, errors: {}, collapsed: false })

const commonOf = (d) => Object.fromEntries(Object.keys(COMMON_EMPTY).map((k) => [k, String(d?.[k] ?? '')]))
const partFormOf = (p) => Object.fromEntries(Object.keys(PART_EMPTY).map((k) => [k, String(p?.[k] ?? '')]))
const commonPayload = (f) => ({
  complaint_type: f.complaint_type, plant: f.plant.trim(), material: f.material.trim() || null,
  inspection_date: f.inspection_date || null, customer_requirements: f.customer_requirements.trim() || null,
  quantity_supplied: f.quantity_supplied === '' ? null : Number(f.quantity_supplied),
})
const badCount = (v) => v !== '' && (!Number.isInteger(Number(v)) || Number(v) < 0)
const partPayload = (f) => ({
  part_number: f.part_number.trim() || null,
  defect_category: f.defect_category.trim() || null,
  description: f.description,
  quantity_rejected: f.quantity_rejected === '' ? null : Number(f.quantity_rejected),
})
// The server trims text, so spaces at the ends are not a change (otherwise a saved form would stay "unsaved").
const trimmed = (f) => JSON.stringify(Object.keys(f).map((k) => String(f[k]).trim().replace(/\r\n/g, '\n')))
const sameForm = (a, b) => trimmed(a) === trimmed(b)

const EVENT_LABELS = {
  created: 'Created', edited: 'Details edited', published: 'Published', unpublished: 'Unpublished',
  auto_unpublished: 'Taken off the display automatically', archived: 'Archived', restored: 'Restored',
  part_added: 'Part added', part_edited: 'Part edited', part_removed: 'Part removed',
  media_added: 'Photos or videos added', media_removed: 'Photo or video removed', media_marked: 'Photo mark changed',
  photos_added: 'Photographs added', photo_replaced: 'Photograph replaced', photo_removed: 'Photograph removed',
  tamil_generated: 'Tamil generated', tamil_edited: 'Tamil edited', tamil_approved: 'Tamil approved',
  tamil_approval_revoked: 'Tamil approval withdrawn',
  hindi_generated: 'Hindi generated', hindi_edited: 'Hindi edited', hindi_approved: 'Hindi approved',
  hindi_approval_revoked: 'Hindi approval withdrawn',
  hindi_auto_approved: 'Hindi approved automatically (passed every check)', tamil_auto_approved: 'Tamil approved automatically (passed every check)',
  hindi_needs_review: 'Hindi needs review (a check failed)', tamil_needs_review: 'Tamil needs review (a check failed)',
  hindi_failed: 'Hindi could not be written (AI error)', tamil_failed: 'Tamil could not be written (AI error)',
  created_from_tafe: 'Created from TAFE Channel', tafe_updated: 'Updated from TAFE Channel',
  tafe_value_used: 'TAFE value used', tafe_change_ignored: 'TAFE change ignored',
  root_cause_drafted: 'Root cause suggested by AI', root_cause_accepted: 'Root cause accepted', root_cause_discarded: 'Root cause discarded',
}

const TYPES = [
  { value: 'single', title: 'Single-Part defect', text: 'One complaint about one defective part.' },
  { value: 'multiple', title: 'Multiple-Part defects', text: 'One complaint about several defective parts. Each has its own details, media and explanations.' },
]

const TRANSLATE_WAIT = 150000   // saving also writes Hindi and Tamil (10 to 40 seconds)

export default function ComplaintEditor() {
  const { id } = useParams()
  const isNew = !id
  const navigate = useNavigate()
  const toast = useToast()
  const [detail, setDetail] = useState(null)
  const [common, setCommon] = useState(COMMON_EMPTY)
  const [cErrors, setCErrors] = useState({})
  const [parts, setParts] = useState(() => [blankPart()])
  const [loadError, setLoadError] = useState('')
  const [saving, setSaving] = useState('')
  const [categories, setCategories] = useState([])
  const [plants, setPlants] = useState([])
  const [limits, setLimits] = useState(DEFAULT_LIMITS)
  const [history, setHistory] = useState([])
  const [preview, setPreview] = useState(false)
  const [confirm, setConfirm] = useState(null)
  const [actionBusy, setActionBusy] = useState('')
  const [blockers, setBlockers] = useState(null)
  const mediaRefs = useRef({})
  const generalRef = useRef(null)
  const partsRef = useRef(parts)
  partsRef.current = parts
  const detailRef = useRef(detail)
  detailRef.current = detail

  /** Merge the server copy into the local parts. Unsaved edits and unsaved parts are kept. */
  const syncParts = (d, prev) => {
    const out = []
    for (const sp of d.parts) {
      const old = prev.find((p) => p.id === sp.id)
      const serverForm = partFormOf(sp)
      const oldServer = old && detailRef.current?.parts.find((x) => x.id === sp.id)
      const edited = old && oldServer && !sameForm(old.form, partFormOf(oldServer))
      out.push(old
        ? { ...old, form: edited ? old.form : serverForm, errors: edited ? old.errors : {} }
        : { key: newKey(), id: sp.id, form: serverForm, errors: {}, collapsed: false })
    }
    return [...out, ...prev.filter((p) => p.id == null)]
  }

  const applyDetail = (d, { fresh = false } = {}) => {
    setParts((prev) => (fresh ? d.parts.map((sp) => ({ key: newKey(), id: sp.id, form: partFormOf(sp), errors: {}, collapsed: d.parts.length > 3 })) : syncParts(d, prev)))
    detailRef.current = d
    setDetail(d)
    if (fresh) setCommon(commonOf(d))
    setBlockers(null)
    if (d.notice) toast(d.notice, 'warn')
    api(`/api/admin/complaints/${d.id}/history`).then(setHistory).catch(() => {})
  }

  useEffect(() => {
    apiCached('/api/admin/defect-categories').then(setCategories).catch(() => {})
    apiCached('/api/admin/plants').then(setPlants).catch(() => {})
    apiCached('/api/admin/upload-limits').then((l) => setLimits({ ...DEFAULT_LIMITS, ...l })).catch(() => {})
    if (isNew) { setDetail(null); setCommon({ ...COMMON_EMPTY }); setParts([blankPart()]); setHistory([]); return }
    setLoadError('')
    api(`/api/admin/complaints/${id}`).then((d) => applyDetail(d, { fresh: true })).catch((e) => setLoadError(e.message))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id])

  const savedCommon = useMemo(() => (detail ? commonOf(detail) : COMMON_EMPTY), [detail])
  const commonDirty = !isNew && !sameForm(common, savedCommon)
  const partDirty = (p) => {
    if (p.id == null) return !isNew
    const sp = detail?.parts.find((x) => x.id === p.id)
    return !!sp && !sameForm(p.form, partFormOf(sp))
  }
  const anyDirty = commonDirty || parts.some((p) => partDirty(p))

  useEffect(() => {
    const warn = (e) => { if (anyDirty) { e.preventDefault(); e.returnValue = '' } }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [anyDirty])

  const type = common.complaint_type
  const multiple = type === 'multiple'
  const setC = (k) => (e) => { setCommon((f) => ({ ...f, [k]: e.target.value })); setCErrors((x) => ({ ...x, [k]: undefined })) }
  const patchPart = (key, fn) => setParts((ps) => ps.map((p) => (p.key === key ? fn(p) : p)))
  const setPartField = (key, k, v) => patchPart(key, (p) => ({ ...p, form: { ...p.form, [k]: v }, errors: { ...p.errors, [k]: undefined } }))

  // ---- validation (the server checks again)
  const validateCommon = () => {
    const e = {}
    if (!type) e.complaint_type = 'Choose Single-Part or Multiple-Part first.'
    if (!common.plant.trim()) e.plant = 'Plant is required.'
    if (badCount(common.quantity_supplied)) e.quantity_supplied = 'Enter a whole number.'
    setCErrors(e)
    return !Object.keys(e).length
  }
  const validateParts = (list) => {
    let ok = true
    const next = partsRef.current.map((p) => {
      if (!list.includes(p.key)) return p
      const errors = {}
      if (!p.form.description.trim()) errors.description = 'Describe the defect.'
      if (badCount(p.form.quantity_rejected)) errors.quantity_rejected = 'Enter a whole number.'
      if (Object.keys(errors).length) ok = false
      return { ...p, errors, collapsed: Object.keys(errors).length ? false : p.collapsed }
    })
    setParts(next)
    return ok
  }

  const flushMedia = async (d) => {
    const failures = []
    const list = partsRef.current
    for (let i = 0; i < list.length; i++) {
      const sp = d.parts[i]
      const ref = mediaRefs.current[list[i].key]
      if (sp && ref) failures.push(...(await ref.flush(d.id, sp.id)))
    }
    if (generalRef.current) failures.push(...(await generalRef.current.flush(d.id, null)))
    return failures
  }
  const reportFailures = (failures) => {
    if (failures.length) toast(`${failures.length} file${failures.length === 1 ? ' was' : 's were'} not uploaded: ${failures.map((f) => f.name).slice(0, 3).join(', ')}. ${failures[0].message}`, 'error')
  }

  /** Hindi / Tamil are written while saving; anything that needs a person is shown here. */
  const showWarnings = (d) => {
    if (d?.warnings?.length) toast(d.warnings.join(' '), 'warn')
  }

  // ---- create
  const create = async () => {
    const a = validateCommon()
    const b = validateParts(parts.map((p) => p.key))
    if (!a || !b) { toast('Check the highlighted fields.', 'error'); return }
    setSaving('create')
    try {
      const d = await api('/api/admin/complaints', {
        method: 'POST', timeout: TRANSLATE_WAIT,
        json: { ...commonPayload(common), parts: parts.map((p) => partPayload(p.form)) },
      })
      const failures = await flushMedia(d)
      toast(`${d.complaint_code} created.`)
      showWarnings(d)
      reportFailures(failures)
      navigate(`/admin/complaints/${d.id}`, { replace: true })
    } catch (e) {
      if (e.body?.fields) setCErrors(e.body.fields)
      toast(e.message, 'error')
    } finally { setSaving('') }
  }

  // ---- existing complaint
  const saveCommon = async () => {
    if (!validateCommon()) return null
    try {
      const d = await api(`/api/admin/complaints/${id}`, {
        method: 'PUT', timeout: TRANSLATE_WAIT,
        json: commonPayload(common),
      })
      applyDetail(d)
      showWarnings(d)
      return d
    } catch (e) {
      if (e.body?.fields) setCErrors(e.body.fields)
      toast(e.message, 'error')
      return null
    }
  }

  const savePart = async (key, { quiet = false } = {}) => {
    const p = partsRef.current.find((x) => x.key === key)
    if (!p || !validateParts([key])) { if (!quiet) toast('Check the highlighted fields.', 'error'); return null }
    try {
      let d
      if (p.id == null) {
        const known = new Set(detailRef.current.parts.map((x) => x.id))
        d = await api(`/api/admin/complaints/${id}/parts`, { method: 'POST', json: partPayload(p.form), timeout: TRANSLATE_WAIT })
        showWarnings(d)
        const created = d.parts.find((x) => !known.has(x.id))
        patchPart(key, (q) => ({ ...q, id: created.id }))
        partsRef.current = partsRef.current.map((q) => (q.key === key ? { ...q, id: created.id } : q))
        applyDetail(d)
        const ref = mediaRefs.current[key]
        if (ref) reportFailures(await ref.flush(d.id, created.id))
      } else {
        d = await api(`/api/admin/parts/${p.id}`, { method: 'PUT', json: partPayload(p.form), timeout: TRANSLATE_WAIT })
        applyDetail(d)
        showWarnings(d)
        if (!quiet) toast(d.tamil_approval_revoked ? 'Part saved. Its explanations need approval again.' : 'Part saved', d.tamil_approval_revoked ? 'warn' : 'ok')
      }
      return d
    } catch (e) {
      if (e.body?.fields) patchPart(key, (q) => ({ ...q, errors: e.body.fields }))
      toast(e.message, 'error')
      return null
    }
  }

  const saveAll = async () => {
    setSaving('all')
    try {
      if (commonDirty && !(await saveCommon())) return
      for (const p of partsRef.current) {
        if (partDirty(p) || p.id == null) if (!(await savePart(p.key, { quiet: true }))) return
      }
      toast('Changes saved')
    } finally { setSaving('') }
  }

  const ensureSaved = async () => {
    if (commonDirty && !(await saveCommon())) return false
    for (const p of partsRef.current) if (partDirty(p) && !(await savePart(p.key, { quiet: true }))) return false
    return true
  }

  // ---- type and parts
  const chooseType = async (value) => {
    if (value === type) return
    if (value === 'single' && parts.length > 1) {
      toast('A Single-Part complaint has one part. Remove the extra parts first.', 'error'); return
    }
    setCommon((f) => ({ ...f, complaint_type: value })); setCErrors((x) => ({ ...x, complaint_type: undefined }))
    if (!isNew) {
      try { applyDetail(await api(`/api/admin/complaints/${id}`, { method: 'PUT', json: { complaint_type: value } })) }
      catch (e) { setCommon((f) => ({ ...f, complaint_type: type })); toast(e.message, 'error') }
    }
  }

  const addPart = () => setParts((ps) => [...ps.map((p) => ({ ...p, collapsed: ps.length >= 3 ? true : p.collapsed })), blankPart()])

  const removePart = (p) => {
    if (p.id == null) {
      delete mediaRefs.current[p.key]
      setParts((ps) => ps.filter((x) => x.key !== p.key))
    } else setConfirm({ kind: 'part', part: p })
  }
  const doRemovePart = async () => {
    const p = confirm.part
    setActionBusy('part')
    try {
      applyDetail(await api(`/api/admin/parts/${p.id}`, { method: 'DELETE' }))
      setParts((ps) => ps.filter((x) => x.key !== p.key))
      toast('Part removed')
      setConfirm(null)
    } catch (e) { toast(e.message, 'error'); setConfirm(null) } finally { setActionBusy('') }
  }

  const lifecycle = async (action) => {
    const labels = { publish: 'Published to the display', unpublish: 'Removed from the display', archive: 'Archived', restore: 'Restored' }
    setActionBusy(action)
    try {
      applyDetail(await api(`/api/admin/complaints/${id}/${action}`, { method: 'POST' }))
      toast(labels[action])
    } catch (e) {
      if (e.body?.blockers) setBlockers(e.body.blockers)
      else toast(e.message, 'error')
    } finally { setActionBusy('') }
  }

  const remove = async () => {
    setActionBusy('delete')
    try {
      await api(`/api/admin/complaints/${id}`, { method: 'DELETE' })
      toast(`${detail.complaint_code} deleted`)
      navigate('/admin', { replace: true })
    } catch (e) { toast(e.message, 'error'); setActionBusy('') }
  }

  if (loadError) return <AdminShell><div className="callout callout-reject">{loadError} <Link to="/admin">Back to complaints</Link></div></AdminShell>
  if (!isNew && !detail) return <AdminShell><div className="loading-block" aria-busy="true">Loading complaint…</div></AdminShell>

  const general = detail?.general_media || []
  const legacy = detail?.legacy
  const hasLegacy = detail?.source !== 'tafe' && legacy && Object.entries(legacy).some(([k, v]) => k !== 'quantity_supplied' && v !== null && v !== '' && v !== undefined)
  const oldPhotos = (detail?.parts || []).reduce((n, p) => n + p.media.length, 0) + general.length
  const shownBlockers = blockers || detail?.publish_blockers || []
  const hstate = detail?.hindi_translation_state || 'none'
  const tstate = detail?.translation_state || 'none'

  return (
    <AdminShell>
      <div className="editor-head">
        <Link to="/admin" className="back-link">Complaints</Link>
        <h1>{isNew ? 'New complaint' : detail.complaint_code}</h1>
        {!isNew && (
          <div className="pill-row">
            {detail.plant && <span className="pill plant-pill">Plant {detail.plant}</span>}
            {detail.tafe && <span className="pill pill-neutral">TAFE {detail.tafe.notification_no}</span>}
            {detail.tafe?.description_estimated && <span className="pill pill-amber" title="TAFE gave no defect text; the AI wrote the probable defect from history">AI-estimated description</span>}
            {detail.repeat?.count_6m > 0 && <span className="pill pill-reject" title={`Part ${detail.repeat.part_number}: ${detail.repeat.count_12m} in 12 months, ${detail.repeat.total} on record${detail.repeat.categories.length ? '. Most common: ' + detail.repeat.categories.join(', ') : ''}`}>Repeat: {detail.repeat.count_6m} earlier in 6 months</span>}
            {detail.source === 'tafe' && !(detail.parts.some((p) => p.media.some((m) => m.media_type === 'image'))) && <span className="pill pill-amber">Waiting for photos</span>}
            <span className="pill pill-neutral">{detail.complaint_type === 'multiple' ? `Multiple-Part, ${detail.parts.length} parts` : 'Single-Part'}</span>
            <StatusPill status={detail.status} /><TamilPill state={tstate} /><TranslationPill state={hstate} lang="hi" />
          </div>
        )}
      </div>

      <div className="editor">
        <div className="editor-main">
          {detail?.tafe && <TafePanel detail={detail} onDetail={(d) => applyDetail(d)} />}
          <section className="panel" aria-labelledby="type-title">
            <h2 id="type-title">1. Complaint type</h2>
            <div className="type-picker" role="radiogroup" aria-labelledby="type-title">
              {TYPES.map((t) => (
                <label key={t.value} className={`type-card ${type === t.value ? 'is-on' : ''}`}>
                  <input type="radio" name="ctype" value={t.value} checked={type === t.value} onChange={() => chooseType(t.value)} />
                  <strong>{t.title}</strong>
                  <span className="muted small">{t.text}</span>
                </label>
              ))}
            </div>
            {cErrors.complaint_type && <span className="field-error">{cErrors.complaint_type}</span>}
          </section>

          {type && (
            <>
              <section className="panel plant-panel">
                <h2>2. Complaint details</h2>
                <div className="grid-2">
                  <label className={`field plant-field ${cErrors.plant ? 'has-error' : ''}`}>
                    <span>Plant<em className="req" aria-hidden="true"> *</em></span>
                    <small className="muted">The manufacturing plant, for example Plant A or CHN-01. Kept in English on the display.</small>
                    <input value={common.plant} onChange={setC('plant')} list="plants" aria-invalid={!!cErrors.plant} />
                    {cErrors.plant && <span className="field-error">{cErrors.plant}</span>}
                  </label>
                  <label className="field">
                    <span>Material</span>
                    <small className="muted">Optional. Grade and thickness, if relevant.</small>
                    <input value={common.material} onChange={setC('material')} />
                  </label>
                  <label className="field">
                    <span>Inspection date</span>
                    <input type="date" value={common.inspection_date} onChange={setC('inspection_date')} />
                  </label>
                  <label className={`field ${cErrors.quantity_supplied ? 'has-error' : ''}`}>
                    <span>Quantity supplied</span>
                    <small className="muted">Optional. All parts delivered, good and rejected. Used for the rejection rate.</small>
                    <input type="number" min={0} inputMode="numeric" value={common.quantity_supplied} onChange={setC('quantity_supplied')}
                      aria-invalid={!!cErrors.quantity_supplied} />
                    {cErrors.quantity_supplied && <span className="field-error">{cErrors.quantity_supplied}</span>}
                  </label>
                  <label className="field span-2">
                    <span>Customer requirements</span>
                    <small className="muted">What the customer expects from now on: limits, checks, packing, documentation.</small>
                    <textarea rows={3} value={common.customer_requirements} onChange={setC('customer_requirements')} />
                  </label>
                </div>
                <datalist id="plants">{plants.map((p) => <option key={p} value={p} />)}</datalist>
                <datalist id="categories">{categories.map((c) => <option key={c} value={c} />)}</datalist>
                {hasLegacy && (
                  <div className="legacy-box">
                    <strong>Earlier record</strong>
                    <span className="muted small"> Kept from before Plant was added. Not shown for editing.</span>
                    <dl>
                      {[['product_id', 'Product ID'], ['part_name', 'Part name'], ['customer_name', 'Customer'], ['drawing_number', 'Drawing'],
                        ['machine_number', 'Machine'], ['batch_number', 'Batch']]
                        .filter(([k]) => legacy[k] !== null && legacy[k] !== '' && legacy[k] !== undefined)
                        .map(([k, l]) => <div key={k}><dt>{l}</dt><dd>{String(legacy[k])}</dd></div>)}
                    </dl>
                  </div>
                )}
              </section>

              <div className="section-head">
                <h2>3. {multiple ? 'Defective parts' : 'Defective part'}</h2>
                {multiple && <span className="muted">{parts.length} part{parts.length === 1 ? '' : 's'}</span>}
              </div>
              {parts.map((p, i) => (
                <PartCard key={p.key} index={i + 1} total={parts.length} local={p}
                  server={p.id != null ? detail?.parts.find((x) => x.id === p.id) : null}
                  multiple={multiple} complaintId={detail?.id} limits={limits} categories={categories}
                  mediaRef={(r) => { if (r) mediaRefs.current[p.key] = r }}
                  dirty={partDirty(p)} saving={saving === 'part:' + p.key}
                  onField={(k, v) => setPartField(p.key, k, v)}
                  onSave={async () => { setSaving('part:' + p.key); await savePart(p.key); setSaving('') }}
                  onRemove={() => removePart(p)}
                  onToggle={() => patchPart(p.key, (q) => ({ ...q, collapsed: !q.collapsed }))}
                  onDetail={(d) => { if (!isNew) applyDetail(d) }} ensureSaved={ensureSaved} />
              ))}
              {multiple && (
                <button type="button" className="btn add-part" onClick={addPart}>+ Add another defective part</button>
              )}

              {general.length > 0 && (
                <section className="panel">
                  <MediaManager ref={generalRef} upload={false} title="Older general photos and videos"
                    hint="Added to the whole complaint before media belonged to one part. Still shown on the display. New photos and videos go into each part's CORRECT or INCORRECT section."
                    complaintId={detail?.id} partId={null} ready={!isNew} items={general} limits={limits}
                    onDetail={(d) => { if (!isNew) applyDetail(d) }} />
                </section>
              )}

              <div className="save-bar">
                {anyDirty && <span className="muted small">You have unsaved changes.</span>}
                {isNew
                  ? <button className="btn btn-primary" onClick={create} disabled={saving === 'create'}>{saving === 'create' ? 'Creating and writing Hindi / Tamil…' : 'Create complaint'}</button>
                  : <button className="btn btn-primary" onClick={saveAll} disabled={saving === 'all' || !(anyDirty || parts.some((p) => p.id == null))}>
                      {saving === 'all' ? 'Saving and writing Hindi / Tamil…' : 'Save all changes'}
                    </button>}
              </div>
            </>
          )}
        </div>

        {!isNew && (
          <aside className="editor-side">
            <section className="panel side-panel">
              <h2>Publishing</h2>
              {detail.status === 'published'
                ? <p className="side-state is-live"><span className="live-dot" aria-hidden="true" />On the factory display since {fmtDateTime(detail.published_at)}.</p>
                : shownBlockers.length === 0
                  ? <p className="side-state is-ready">Ready to publish.</p>
                  : <ul className="checklist">{shownBlockers.map((b) => <li key={b}>{b}</li>)}</ul>}
              {detail.status !== 'archived' && (
                <p className="muted small side-note">
                  Hindi and Tamil are shown only for parts where the text is approved. Parts without photos or videos show text only.
                  {oldPhotos === 0 && ' This complaint has no photos or videos yet.'}
                </p>
              )}
              <div className="side-actions">
                <button className="btn btn-block" onClick={() => setPreview(true)}>Preview</button>
                {detail.status === 'published' ? (
                  <button className="btn btn-block btn-danger-quiet" onClick={() => lifecycle('unpublish')} disabled={!!actionBusy}>
                    {actionBusy === 'unpublish' ? 'Unpublishing…' : 'Unpublish'}
                  </button>
                ) : detail.status !== 'archived' && (
                  <button className="btn btn-block btn-primary" onClick={() => lifecycle('publish')}
                    disabled={!!actionBusy || anyDirty || shownBlockers.length > 0}
                    title={anyDirty ? 'Save your changes first' : undefined}>
                    {actionBusy === 'publish' ? 'Publishing…' : 'Publish'}
                  </button>
                )}
                {detail.status === 'archived'
                  ? <button className="btn btn-block" onClick={() => lifecycle('restore')} disabled={!!actionBusy}>Restore</button>
                  : <button className="btn btn-block btn-quiet" onClick={() => lifecycle('archive')} disabled={!!actionBusy}>Archive</button>}
                <button className="btn btn-block btn-quiet danger" onClick={() => setConfirm({ kind: 'complaint' })}>Delete</button>
              </div>
            </section>

            {history.length > 0 && (
              <section className="panel side-panel">
                <h2>History</h2>
                <ol className="history">
                  {history.slice(0, 15).map((e) => (
                    <li key={e.id}>
                      <span>{EVENT_LABELS[e.action] || e.action}</span>
                      <span className="muted small">{fmtDateTime(e.created_at)}{e.admin ? `, ${e.admin}` : ''}</span>
                    </li>
                  ))}
                </ol>
              </section>
            )}
          </aside>
        )}
      </div>

      {!isNew && <PreviewModal open={preview} complaintId={detail.id} onClose={() => setPreview(false)} onUpdated={(d) => applyDetail(d)} />}
      <ConfirmDialog open={confirm?.kind === 'complaint'} danger busy={actionBusy === 'delete'} title={`Delete ${detail?.complaint_code}?`}
        message="The complaint, all its parts, photos, videos and explanations are permanently deleted. Archive it instead if you may need it later."
        confirmLabel="Delete permanently" onConfirm={remove} onCancel={() => setConfirm(null)} />
      <ConfirmDialog open={confirm?.kind === 'part'} danger busy={actionBusy === 'part'} title="Remove this part?"
        message="This part, its photos, videos and explanations are permanently deleted. The other parts are not changed."
        confirmLabel="Remove part" onConfirm={doRemovePart} onCancel={() => setConfirm(null)} />
    </AdminShell>
  )
}
