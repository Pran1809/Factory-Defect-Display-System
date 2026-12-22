import React, { Suspense, lazy, useEffect } from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom'
import '@fontsource-variable/instrument-sans'
import '@fontsource-variable/noto-sans-tamil'
import '@fontsource-variable/noto-sans-devanagari'
import './styles/tokens.css'
import './styles/app.css'
// All styles stay in one file, in the same order as before (pages share classes; nothing looks different).
import './styles/display.css'
import './styles/user.css'
import { AuthProvider, RequireAdmin } from './auth'
import Landing from './pages/Landing'
import { ToastProvider } from './components/Toast'

// Each screen is its own small file, downloaded when it is opened: the TV loads only the TV screen, a phone on the
// user page only that page, and the admin screens load only for admins.
// After a new deployment an open page may ask for a file name that no longer exists: then the page reloads once.
function page(load) {
  return lazy(() => load().then((m) => {
    try { sessionStorage.removeItem('chunk-reload') } catch { /* private mode */ }
    return m
  }).catch((e) => {
    let again = true
    try { again = !sessionStorage.getItem('chunk-reload'); sessionStorage.setItem('chunk-reload', '1') } catch { /* private mode */ }
    if (again) { window.location.reload(); return new Promise(() => {}) }
    throw e
  }))
}

const ADMIN = {
  Dashboard: () => import('./pages/Dashboard'),
  ComplaintEditor: () => import('./pages/ComplaintEditor'),
  SyncPage: () => import('./pages/SyncPage'),
  AnalyticsPage: () => import('./pages/AnalyticsPage'),
  ProcessDocsPage: () => import('./pages/ProcessDocsPage'),
  SettingsPage: () => import('./pages/SettingsPage'),
}
const Display = page(() => import('./display/Display'))
const UserDashboard = page(() => import('./pages/UserDashboard'))
const Login = page(() => import('./pages/Login'))
const Setup = page(() => import('./pages/Setup'))
const Dashboard = page(ADMIN.Dashboard)
const ComplaintEditor = page(ADMIN.ComplaintEditor)
const SyncPage = page(ADMIN.SyncPage)
const AnalyticsPage = page(ADMIN.AnalyticsPage)
const ProcessDocsPage = page(ADMIN.ProcessDocsPage)
const SettingsPage = page(ADMIN.SettingsPage)

/** Once an admin page is open, the other admin screens are fetched quietly, so moving between them is instant. */
function PrefetchAdmin() {
  useEffect(() => {
    const go = () => Object.values(ADMIN).forEach((load) => load().catch(() => {}))
    const idle = window.requestIdleCallback || ((fn) => setTimeout(fn, 1500))
    const id = idle(go)
    return () => (window.cancelIdleCallback ? window.cancelIdleCallback(id) : clearTimeout(id))
  }, [])
  return null
}

ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <BrowserRouter>
      <Suspense fallback={null}>
      <Routes>
        <Route path="/" element={<Landing />} />
        <Route path="/display" element={<Display />} />
        {/* Public, read-only dashboard: no AuthProvider, no admin routes */}
        <Route path="/user" element={<UserDashboard />} />
        <Route
          path="/admin/*"
          element={
            <AuthProvider>
              <ToastProvider>
                <PrefetchAdmin />
                <Suspense fallback={null}>
                <Routes>
                  <Route path="login" element={<Login />} />
                  <Route path="setup" element={<RequireAdmin allowPasswordChange><Setup /></RequireAdmin>} />
                  <Route path="" element={<RequireAdmin><Dashboard /></RequireAdmin>} />
                  <Route path="complaints/new" element={<RequireAdmin><ComplaintEditor /></RequireAdmin>} />
                  <Route path="complaints/:id" element={<RequireAdmin><ComplaintEditor /></RequireAdmin>} />
                  <Route path="sync" element={<RequireAdmin><SyncPage /></RequireAdmin>} />
                  <Route path="analytics" element={<RequireAdmin><AnalyticsPage /></RequireAdmin>} />
                  <Route path="process-docs" element={<RequireAdmin><ProcessDocsPage /></RequireAdmin>} />
                  <Route path="settings" element={<RequireAdmin><SettingsPage /></RequireAdmin>} />
                  <Route path="*" element={<Navigate to="/admin" replace />} />
                </Routes>
                </Suspense>
              </ToastProvider>
            </AuthProvider>
          }
        />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
      </Suspense>
    </BrowserRouter>
  </React.StrictMode>,
)
