import MediaManager from './MediaManager'
import ExplanationPanel from './ExplanationPanel'

/** One defective part: its own details, photos and videos, and its own Hindi and Tamil explanations. */
export default function PartCard({
  index, total, local, server, multiple, complaintId, limits, categories, mediaRef,
  dirty, saving, onField, onSave, onRemove, onToggle, onDetail, ensureSaved,
}) {
  const f = local.form
  const err = local.errors || {}
  const isSaved = local.id != null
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
            {server ? `, ${server.media.length} file${server.media.length === 1 ? '' : 's'}` : ''}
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

          <MediaManager ref={mediaRef} title="Photos and videos of this part" complaintId={complaintId}
            partId={local.id} ready={isSaved} items={server?.media || []} limits={limits} onDetail={onDetail} />

          <div className="expl-grid">
            {isSaved && server ? (
              <>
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
