import { useCallback, useEffect, useRef, useState } from 'react'
import { api, fmtDateTime, upload } from '../api'
import AdminShell from '../components/AdminShell'
import { ConfirmDialog } from '../components/Modal'
import { useToast } from '../components/Toast'

export default function ProcessDocsPage() {
  const toast = useToast()
  const [docs, setDocs] = useState(null)
  const [applies, setApplies] = useState('')
  const [busy, setBusy] = useState(false)
  const [open, setOpen] = useState(null)
  const [confirm, setConfirm] = useState(null)
  const [editing, setEditing] = useState(null)
  const fileRef = useRef(null)

  const load = useCallback(() => api('/api/admin/process-docs').then(setDocs).catch((e) => toast(e.message, 'error')), [toast])
  useEffect(() => { load() }, [load])

  const send = async (file) => {
    if (!file) return
    const form = new FormData()
    form.append('file', file)
    if (applies.trim()) form.append('applies_to', applies.trim())
    setBusy(true)
    try {
      const r = await upload('/api/admin/process-docs', form)
      toast(`Read ${r.length} sheet${r.length === 1 ? '' : 's'}: ${r.map((d) => `${d.title} (${d.row_count} rows)`).join(', ')}`)
      setApplies('')
      load()
    } catch (e) { toast(e.message, 'error') } finally { setBusy(false); if (fileRef.current) fileRef.current.value = '' }
  }

  const view = async (d) => {
    if (open?.id === d.id) { setOpen(null); return }
    try { setOpen(await api(`/api/admin/process-docs/${d.id}`)) } catch (e) { toast(e.message, 'error') }
  }

  const saveApplies = async () => {
    try { await api(`/api/admin/process-docs/${editing.id}`, { method: 'PUT', json: { applies_to: editing.value } }); setEditing(null); load() }
    catch (e) { toast(e.message, 'error') }
  }

  const remove = async () => {
    try { await api(`/api/admin/process-docs/${confirm.id}`, { method: 'DELETE' }); setConfirm(null); load() }
    catch (e) { toast(e.message, 'error') }
  }

  return (
    <AdminShell>
      <div className="dash-head">
        <h1>Process documents</h1>
        <p className="muted">PFDs and Control Plans. The AI root-cause suggestion reads the process steps, specifications and reaction plans of the part from these files.</p>
      </div>
      <section className="panel">
        <h2>Add a PFD or Control Plan</h2>
        <p className="muted small">Excel (.xlsx). Every sheet with a "Process No." (PFD) or "Oper No" (Control Plan) header row is read. The part number is taken from the file.</p>
        <div className="toolbar">
          <label className="field grow"><span>Applies to (optional)</span>
            <small className="muted">Part numbers separated by commas, or * for every part that has no document of its own (a generic pipe process). Empty: the part number in the file.</small>
            <input value={applies} onChange={(e) => setApplies(e.target.value)} placeholder="e.g. 3227A09701, 3216A07301  or  *" /></label>
          <input ref={fileRef} type="file" accept=".xlsx,.xlsm" hidden onChange={(e) => send(e.target.files[0])} />
          <button className="btn btn-primary" disabled={busy} onClick={() => fileRef.current?.click()}>{busy ? 'Reading…' : 'Choose Excel file'}</button>
        </div>
      </section>

      <section className="panel">
        <h2>Documents</h2>
        {docs && docs.length === 0 && <p className="muted">No documents yet. Start with the parts that get the most complaints (see Analytics).</p>}
        {docs && docs.length > 0 && (
          <div className="table-wrap"><table className="table">
            <thead><tr><th>Document</th><th>Applies to</th><th>Rows</th><th>Added</th><th><span className="sr-only">Actions</span></th></tr></thead>
            <tbody>{docs.map((d) => (
              <tr key={d.id}>
                <td><div className="strong">{d.title}</div><div className="muted small">{d.doc_no || ''} {d.original_filename}</div></td>
                <td>{editing?.id === d.id
                  ? <span className="inline-edit"><input value={editing.value} onChange={(e) => setEditing({ ...editing, value: e.target.value })} /><button className="btn btn-sm btn-primary" onClick={saveApplies}>Save</button><button className="btn btn-sm" onClick={() => setEditing(null)}>Cancel</button></span>
                  : <button className="link-btn" title="Change" onClick={() => setEditing({ id: d.id, value: d.applies_to })}>{d.applies_to === '*' ? 'Every part (generic)' : d.applies_to}</button>}</td>
                <td>{d.row_count}</td><td className="small">{fmtDateTime(d.uploaded_at)}</td>
                <td className="row-actions"><button className="btn btn-sm" onClick={() => view(d)}>{open?.id === d.id ? 'Hide' : 'View'}</button>
                  <button className="btn btn-sm btn-quiet danger" onClick={() => setConfirm(d)}>Delete</button></td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
        {open && (
          <div className="doc-rows">
            <h3>{open.title}: what the AI reads</h3>
            <ol>{open.rows.map((r, i) => <li key={i} className="small">{r.text}</li>)}</ol>
          </div>
        )}
      </section>
      <ConfirmDialog open={!!confirm} danger title={`Delete ${confirm?.title}?`} message="The AI will no longer use this document. Root-cause drafts already made are kept."
        confirmLabel="Delete" onConfirm={remove} onCancel={() => setConfirm(null)} />
    </AdminShell>
  )
}
