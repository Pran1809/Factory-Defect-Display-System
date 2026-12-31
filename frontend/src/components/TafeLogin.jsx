import { useCallback, useState } from 'react'
import { api } from '../api'
import Modal from './Modal'
import { useToast } from './Toast'

const EMPTY = { username: '', password: '', admin: '' }
const fmtChanged = (iso) => new Date(iso).toLocaleString('en-GB', { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Kolkata' })

/** The TAFE sign-in: it can be replaced here, but never shown. The server does not send it, not even partly. */
export default function TafeLogin({ login, syncing, onChanged }) {
  const toast = useToast()
  const [open, setOpen] = useState(false)
  const [form, setForm] = useState(EMPTY)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const set = (k) => (e) => setForm((f) => ({ ...f, [k]: e.target.value }))

  // what was typed is forgotten as soon as the dialog closes
  const close = useCallback(() => { if (!busy) { setOpen(false); setForm(EMPTY); setError('') } }, [busy])

  const save = async (e) => {
    e.preventDefault()
    if (busy) return
    if (!form.username.trim() || !form.password || !form.admin) return setError('Fill in all three fields.')
    setBusy(true); setError('')
    try {
      await api('/api/admin/tafe-login', {
        method: 'PUT', timeout: 120000,
        json: { username: form.username, password: form.password, admin_password: form.admin },
      })
      setOpen(false); setForm(EMPTY)
      toast('TAFE accepted the new login. It is saved and used from the next sync.')
      onChanged()
    } catch (err) { setError(err.message) } finally { setBusy(false) }
  }

  const state = login.source === 'app'
    ? <>Set and stored encrypted.{login.changed_at && <> Last changed {fmtChanged(login.changed_at)}{login.changed_by ? ` by ${login.changed_by}` : ''}.</>}</>
    : login.source === 'server' ? 'Set in the server settings. Change it here to store it encrypted instead.' : 'Not set yet.'

  return (
    <section className="panel tafe-login" aria-label="TAFE login">
      <div className="panel-title-row">
        <h2>TAFE login</h2>
        <button type="button" className="btn" onClick={() => setOpen(true)} disabled={syncing || !login.can_change}>
          {login.set ? 'Change TAFE login' : 'Enter TAFE login'}
        </button>
      </div>
      <p>{state}</p>
      {login.paused && <div className="callout callout-reject"><strong>Auto Sync is paused:</strong> TAFE refused this login. Enter the current user name and password to start it again.</div>}
      {login.problem && <div className="callout callout-reject">{login.problem}</div>}
      {!login.can_change && <div className="callout callout-amber">{login.cannot_change_reason}</div>}
      <p className="muted small">The user name and password can be replaced but never shown, to anyone.</p>

      <Modal open={open} onClose={close} title={login.set ? 'Change TAFE login' : 'Enter TAFE login'} size="sm" closeOnBackdrop={false}
        footer={<>
          <button type="button" className="btn" onClick={close} disabled={busy}>Cancel</button>
          <button type="submit" form="tafe-login-form" className="btn btn-primary" disabled={busy}>{busy ? 'Checking with TAFE…' : 'Check and save'}</button>
        </>}>
        <form id="tafe-login-form" className="stack-form" onSubmit={save} noValidate>
          <p className="muted small">This does not change the password on the TAFE website. Change it there first, then enter the new one here. It is saved only if TAFE accepts it.</p>
          <label className="field"><span>TAFE user name</span>
            <input type="text" value={form.username} onChange={set('username')} autoComplete="off" autoCapitalize="none" spellCheck={false} maxLength={100} data-autofocus /></label>
          <label className="field"><span>TAFE password</span>
            <input type="password" value={form.password} onChange={set('password')} autoComplete="new-password" maxLength={200} /></label>
          <label className="field"><span>Your own admin password</span>
            <input type="password" value={form.admin} onChange={set('admin')} autoComplete="current-password" maxLength={200} />
            <small className="muted">The password you sign in to Rejection Hub with.</small></label>
          {error && <p className="field-error" role="alert">{error}</p>}
        </form>
      </Modal>
    </section>
  )
}
