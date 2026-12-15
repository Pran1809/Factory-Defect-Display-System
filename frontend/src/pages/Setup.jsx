import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api'
import { useAuth } from '../auth'
import Logo from '../components/Logo'

/** Change password: forced on first sign-in, also reachable later from the admin menu. */
export default function Setup() {
  const { user, setUser, logout } = useAuth()
  const navigate = useNavigate()
  const [form, setForm] = useState({ current: '', next: '', confirm: '' })
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const first = user?.must_change_password
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value })

  const submit = async (e) => {
    e.preventDefault()
    setError('')
    if (form.next.length < 8) return setError('The new password needs at least 8 characters.')
    if (form.next !== form.confirm) return setError('The two new passwords do not match.')
    setBusy(true)
    try {
      setUser(await api('/api/auth/change-password', { method: 'POST', json: { current_password: form.current, new_password: form.next } }))
      navigate('/admin', { replace: true })
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <main className="auth-page">
      <form className="auth-card" onSubmit={submit} noValidate>
        <span className="wordmark"><Logo /><span className="wordmark-name">Defect Display</span></span>
        <h1>{first ? 'Set your own password' : 'Change password'}</h1>
        {first && <p className="muted">The default password must be replaced before you can manage complaints.</p>}
        <label className="field"><span>Current password</span>
          <input type="password" value={form.current} onChange={set('current')} autoComplete="current-password" autoFocus /></label>
        <label className="field"><span>New password</span>
          <input type="password" value={form.next} onChange={set('next')} autoComplete="new-password" />
          <small className="muted">At least 8 characters, with letters and numbers or symbols.</small></label>
        <label className="field"><span>Repeat new password</span>
          <input type="password" value={form.confirm} onChange={set('confirm')} autoComplete="new-password" /></label>
        {error && <p className="field-error" role="alert">{error}</p>}
        <button className="btn btn-primary btn-block" disabled={busy}>{busy ? 'Saving…' : 'Save password'}</button>
        {first
          ? <button type="button" className="link-btn center-link" onClick={logout}>Sign out</button>
          : <button type="button" className="link-btn center-link" onClick={() => navigate('/admin')}>Back to complaints</button>}
      </form>
    </main>
  )
}
