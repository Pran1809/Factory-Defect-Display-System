import { useEffect, useRef } from 'react'
import MediaManager from './MediaManager'
import ExplanationPanel from './ExplanationPanel'
import TranslationToolbar from './TranslationToolbar'

/**
 * One defective part: its own details, its own CORRECT and INCORRECT photos and videos, and its own Hindi and Tamil
 * explanations. Media of this part never appears under another part.
 */
export default function PartCard({
  index, total, local, server, multiple, complaintId, limits, categories, mediaRef,
  dirty, saving, onField, onSave, onRemove, onToggle, onDetail, ensureSaved,
}) {
  const f = local.form
  const err = local.errors || {}
  const isSaved = local.id != null
  const correctRef = useRef(null)
  const incorrectRef = useRef(null)
  // One handle for the editor: uploads the waiting files of both categories once the part exists.
  useEffect(() => {
    mediaRef?.({
      flush: async (cid, pid) => [
        ...((await correctRef.current?.flush(cid, pid)) || []),
        ...((await incorrectRef.current?.flush(cid, pid)) || []),
      ],
      hasWaiting: () => !!(correctRef.current?.hasWaiting() || incorrectRef.current?.hasWaiting()),
    })
  }, []) // eslint-disable-line react-hooks/exhaustive-deps
  const media = server?.media || []
  const ofPart = media.filter((m) => m.part_id == null || m.part_id === local.id) // never another part's files
  const correct = ofPart.filter((m) => m.label === 'correct')
  const incorrect = ofPart.filter((m) => m.label === 'defective')
  const unclassified = ofPart.filter((m) => m.label !== 'correct' && m.label !== 'defective')
  const label = f.part_number?.trim() ? `Part ${index}: ${f.part_number.trim()}` : `Part ${index}`
  const field = (k, text, props = {}) => (
    <label className={`field ${err[k] ? 'has-error' : ''} ${props.wide ? 'span-2' : ''}`}>
      <span>{text}{props.required && <em className="req" aria-hidden="true"> *</em>}</span>
      {props.hint && <small className="muted">{props.hint}</small>}
      {props.textarea
        ? <textarea value={f[k]} onChange={(e) => onField(k, e.target.value)} rows={props.rows || 4} aria-invalid={!!err[k]} />
        : <input value={f[k]} onChange={(e) => onField(k, e.target.value)} type={props.type || 'text'} min={props.min}
            list={props.list} inputMode={props.inputMode} aria-invalid={!!err[k]} />}
      {err[k] && <span className="field-error">{err[k]}</span>}
    </label>
  )

  return (
    <section className={`panel part-card ${dirty ? 'is-dirty' : ''}`} aria-label={label}>
      <div className="part-head">
        <button type="button" className="part-toggle" onClick={onToggle} aria-expanded={!local.collapsed}>
          <span className="part-badge">{index}</span>
          <span className="part-title">{multiple ? label : 'Defective part'}</span>
          <span className="muted small">
            {f.defect_category || 'No category'}{f.quantity_rejected !== '' ? `, ${f.quantity_rejected} rejected` : ''}
            {server ? `, ${correct.length} correct, ${incorrect.length} incorrect file${incorrect.length === 1 ? '' : 's'}` : ''}
          </span>
        </button>
        {dirty && <span className="pill pill-amber">{isSaved ? 'Unsaved changes' : 'Not added yet'}</span>}
        {multiple && total > 1 && (
          <button type="button" className="btn btn-sm btn-quiet danger" onClick={onRemove}>Remove part</button>
        )}
      </div>

      {!local.collapsed && (
        <>
          <div className="grid-2">
            {field('part_number', 'Part Number', { hint: 'Optional. Letters and numbers, kept exactly as typed.' })}
            {field('defect_category', 'Defect category', { list: 'categories', hint: 'Reuse an existing category where possible.' })}
            {field('quantity_rejected', 'Rejected quantity', { type: 'number', min: 0, inputMode: 'numeric' })}
            {field('description', 'Defect description', { textarea: true, rows: 5, wide: true, required: true,
              hint: 'What is wrong with this part, in English. Shown in full on the display.' })}
          </div>
          <div className="panel-actions">
            {dirty && <span className="muted small">{isSaved ? 'Unsaved changes in this part' : 'This part is not saved yet'}</span>}
            {complaintId && (
              <button type="button" className="btn btn-primary btn-sm" onClick={onSave} disabled={saving || (!dirty && isSaved)}>
                {saving ? 'Saving…' : isSaved ? 'Save this part' : 'Add this part'}
              </button>
            )}
          </div>

          <div className="part-media">
            <MediaManager ref={correctRef} category="correct" title={`CORRECT ${multiple ? `(Part ${index})` : 'part'}`}
              hint="How a good part looks. Photos and videos."
              complaintId={complaintId} partId={local.id} ready={isSaved} items={correct} limits={limits} onDetail={onDetail} />
            <MediaManager ref={incorrectRef} category="defective" title={`INCORRECT ${multiple ? `(Part ${index})` : 'part'}`}
              hint="The defect the customer found. Photos and videos."
              complaintId={complaintId} partId={local.id} ready={isSaved} items={incorrect} limits={limits} onDetail={onDetail} />
          </div>
          {unclassified.length > 0 && (
            <MediaManager upload={false} title="Older unclassified files of this part"
              hint="Added before CORRECT / INCORRECT existed. Choose a category for each, or remove it."
              complaintId={complaintId} partId={local.id} ready={isSaved} items={unclassified} limits={limits} onDetail={onDetail} />
          )}

          <div className="expl-grid">
            {isSaved && server ? (
              <>
                <TranslationToolbar part={server} onDetail={onDetail} ensureSaved={ensureSaved} partDirty={dirty} />
                <ExplanationPanel lang="hi" part={server} onDetail={onDetail} ensureSaved={ensureSaved} partDirty={dirty} />
                <ExplanationPanel lang="ta" part={server} onDetail={onDetail} ensureSaved={ensureSaved} partDirty={dirty} />
              </>
            ) : (
              <p className="muted span-2">
                Hindi and Tamil explanations are optional. {complaintId ? 'Add this part' : 'Create the complaint'} first,
                then generate, edit and approve them here for this part.
              </p>
            )}
          </div>
        </>
      )}
    </section>
  )
}
