import React from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom'
import '@fontsource-variable/instrument-sans'
import '@fontsource-variable/noto-sans-tamil'
import '@fontsource-variable/noto-sans-devanagari'
import './styles/tokens.css'
import './styles/app.css'
import { AuthProvider, RequireAdmin } from './auth'
import Landing from './pages/Landing'
import Login from './pages/Login'
import Setup from './pages/Setup'
import Dashboard from './pages/Dashboard'
import ComplaintEditor from './pages/ComplaintEditor'
import Display from './display/Display'
import UserDashboard from './pages/UserDashboard'
import SyncPage from './pages/SyncPage'
import AnalyticsPage from './pages/AnalyticsPage'
import ProcessDocsPage from './pages/ProcessDocsPage'
import SettingsPage from './pages/SettingsPage'
import { ToastProvider } from './components/Toast'

ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <BrowserRouter>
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
              </ToastProvider>
            </AuthProvider>
          }
        />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </BrowserRouter>
  </React.StrictMode>,
)
