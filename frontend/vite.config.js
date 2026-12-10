import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// In development the API runs on :8000; in production FastAPI serves the built files itself.
export default defineConfig({
  plugins: [react()],
  // Older Smart TV browsers (Tizen / webOS / Android TV) run older Chromium builds
  build: { target: ['es2018', 'chrome69', 'safari12'], cssTarget: ['chrome69', 'safari12'] },
  server: {
    port: 5173,
    proxy: {
      '/api': 'http://localhost:8000',
      '/ws': { target: 'ws://localhost:8000', ws: true },
    },
  },
})
