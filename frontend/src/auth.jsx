import { createContext, useCallback, useContext, useEffect, useState } from 'react'
import { Navigate, useLocation } from 'react-router-dom'
import { api } from './api'

const AuthContext = createContext(null)

export function AuthProvider({ children }) {
  const [user, setUser] = useState(undefined) // undefined = checking, null = signed out

  const refresh = useCallback(async () => {
    try {
      setUser(await api('/api/auth/me'))
    } catch {
      setUser(null)
    }
  }, [])

  useEffect(() => {
    refresh()
    const onExpired = () => setUser(null)
    window.addEventListener('session-expired', onExpired)
    return () => window.removeEventListener('session-expired', onExpired)
  }, [refresh])

  const login = async (username, password) => {
    const me = await api('/api/auth/login', { method: 'POST', json: { username, password } })
    setUser(me)
    return me
  }
  const logout = async () => {
    try { await api('/api/auth/logout', { method: 'POST' }) } finally { setUser(null) }
  }

  return <AuthContext.Provider value={{ user, setUser, login, logout, refresh }}>{children}</AuthContext.Provider>
}

export const useAuth = () => useContext(AuthContext)

export function RequireAdmin({ children, allowPasswordChange = false }) {
  const { user } = useAuth()
  const location = useLocation()
  if (user === undefined) return <div className="page-loading" aria-busy="true" />
  if (!user) return <Navigate to="/admin/login" replace state={{ from: location.pathname }} />
  if (user.must_change_password && !allowPasswordChange) return <Navigate to="/admin/setup" replace />
  return children
}
