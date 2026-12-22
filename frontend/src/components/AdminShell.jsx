import { useEffect, useRef } from 'react'
import { Link, NavLink } from 'react-router-dom'
import { useAuth } from '../auth'
import Logo from './Logo'

export default function AdminShell({ children, actions }) {
  const { user, logout } = useAuth()
  const nav = useRef(null)
  // On a narrow screen the menu scrolls sideways: keep the open page's link in view.
  useEffect(() => {
    const n = nav.current, a = n?.querySelector('a.active')
    if (n && a && n.scrollWidth > n.clientWidth) n.scrollLeft = a.offsetLeft - (n.clientWidth - a.offsetWidth) / 2
  }, [])
  return (
    <div className="admin">
      <header className="admin-bar">
        <Link to="/admin" className="wordmark"><Logo /><span className="wordmark-name">Rejection Hub</span></Link>
        <nav className="admin-nav" ref={nav}>
          <NavLink to="/admin" end>Complaints</NavLink>
          <NavLink to="/admin/sync">TAFE sync</NavLink>
          <NavLink to="/admin/analytics">Analytics</NavLink>
          <NavLink to="/admin/process-docs">Process documents</NavLink>
          <NavLink to="/admin/settings">Settings</NavLink>
          <a href="/display" target="_blank" rel="noreferrer">Live display</a>
        </nav>
        <span className="spacer" />
        {actions}
        <details className="user-menu">
          <summary>{user?.username}</summary>
          <div className="user-menu-pop">
            <Link to="/admin/setup">Change password</Link>
            <button onClick={logout}>Sign out</button>
          </div>
        </details>
      </header>
      <main className="admin-main">{children}</main>
    </div>
  )
}
