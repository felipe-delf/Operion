import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')

  return {
    plugins: [react()],
    server: {
      proxy: {
        '/api': {
          target: env.VITE_API_PROXY_TARGET || env.VITE_API_URL || 'http://127.0.0.1:8000',
          changeOrigin: true,
          ws: true,
        },
        '/control.ashx': {
          target: env.VITE_API_PROXY_TARGET || env.VITE_API_URL || 'http://127.0.0.1:8000',
          changeOrigin: true,
          ws: true,
        },
        '/meshrelay.ashx': {
          target: env.VITE_API_PROXY_TARGET || env.VITE_API_URL || 'http://127.0.0.1:8000',
          changeOrigin: true,
          ws: true,
        },
        '^/(?!api/)(?:[^/]+/)?(?:control|meshrelay|mstscrelay|sshrelay|webrelay|mstsc/relay)\\.ashx': {
          target: env.VITE_API_PROXY_TARGET || env.VITE_API_URL || 'http://127.0.0.1:8000',
          changeOrigin: true,
          ws: true,
        },
      },
    },
    test: {
      globals: true,
      environment: 'jsdom',
      setupFiles: ['./src/setupTests.js'],
    },
  }
})
